"""Livro de pontos do elo (Etapa 1): o saldo e a categoria saem dele; nada muda nem se apaga.

Cada lançamento (models/level_points.py) guarda o técnico, a ordem dele (`seq`), o tipo, os pontos
aplicados (e os da regra quando o aplicado foi outro), o saldo e a categoria antes e depois, a OS e
a atividade, o motivo, a chave da ocorrência com a geração, o estorno e quem lançou.

O saldo do técnico é sempre o do histórico válido refeito: os lançamentos que não são estorno nem
foram estornados, cada um com os pontos da regra (`rule_points` quando houver, senão `points`), na
ordem da ocorrência (o `seq` da 1ª geração dela), aplicando a partir de 0 o saldo mínimo aprovado
agora a cada passo. Correção = estorno (`reverse`) + o lançamento de novo, que entra no lugar da
ocorrência (na geração seguinte: a mesma ocorrência nunca vale duas vezes ao mesmo tempo); o saldo
é o do histórico válido refeito. Com "Pode ficar negativo" tudo fica exato (o estorno é −pontos e
o lançamento de novo, os pontos da regra); com "Para em zero", o ganho aplicado fica entre 0 e o da
regra e a perda, entre a da regra e 0. Isso pede o mesmo saldo mínimo para todo o livro: ele não
muda com o elo ativo nem com pontos lançados (level_rules, 422 LEVEL_MIN_BALANCE_LOCKED), e o
estorno e o lançamento de novo conferem antes que o saldo atual é o refeito (409
LEVEL_HISTORY_MISMATCH: nada é lançado).

`post` (e `open_balance`, `adjust` e `reverse`, que passam por ele):
0. a trava compartilhada das regras ("level-rules", até o fim da transação), antes de ler as regras:
   salvar, aprovar, revisar e ativar pegam a exclusiva, e nenhum lançamento usa faixa velha durante
   uma aprovação nem entra no meio da ativação;
1. só técnico (422 LEVEL_NOT_TECHNICIAN), menos no estorno: o lançamento original existe, e o
   estorno vale mesmo que a pessoa não tenha mais papel técnico;
2. só as regras aprovadas valem (level_rules.effective): as faixas de pontos e o saldo mínimo e, na
   abertura, também a abertura por atendimentos e o bônus (422 LEVEL_RULES_PENDING);
3. fora a abertura, o elo ativo (`activated_at`, gravado pela ativação em services/level_opening.py;
   422 LEVEL_NOT_ACTIVE): antes dela o livro recusa tudo menos a abertura e o elo de 12 meses
   continua valendo;
4. um lançamento por técnico de cada vez (trava "level-points:{id}" até o fim da transação: o seq e
   o saldo encadeiam também com duas gravações juntas). Quem trava dois técnicos pega a
   compartilhada das regras e depois os dois em ordem de id;
5. a mesma ocorrência: a última geração sem estorno é repetida (409 LEVEL_DUPLICATE); estornada, o
   lançamento novo entra na geração seguinte;
6. fora a abertura, exige um lançamento anterior (422 LEVEL_NO_OPENING);
7. os pontos aplicados, sempre com o saldo mínimo sobre o saldo atual (em zero, a perda para no
   zero): no lançamento novo (geração 0), os da regra; no estorno, a diferença do histórico válido
   refeito sem o original e com ele; no lançamento de novo (geração 1 em diante), a diferença com o
   novo no lugar da ocorrência e sem ele, depois de conferir que o saldo atual é o do histórico
   refeito (409 LEVEL_HISTORY_MISMATCH). `rule_points` guarda o pedido quando o aplicado foi outro
   (no estorno, os aplicados do original ao contrário);
8. a categoria depois pelas faixas aprovadas (o Diamante não tem teto), `seq` + 1, INSERT e flush.

Sem rotas: a ativação abre os saldos em lote (`open_balances`, só ela: o livro vazio conferido sob
a trava exclusiva das regras); os efeitos das atividades (services/level_hooks.py) lançam a
conclusão, a correção do técnico, a abertura de quem chega depois e a recategorização; o SLA e o
abandono (Etapa 3), o retorno (Etapa 4) e o extrato, o ajuste e o estorno na tela (Etapa 5) chamam
estas funções. `tier_since` dá o "desde" da categoria de vários técnicos numa consulta (o selo das
listas, o Meu elo e o detalhe da central). Só a central vê pontos.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import LevelEntryKind, LevelTier, UserRole
from app.core.text import clean
from app.models import TechnicianLevelEntry, User
from app.schemas.level_rules import RULE_KEYS, RULE_LABELS
from app.services import level_rules
from app.services.errors import CodedError, NotFound

K = LevelEntryKind

NOT_TECHNICIAN = "Pontos só para técnicos"
RULES_PENDING = "Falta aprovar as regras do elo: {labels}"
NOT_ACTIVE = "O elo por pontos ainda não está ativo"
DUPLICATE = "Esta ocorrência já foi lançada no elo"
NO_OPENING = "O técnico ainda não tem saldo de abertura"
_MAX = level_rules.fmt(level_rules.ADJUST_MAX)
ADJUST_POINTS = f"Use um número inteiro de −{_MAX} a {_MAX}, diferente de zero"
REASON = f"Escreva o motivo com {level_rules.REASON_MIN} a {level_rules.REASON_MAX} caracteres"
ADJUST_NO_EFFECT = "Com o saldo mínimo em zero, este ajuste não muda o saldo"
NOT_REVERSIBLE = "Estorno e recategorização não se estornam"
ALREADY_REVERSED = "Este lançamento já foi estornado"
ENTRY_NOT_FOUND = "Lançamento não encontrado"
HISTORY_MISMATCH = (
    "O saldo do técnico não confere com o histórico do elo: a correção não foi lançada"
)

LOCK_KEY = "level-points:{technician_id}"
# A abertura em lote da ativação: linhas por comando (o asyncpg aceita até 32.767 argumentos).
BULK_CHUNK = 1000
# As regras que cada lançamento lê (as aprovadas).
BASE_RULES = ("points_bands", "min_balance")
OPENING_RULES = ("count_bands", "points_bands", "opening_bonus", "min_balance")
# Tipos com função própria (motivo e autor conferidos lá).
_OWN_FUNCTION = {
    K.OPENING: "open_balance",
    K.ADJUSTMENT: "adjust",
    K.REVERSAL: "reverse",
}


@dataclass(frozen=True)
class Balance:
    """O saldo do técnico: o do último lançamento dele."""

    technician_id: uuid.UUID
    points: int
    tier: LevelTier
    seq: int
    entry_id: uuid.UUID
    at: datetime


E = TechnicianLevelEntry
_BALANCE_COLUMNS = (E.technician_id, E.balance_after, E.tier_after, E.seq, E.id, E.created_at)


def _balance(row: Any) -> Balance:
    technician_id, points, tier, seq, entry_id, at = row
    return Balance(technician_id, points, LevelTier(tier), seq, entry_id, at)


async def current(db: AsyncSession, technician_id: uuid.UUID) -> Balance | None:
    """O saldo e a categoria do técnico (o último `seq`); None sem lançamento."""
    row = (
        await db.execute(
            select(*_BALANCE_COLUMNS)
            .where(E.technician_id == technician_id)
            .order_by(E.seq.desc())
            .limit(1)
        )
    ).first()
    return _balance(row) if row is not None else None


async def balances(db: AsyncSession, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Balance]:
    """O saldo de vários técnicos de uma vez (DISTINCT ON o técnico); quem não tem lançamento fica
    de fora."""
    wanted = sorted(set(ids), key=str)
    if not wanted:
        return {}
    rows = await db.execute(
        select(*_BALANCE_COLUMNS)
        .where(E.technician_id.in_(wanted))
        .distinct(E.technician_id)
        .order_by(E.technician_id, E.seq.desc())
    )
    return {row[0]: _balance(row) for row in rows.all()}


async def tier_since(db: AsyncSession, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, datetime]:
    """Desde quando cada técnico está na categoria de agora: o último lançamento que mudou a
    categoria (a abertura, que não tem categoria anterior, conta), numa consulta só. Quem não tem
    lançamento fica de fora."""
    wanted = sorted(set(ids), key=str)
    if not wanted:
        return {}
    rows = await db.execute(
        select(E.technician_id, E.created_at)
        .where(E.technician_id.in_(wanted), E.tier_before.is_distinct_from(E.tier_after))
        .distinct(E.technician_id)
        .order_by(E.technician_id, E.seq.desc())
    )
    return {technician_id: at for technician_id, at in rows.all()}


async def valid_entry(db: AsyncSession, occurrence: str) -> TechnicianLevelEntry | None:
    """O lançamento que vale da ocorrência: a última geração, se não foi estornada; None sem
    lançamento ou com a última estornada."""
    last = await db.scalar(
        select(E).where(E.occurrence == occurrence).order_by(E.generation.desc()).limit(1)
    )
    if last is None or await _reversal_of(db, last.id) is not None:
        return None
    return last


async def opening_entry(db: AsyncSession, technician_id: uuid.UUID) -> TechnicianLevelEntry | None:
    """A abertura do técnico: a última que não foi estornada; sem ela, a última."""
    reversed_ids = select(E.reverses_id).where(E.reverses_id.is_not(None))
    openings = select(E).where(E.technician_id == technician_id, E.kind == K.OPENING)
    valid = await db.scalar(
        openings.where(E.id.not_in(reversed_ids)).order_by(E.seq.desc()).limit(1)
    )
    return valid or await db.scalar(openings.order_by(E.seq.desc()).limit(1))


# ------------------------------------------------------------------ conferências


def _require_technician(user: User | None) -> User:
    if user is None or user.role != UserRole.TECHNICIAN:
        raise CodedError(NOT_TECHNICIAN, "LEVEL_NOT_TECHNICIAN", 422)
    return user


def _reason(raw: Any) -> str:
    """O motivo limpo (core.text.clean), de REASON_MIN a REASON_MAX caracteres."""
    reason = clean(raw) if isinstance(raw, str) else ""
    if not level_rules.REASON_MIN <= len(reason) <= level_rules.REASON_MAX:
        raise CodedError(REASON, "LEVEL_REASON", 422)
    return reason


def _sign_ok(kind: LevelEntryKind, points: int) -> bool:
    """O sinal dos pontos da regra de cada tipo (o do check ck_technician_level_entries_sign)."""
    if kind == K.OPENING:
        return points >= 0
    if kind in (K.COMPLETION, K.ON_TIME):
        return points > 0
    if kind in (K.LATE, K.ABANDONMENT, K.REWORK_FAILURE):
        return points <= 0
    if kind == K.ADJUSTMENT:
        return points != 0
    if kind == K.RECATEGORIZATION:
        return points == 0
    return kind == K.REVERSAL


async def _rules(db: AsyncSession, kind: LevelEntryKind) -> tuple[dict[str, Any], dict[str, Any]]:
    """(documento, valores que valem); 422 LEVEL_RULES_PENDING quando falta aprovar uma regra que o
    lançamento lê."""
    doc = await level_rules.load(db)
    rules = level_rules.effective(doc)
    needed = OPENING_RULES if kind == K.OPENING else BASE_RULES
    missing = [key for key in RULE_KEYS if key in needed and key not in rules]
    if missing:
        labels = ", ".join(RULE_LABELS[key] for key in missing)
        raise CodedError(RULES_PENDING.format(labels=labels), "LEVEL_RULES_PENDING", 422)
    return doc, rules


async def lock(db: AsyncSession, technician_id: uuid.UUID) -> None:
    """Um lançamento do técnico por vez, até o fim da transação: o último lançamento é lido depois
    da trava (em READ COMMITTED, já com o do outro pedido). Sempre depois da compartilhada das
    regras; dois técnicos, em ordem de id."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": LOCK_KEY.format(technician_id=technician_id)},
    )


async def _reversal_of(db: AsyncSession, entry_id: uuid.UUID) -> uuid.UUID | None:
    return await db.scalar(select(E.id).where(E.reverses_id == entry_id))


async def _generation(db: AsyncSession, occurrence: str) -> int:
    """A geração do lançamento novo: 0; a seguinte quando a última foi estornada; a última sem
    estorno é repetida (409 LEVEL_DUPLICATE)."""
    last = (
        await db.execute(
            select(E.id, E.generation)
            .where(E.occurrence == occurrence)
            .order_by(E.generation.desc())
            .limit(1)
        )
    ).first()
    if last is None:
        return 0
    if await _reversal_of(db, last[0]) is None:
        raise CodedError(DUPLICATE, "LEVEL_DUPLICATE", 409)
    return int(last[1]) + 1


# ------------------------------------------------------------------ histórico válido refeito


@dataclass(frozen=True)
class _Past:
    """Um lançamento do técnico como o histórico refeito o lê."""

    id: uuid.UUID
    seq: int
    kind: LevelEntryKind
    occurrence: str
    # Os pontos da regra: `rule_points` quando houver, senão `points`.
    rule: int
    reverses_id: uuid.UUID | None


async def _history(db: AsyncSession, technician_id: uuid.UUID) -> list[_Past]:
    """Os lançamentos do técnico por `seq` (lidos depois da trava, já com os do outro pedido)."""
    rows = await db.execute(
        select(E.id, E.seq, E.kind, E.occurrence, E.points, E.rule_points, E.reverses_id)
        .where(E.technician_id == technician_id)
        .order_by(E.seq)
    )
    out: list[_Past] = []
    for entry_id, seq, kind, occurrence, points, rule_points, reverses_id in rows.all():
        rule = points if rule_points is None else rule_points
        out.append(_Past(entry_id, seq, LevelEntryKind(kind), occurrence, rule, reverses_id))
    return out


def _rebuilt(
    history: Sequence[_Past],
    min_balance: str,
    *,
    without: uuid.UUID | None = None,
    insert: tuple[str, int] | None = None,
) -> int:
    """O saldo do histórico válido refeito: os lançamentos que não são estorno nem foram
    estornados, cada um com os pontos da regra, na ordem da ocorrência (o `seq` da 1ª geração dela
    no livro do técnico), aplicando a partir de 0 o saldo mínimo de agora a cada passo. `without`
    tira um lançamento; `insert` = (ocorrência, pontos da regra) põe um pedido novo no lugar da
    ocorrência (no fim, quando ela ainda não passou pelo livro do técnico)."""
    first: dict[str, int] = {}
    for past in history:
        first[past.occurrence] = min(first.get(past.occurrence, past.seq), past.seq)
    reversed_ids = {past.reverses_id for past in history if past.reverses_id is not None}
    steps = [
        (first[past.occurrence], past.rule)
        for past in history
        if past.kind != K.REVERSAL and past.id not in reversed_ids and past.id != without
    ]
    if insert is not None:
        occurrence, asked = insert
        end = max((past.seq for past in history), default=0) + 1
        steps.append((first.get(occurrence, end), asked))
    balance = 0
    for _, rule in sorted(steps, key=lambda step: step[0]):
        balance += level_rules.apply_floor(min_balance, balance, rule)[0]
    return balance


# ------------------------------------------------------------------ lançar


async def _post(
    db: AsyncSession,
    technician: User | None,
    *,
    kind: LevelEntryKind,
    points: int,
    reason: str,
    occurrence: str,
    actor: User | None,
    ticket_id: uuid.UUID | None = None,
    activity_id: uuid.UUID | None = None,
    opening_count: int | None = None,
    reverses: TechnicianLevelEntry | None = None,
    rules: tuple[dict[str, Any], dict[str, Any]] | None = None,
) -> TechnicianLevelEntry:
    """Os passos 0 a 8 do módulo; devolve o lançamento gravado (flush). `points` = os da regra (no
    estorno, os aplicados do original ao contrário). `rules` = (documento, valores que valem) já
    lidos sob a trava (a recategorização passa as regras que acabou de aprovar)."""
    await level_rules.lock_shared(db)
    if kind == K.REVERSAL:
        if technician is None:
            raise CodedError(NOT_TECHNICIAN, "LEVEL_NOT_TECHNICIAN", 422)
    else:
        technician = _require_technician(technician)
    doc, effective = rules if rules is not None else await _rules(db, kind)
    if kind != K.OPENING and not level_rules.is_active(doc):
        raise CodedError(NOT_ACTIVE, "LEVEL_NOT_ACTIVE", 422)
    await lock(db, technician.id)
    if reverses is not None and await _reversal_of(db, reverses.id) is not None:
        raise CodedError(ALREADY_REVERSED, "LEVEL_ALREADY_REVERSED", 409)
    generation = await _generation(db, occurrence)
    last = await current(db, technician.id)
    if kind != K.OPENING and last is None:
        raise CodedError(NO_OPENING, "LEVEL_NO_OPENING", 422)
    balance = last.points if last is not None else 0
    floor = effective["min_balance"]
    if reverses is None and generation == 0:
        applied, rule_points = level_rules.apply_floor(floor, balance, points)
    else:
        # Estorno e lançamento de novo: a diferença que fazem no histórico válido refeito.
        history = await _history(db, technician.id)
        before = _rebuilt(history, floor)
        if before != balance:
            # Só com o saldo mínimo trocado com pontos no livro (level_rules recusa): a diferença
            # sobre o saldo gravado criaria pontos ou deixaria penalidade, num livro sem conserto.
            raise CodedError(HISTORY_MISMATCH, "LEVEL_HISTORY_MISMATCH", 409)
        if reverses is not None:
            change = _rebuilt(history, floor, without=reverses.id) - before
        else:
            change = _rebuilt(history, floor, insert=(occurrence, points)) - before
        applied = level_rules.apply_floor(floor, balance, change)[0]
        rule_points = points if points != applied else None
    if kind == K.ADJUSTMENT and applied == 0:
        raise CodedError(ADJUST_NO_EFFECT, "LEVEL_ADJUST_NO_EFFECT", 422)
    after = balance + applied
    entry = TechnicianLevelEntry(
        technician_id=technician.id,
        seq=last.seq + 1 if last is not None else 1,
        kind=kind,
        points=applied,
        rule_points=rule_points,
        balance_before=balance,
        balance_after=after,
        tier_before=last.tier if last is not None else None,
        tier_after=level_rules.tier_for_balance(effective["points_bands"], after),
        ticket_id=ticket_id,
        activity_id=activity_id,
        opening_count=opening_count,
        reason=reason,
        occurrence=occurrence,
        generation=generation,
        reverses_id=reverses.id if reverses is not None else None,
        created_by_id=actor.id if actor is not None else None,
    )
    db.add(entry)
    await db.flush()
    return entry


async def post(
    db: AsyncSession,
    technician: User,
    *,
    kind: LevelEntryKind,
    points: int,
    reason: str,
    occurrence: str,
    actor: User | None,
    ticket_id: uuid.UUID | None = None,
    activity_id: uuid.UUID | None = None,
    rules: tuple[dict[str, Any], dict[str, Any]] | None = None,
) -> TechnicianLevelEntry:
    """Lança uma ocorrência do sistema (conclusão, chegada, atraso, abandono, retorno com falha,
    recategorização) com os pontos da regra (o sinal do tipo; 0 em conclusão e chegada não lança).
    Abertura, ajuste e estorno têm função própria. `actor` None = Sistema. `rules` = (documento,
    valores que valem) quando quem chama já leu as regras sob a trava (a recategorização, com as
    faixas que acabou de aprovar); sem ele, o lançamento lê as aprovadas."""
    kind = LevelEntryKind(kind)
    if kind in _OWN_FUNCTION:
        raise ValueError(f"Lançamento {kind.value}: use level_ledger.{_OWN_FUNCTION[kind]}")
    if isinstance(points, bool) or not isinstance(points, int) or not _sign_ok(kind, points):
        raise ValueError(f"Pontos fora do sinal do lançamento {kind.value}: {points!r}")
    cleaned = clean(reason) if isinstance(reason, str) else ""
    if not cleaned:
        raise ValueError("Lançamento sem motivo")
    return await _post(
        db,
        technician,
        kind=kind,
        points=points,
        reason=cleaned,
        occurrence=occurrence,
        actor=actor,
        ticket_id=ticket_id,
        activity_id=activity_id,
        rules=rules,
    )


def opening_reason(count: int) -> str:
    """O motivo da abertura: "Abertura: 73 atendimentos concluídos" ("1 atendimento
    concluído")."""
    noun = "atendimento concluído" if count == 1 else "atendimentos concluídos"
    return f"Abertura: {level_rules.fmt(count)} {noun}"


async def open_balance(
    db: AsyncSession, technician: User, count: int, actor: User | None
) -> TechnicianLevelEntry:
    """A abertura pelo histórico: a categoria pela quantidade de atendimentos concluídos (faixas
    de abertura aprovadas) e o saldo = início da faixa de pontos + bônus. Uma por técnico
    (`opening:{id}`; repetida, 409 LEVEL_DUPLICATE; estornada, a de novo entra no lugar dela no
    histórico válido refeito). Não pede o elo ativo. Quem usa: a abertura de quem chega depois da
    ativação (services/level_hooks.ensure_opening) e a correção da abertura (Etapa 5); a ativação
    abre todos em lote (`open_balances`). As regras são lidas depois da trava compartilhada."""
    _require_technician(technician)
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(f"Contagem de abertura inválida: {count!r}")
    await level_rules.lock_shared(db)
    rules = await _rules(db, K.OPENING)
    effective = rules[1]
    tier = level_rules.tier_for_count(effective["count_bands"], count)
    points = level_rules.opening_balance(
        effective["points_bands"], effective["opening_bonus"], tier
    )
    return await _post(
        db,
        technician,
        kind=K.OPENING,
        points=points,
        reason=opening_reason(count),
        occurrence=f"opening:{technician.id}",
        actor=actor,
        opening_count=count,
        rules=rules,
    )


async def open_balances(
    db: AsyncSession,
    openings: Sequence[tuple[uuid.UUID, int]],
    *,
    rules: Mapping[str, Any],
    actor: User,
    at: datetime,
    chunk: int = BULK_CHUNK,
) -> int:
    """A abertura de todos os técnicos de uma vez, só na ativação (services/level_opening.py):
    [(técnico, atendimentos considerados)] com as regras que valem (`rules` = level_rules.effective)
    e o instante da ativação. Grava o mesmo que `open_balance` (seq 1, a abertura, geração 0,
    `opening:{id}`, pontos = início da faixa + bônus, saldo antes 0, sem categoria antes, a contagem
    e o motivo, quem ativou), pelo INSERT do Core em blocos de `chunk` linhas. Sem trava por
    técnico: quem chama conferiu o livro vazio sob a trava exclusiva das regras, e ninguém lança
    antes do `activated_at`. Devolve quantas aberturas gravou."""
    rows: list[dict[str, Any]] = []
    for technician_id, count in openings:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"Contagem de abertura inválida: {count!r}")
        tier = level_rules.tier_for_count(rules["count_bands"], count)
        points = level_rules.opening_balance(rules["points_bands"], rules["opening_bonus"], tier)
        rows.append(
            {
                "id": uuid.uuid4(),
                "technician_id": technician_id,
                "seq": 1,
                "kind": K.OPENING,
                "points": points,
                "rule_points": None,
                "balance_before": 0,
                "balance_after": points,
                "tier_before": None,
                "tier_after": level_rules.tier_for_balance(rules["points_bands"], points),
                "ticket_id": None,
                "activity_id": None,
                "opening_count": count,
                "reason": opening_reason(count),
                "occurrence": f"opening:{technician_id}",
                "generation": 0,
                "reverses_id": None,
                "created_by_id": actor.id,
                "created_at": at,
            }
        )
    table = TechnicianLevelEntry.__table__
    for start in range(0, len(rows), max(chunk, 1)):
        await db.execute(insert(table), rows[start : start + max(chunk, 1)])
    return len(rows)


async def adjust(
    db: AsyncSession,
    technician: User,
    *,
    points: int,
    reason: str,
    actor: User,
    request_id: uuid.UUID,
    ticket_id: uuid.UUID | None = None,
) -> TechnicianLevelEntry:
    """Ajuste excepcional da central: −10.000 a 10.000, diferente de zero (422
    LEVEL_ADJUST_POINTS), com motivo de 10 a 500 caracteres (422 LEVEL_REASON) e autor.
    `request_id` é o id do diálogo (`adjustment:{id}`: o mesmo pedido repetido dá 409
    LEVEL_DUPLICATE; estornado, o de novo entra no lugar dele). Com o saldo mínimo em zero, o
    ajuste que não muda o saldo (a perda com o saldo em zero; o de novo que o histórico refeito
    engole): 422 LEVEL_ADJUST_NO_EFFECT."""
    _require_technician(technician)
    limit = level_rules.ADJUST_MAX
    if (
        isinstance(points, bool)
        or not isinstance(points, int)
        or points == 0
        or not -limit <= points <= limit
    ):
        raise CodedError(ADJUST_POINTS, "LEVEL_ADJUST_POINTS", 422)
    cleaned = _reason(reason)
    if actor is None:
        raise ValueError("Ajuste sem autor")
    return await _post(
        db,
        technician,
        kind=K.ADJUSTMENT,
        points=points,
        reason=cleaned,
        occurrence=f"adjustment:{request_id}",
        actor=actor,
        ticket_id=ticket_id,
    )


async def reverse(
    db: AsyncSession, entry_id: uuid.UUID, *, reason: str, actor: User
) -> TechnicianLevelEntry:
    """Estorna um lançamento: os pontos são a diferença do histórico válido refeito sem o original
    e com ele (com o saldo mínimo sobre o saldo atual; podem dar 0, e o estorno fica registrado),
    com `rule_points` = os aplicados do original ao contrário quando o estorno aplicou outro; a
    mesma OS e atividade, `reverses_id` e a ocorrência `reversal:{id}`; motivo de 10 a 500
    caracteres e autor. O original fica como está. O estorno não confere o papel: vale mesmo que a
    pessoa não seja mais técnica (o lançamento original existe). 404 "Lançamento não encontrado";
    estorno e recategorização: 422 LEVEL_NOT_REVERSIBLE; já estornado: 409 LEVEL_ALREADY_REVERSED;
    saldo fora do histórico refeito: 409 LEVEL_HISTORY_MISMATCH. Correção = o estorno + o
    lançamento de novo (na geração seguinte), que entra no lugar da ocorrência; o saldo é o do
    histórico válido refeito."""
    entry = await db.get(TechnicianLevelEntry, entry_id)
    if entry is None:
        raise NotFound(ENTRY_NOT_FOUND)
    if entry.kind in (K.REVERSAL, K.RECATEGORIZATION):
        raise CodedError(NOT_REVERSIBLE, "LEVEL_NOT_REVERSIBLE", 422)
    cleaned = _reason(reason)
    if actor is None:
        raise ValueError("Estorno sem autor")
    technician = await db.get(User, entry.technician_id)
    return await _post(
        db,
        technician,
        kind=K.REVERSAL,
        points=-entry.points,
        reason=cleaned,
        occurrence=f"reversal:{entry.id}",
        actor=actor,
        ticket_id=entry.ticket_id,
        activity_id=entry.activity_id,
        reverses=entry,
    )
