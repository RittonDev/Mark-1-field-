"""Elo por pontos, Etapa 1: o livro de pontos imutável (services/level_ledger.py).

Sem rota nesta etapa: os testes chamam o serviço numa sessão do banco de teste (que nasce dos
modelos, com o gatilho de imutabilidade). `_activate` grava as regras com tudo aprovado (os valores
que o QA deixou pendentes são só dos testes: a operação é quem decide) e o `activated_at` que a
ativação da Etapa 2 vai gravar. A correção (estorno e lançamento de novo) segue o histórico válido
refeito (§14.2): os casos A a E e as sequências sorteadas conferem com um modelo de referência em
Python puro, nos dois saldos mínimos; trocado o saldo mínimo com pontos no livro, a correção é
recusada (§14.7). Dados fictícios.
"""

import asyncio
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from app.core.enums import (
    ActivityResult,
    ActivitySource,
    ArrivalSource,
    LevelEntryKind,
    LevelTier,
    OpeningDecision,
    OpeningRecordStatus,
    UserRole,
)
from app.core.labels import LEVEL_ENTRY_KIND_LABELS
from app.db.errors import constraint_name, db_sqlstate
from app.importers.fieldcontrol import wipe_demo
from app.main import integrity_message
from app.models import (
    LevelOpening,
    LevelOpeningRecord,
    LevelOpeningReview,
    SystemSetting,
    TechnicianLevelEntry,
    Ticket,
    TicketActivity,
    TicketActivityBackfill,
    User,
)
from app.models.level_points import IMMUTABLE, IMMUTABLE_MESSAGE
from app.schemas.level_rules import RULE_KEYS
from app.services import level_ledger as ledger
from app.services import level_rules as lr
from app.services.errors import CodedError, NotFound
from tests.conftest import World, requires_db

K = LevelEntryKind
T = LevelTier
E = TechnicianLevelEntry
AT = "2026-11-27T12:00:00+00:00"
REASON = "Correção combinada com a operação"
# Os valores que o QA deixou pendentes (só para os testes: a operação é quem decide).
FILLED: dict[str, Any] = {
    "completion_gain": 7,
    "on_time_gain": 3,
    "late": {"mode": "deduct", "points": 4},
    "min_balance": "negative",
    "arrival_tolerance": 15,
    "arrival_time": "server",
}


def _maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # Como a sessão da API: sem autoflush.
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def _activate(
    db: AsyncSession, *, active: bool = True, approved: bool = True, **values: Any
) -> dict[str, Any]:
    """Grava as regras: as sugestões do QA e FILLED (com `values` por cima), todas aprovadas como
    estão (com `approved`) e, com `active`, o elo ativo. Devolve o documento gravado."""
    doc = lr.default_doc()
    for key, value in {**FILLED, **values}.items():
        doc["items"][key]["value"] = value
    if approved:
        confirmers = await lr.current_confirmers(db)
        current = lr.values_of(doc)
        for key in RULE_KEYS:
            doc["items"][key]["approved"] = {
                "value": lr.comparable(key, current, confirmers),
                "text": lr.value_text(key, current, confirmers) or "",
                "at": AT,
                "by": {"id": str(uuid.uuid4()), "name": "Ana Exemplo"},
            }
    if active:
        doc["activated_at"] = AT
        doc["activated_by"] = {"id": str(uuid.uuid4()), "name": "Ana Exemplo"}
    row = await db.get(SystemSetting, lr.SETTING_KEY)
    if row is None:
        db.add(SystemSetting(key=lr.SETTING_KEY, value=doc))
    else:
        row.value = doc
    await db.commit()
    return doc


async def _technician(db: AsyncSession, name: str) -> User:
    user = User(
        name=name,
        email=f"{name.lower().replace(' ', '.')}@exemplo.com",
        password_hash="x",
        role=UserRole.TECHNICIAN,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    return user


async def _ticket(db: AsyncSession, world: World) -> Ticket:
    ticket = Ticket(
        title="Visita na Loja Exemplo",
        customer_id=uuid.UUID(world.customer_id),
        location_id=uuid.UUID(world.location_id),
    )
    db.add(ticket)
    await db.flush()
    return ticket


async def _activity(db: AsyncSession, ticket: Ticket, technician: User) -> TicketActivity:
    """Uma atividade concluída da OS (a visita do lançamento de conclusão)."""
    now = datetime.now(UTC)
    activity = TicketActivity(
        ticket_id=ticket.id,
        seq=1,
        source=ActivitySource.NATIVE,
        technician_id=technician.id,
        helper_ids=[],
        arrived_at=now - timedelta(hours=2),
        arrival_source=ArrivalSource.APP,
        finished_at=now - timedelta(hours=1),
        result=ActivityResult.COMPLETED,
        opened_at=now - timedelta(hours=3),
    )
    db.add(activity)
    await db.flush()
    return activity


def _coded(caught: pytest.ExceptionInfo[CodedError], code: str, status: int, text_: str) -> None:
    assert (caught.value.code, caught.value.status_code, str(caught.value)) == (code, status, text_)


def _occurrence(kind: str) -> str:
    return f"{kind}:{uuid.uuid4()}"


async def _adjust(db: AsyncSession, technician: User, actor: User, points: int) -> E:
    return await ledger.adjust(
        db, technician, points=points, reason=REASON, actor=actor, request_id=uuid.uuid4()
    )


# ------------------------------------------------------------------ regras e ativação


@requires_db
async def test_refuses_until_rules_are_approved_and_active(
    engine: AsyncEngine, world: World
) -> None:
    """(1) Com as sugestões a validar, LEVEL_RULES_PENDING com as regras que o lançamento lê; tudo
    aprovado mas sem `activated_at` (ninguém grava nesta etapa), LEVEL_NOT_ACTIVE. A abertura não
    pede o elo ativo: a ativação abre os saldos antes de gravar `activated_at`."""
    async with _maker(engine)() as db:
        tech = await db.get(User, world.tech.user.id)
        sup = await db.get(User, world.supervisor.user.id)
        assert tech is not None and sup is not None
        with pytest.raises(CodedError) as caught:
            await ledger.open_balance(db, tech, 73, sup)
        _coded(
            caught,
            "LEVEL_RULES_PENDING",
            422,
            "Falta aprovar as regras do elo: Abertura por atendimentos, Faixas de pontos, "
            "Bônus de abertura, Saldo mínimo",
        )
        completion = {"kind": K.COMPLETION, "points": 7, "reason": "Atendimento concluído"}
        with pytest.raises(CodedError) as caught:
            await ledger.post(db, tech, **completion, occurrence=_occurrence("c"), actor=None)
        _coded(
            caught,
            "LEVEL_RULES_PENDING",
            422,
            "Falta aprovar as regras do elo: Faixas de pontos, Saldo mínimo",
        )

        # Aprovadas só as faixas de pontos: falta o resto do que o lançamento lê.
        await _activate(db, active=False, approved=False)
        row = await db.get(SystemSetting, lr.SETTING_KEY)
        assert row is not None
        doc = lr.normalize(row.value)  # cópia nova: o JSONB é regravado
        bands = doc["items"]["points_bands"]
        bands["approved"] = {"value": bands["value"], "text": "", "at": AT, "by": None}
        row.value = doc
        await db.commit()
        with pytest.raises(CodedError) as caught:
            await ledger.post(db, tech, **completion, occurrence=_occurrence("c"), actor=None)
        _coded(caught, "LEVEL_RULES_PENDING", 422, "Falta aprovar as regras do elo: Saldo mínimo")

        await _activate(db, active=False)
        opening = await ledger.open_balance(db, tech, 73, sup)
        assert (opening.kind, opening.balance_after) == (K.OPENING, 1001)
        await db.commit()
        with pytest.raises(CodedError) as caught:
            await ledger.post(db, tech, **completion, occurrence=_occurrence("c"), actor=None)
        _coded(caught, "LEVEL_NOT_ACTIVE", 422, "O elo por pontos ainda não está ativo")
        with pytest.raises(CodedError) as caught:
            await _adjust(db, tech, sup, 10)
        _coded(caught, "LEVEL_NOT_ACTIVE", 422, "O elo por pontos ainda não está ativo")
        with pytest.raises(CodedError) as caught:
            await ledger.reverse(db, opening.id, reason=REASON, actor=sup)
        _coded(caught, "LEVEL_NOT_ACTIVE", 422, "O elo por pontos ainda não está ativo")
        assert [e.seq for e in await db.scalars(select(E))] == [1]


# ------------------------------------------------------------------ abertura


@requires_db
async def test_opening(engine: AsyncEngine, world: World) -> None:
    """(2) 73 atendimentos: Prata com 1.001, seq 1, a contagem e o motivo; repetida, 409; analista,
    422; sem abertura, nada entra."""
    async with _maker(engine)() as db:
        await _activate(db)
        tech = await db.get(User, world.tech.user.id)
        other = await db.get(User, world.tech_other.user.id)
        analyst = await db.get(User, world.analyst.user.id)
        sup = await db.get(User, world.supervisor.user.id)
        assert tech and other and analyst and sup

        entry = await ledger.open_balance(db, tech, 73, sup)
        assert (entry.seq, entry.kind, entry.points, entry.rule_points) == (
            1,
            K.OPENING,
            1001,
            None,
        )
        assert (entry.balance_before, entry.balance_after) == (0, 1001)
        assert (entry.tier_before, entry.tier_after) == (None, T.SILVER)
        assert (entry.opening_count, entry.reason) == (73, "Abertura: 73 atendimentos concluídos")
        assert (entry.occurrence, entry.generation) == (f"opening:{tech.id}", 0)
        assert (entry.created_by_id, entry.reverses_id, entry.ticket_id) == (sup.id, None, None)
        await db.commit()

        with pytest.raises(CodedError) as caught:
            await ledger.open_balance(db, tech, 10, sup)
        _coded(caught, "LEVEL_DUPLICATE", 409, "Esta ocorrência já foi lançada no elo")

        for call in (
            ledger.open_balance(db, analyst, 10, sup),
            ledger.post(
                db,
                analyst,
                kind=K.COMPLETION,
                points=7,
                reason="Atendimento concluído",
                occurrence=_occurrence("c"),
                actor=None,
            ),
            _adjust(db, analyst, sup, 10),
        ):
            with pytest.raises(CodedError) as caught:
                await call
            _coded(caught, "LEVEL_NOT_TECHNICIAN", 422, "Pontos só para técnicos")

        with pytest.raises(CodedError) as caught:
            await ledger.post(
                db,
                other,
                kind=K.COMPLETION,
                points=7,
                reason="Atendimento concluído",
                occurrence=_occurrence("c"),
                actor=None,
            )
        _coded(caught, "LEVEL_NO_OPENING", 422, "O técnico ainda não tem saldo de abertura")
        with pytest.raises(CodedError) as caught:
            await _adjust(db, other, sup, 10)
        _coded(caught, "LEVEL_NO_OPENING", 422, "O técnico ainda não tem saldo de abertura")

        one = await ledger.open_balance(db, other, 1, None)  # Sistema
        assert (one.reason, one.created_by_id) == ("Abertura: 1 atendimento concluído", None)
        assert (one.tier_after, one.points) == (T.BRONZE, 200)
        many = await ledger.open_balance(db, await _technician(db, "Tecnico Alfa"), 12000, None)
        assert many.reason == "Abertura: 12.000 atendimentos concluídos"
        for count in (-1, True, 2.0):
            with pytest.raises(ValueError):
                await ledger.open_balance(
                    db, await _technician(db, f"Tecnico {count}"), count, None
                )


@requires_db
async def test_opening_tiers_current_and_balances(engine: AsyncEngine, world: World) -> None:
    """(3) As divisas da abertura pela contagem, o saldo pelo último lançamento (`current`, um
    técnico; `balances`, vários) e as divisas da categoria pelo saldo, lançamento a lançamento."""
    cases = [
        (0, T.BRONZE, 200),
        (50, T.BRONZE, 200),
        (51, T.SILVER, 1001),
        (100, T.SILVER, 1001),
        (101, T.GOLD, 1501),
        (150, T.GOLD, 1501),
        (151, T.DIAMOND, 1950),
        (12000, T.DIAMOND, 1950),
    ]
    async with _maker(engine)() as db:
        await _activate(db)
        sup = await db.get(User, world.supervisor.user.id)
        assert sup is not None
        techs: list[User] = []
        for count, tier, points in cases:
            tech = await _technician(db, f"Tecnico {count}")
            entry = await ledger.open_balance(db, tech, count, None)
            assert (entry.tier_after, entry.points, entry.balance_after) == (tier, points, points)
            techs.append(tech)
        nobody = await _technician(db, "Tecnico Sem Saldo")
        await db.commit()

        assert await ledger.current(db, nobody.id) is None
        assert await ledger.balances(db, []) == {}
        found = await ledger.balances(db, [t.id for t in techs] + [nobody.id, techs[0].id])
        assert set(found) == {t.id for t in techs}
        for tech, (count, tier, points) in zip(techs, cases, strict=True):
            balance = found[tech.id]
            assert (balance.technician_id, balance.points, balance.tier) == (tech.id, points, tier)
            assert balance.seq == 1 and balance.at is not None, count
            assert await ledger.current(db, tech.id) == balance

        # Pelo saldo: abaixo da Prata é Bronze, mesmo negativo; cada divisa sobe ou desce na hora.
        bronze = techs[0]
        steps = [
            (700, 900, T.BRONZE),
            (1, 901, T.SILVER),
            (499, 1400, T.SILVER),
            (1, 1401, T.GOLD),
            (448, 1849, T.GOLD),
            (1, 1850, T.DIAMOND),
            (-1, 1849, T.GOLD),
            (-1899, -50, T.BRONZE),
        ]
        tier_before = T.BRONZE
        for points, balance_after, tier in steps:
            entry = await _adjust(db, bronze, sup, points)
            assert (entry.points, entry.balance_after) == (points, balance_after)
            assert (entry.tier_before, entry.tier_after) == (tier_before, tier)
            tier_before = tier
        await db.commit()
        last = await ledger.current(db, bronze.id)
        assert last is not None
        assert (last.seq, last.points, last.tier) == (1 + len(steps), -50, T.BRONZE)
        assert (await ledger.balances(db, [bronze.id]))[bronze.id] == last


@requires_db
async def test_diamond_has_no_ceiling(engine: AsyncEngine, world: World) -> None:
    """(4) 151 atendimentos abrem o Diamante com 1.950; +10.000 vai a 11.950, ainda Diamante, e
    continua somando."""
    async with _maker(engine)() as db:
        await _activate(db)
        sup = await db.get(User, world.supervisor.user.id)
        tech = await db.get(User, world.tech.user.id)
        assert sup and tech
        opening = await ledger.open_balance(db, tech, 151, None)
        assert (opening.tier_after, opening.balance_after) == (T.DIAMOND, 1950)
        up = await _adjust(db, tech, sup, 10000)
        assert (up.balance_after, up.tier_before, up.tier_after) == (11950, T.DIAMOND, T.DIAMOND)
        more = await _adjust(db, tech, sup, 10000)
        assert (more.balance_after, more.tier_after) == (21950, T.DIAMOND)


# ------------------------------------------------------------------ saldo mínimo


@requires_db
async def test_minimum_balance(engine: AsyncEngine, world: World) -> None:
    """(5) Em zero, a perda para no zero e guarda os pontos pedidos (`rule_points`); o ajuste que
    não muda nada é recusado; o estorno é a diferença no histórico válido refeito: o do ganho tira
    só o que ficou, e o da perda que o zero já tinha engolido não cria pontos (antes dos dois
    lançamentos o saldo era 0). Negativo, a perda entra inteira. A mudança a validar não vale: só a
    aprovada."""
    async with _maker(engine)() as db:
        await _activate(db, min_balance="zero")
        sup = await db.get(User, world.supervisor.user.id)
        assert sup is not None
        tech = await _technician(db, "Tecnico Alfa")
        await ledger.open_balance(db, tech, 0, None)  # Bronze, 200

        cut = await _adjust(db, tech, sup, -300)
        assert (cut.points, cut.rule_points) == (-200, -300)
        assert (cut.balance_before, cut.balance_after, cut.tier_after) == (200, 0, T.BRONZE)
        with pytest.raises(CodedError) as caught:
            await _adjust(db, tech, sup, -50)
        _coded(
            caught,
            "LEVEL_ADJUST_NO_EFFECT",
            422,
            "Com o saldo mínimo em zero, este ajuste não muda o saldo",
        )
        late = await ledger.post(
            db,
            tech,
            kind=K.LATE,
            points=-4,
            reason="Chegada fora do SLA",
            occurrence=_occurrence("late"),
            actor=None,
        )
        assert (late.points, late.rule_points, late.balance_after) == (0, -4, 0)

        gain = await _adjust(db, tech, sup, 100)
        loss = await _adjust(db, tech, sup, -80)
        assert (gain.balance_after, loss.balance_after, loss.rule_points) == (100, 20, None)
        undo = await ledger.reverse(db, gain.id, reason=REASON, actor=sup)
        assert (undo.points, undo.rule_points, undo.balance_after) == (-20, -100, 0)
        back = await ledger.reverse(db, loss.id, reason=REASON, actor=sup)
        assert (back.points, back.rule_points, back.balance_after) == (0, 80, 0)
        await db.commit()

        await _activate(db, min_balance="negative")
        other = await _technician(db, "Tecnico Beta")
        await ledger.open_balance(db, other, 0, None)
        negative = await _adjust(db, other, sup, -300)
        assert (negative.points, negative.rule_points) == (-300, None)
        assert (negative.balance_after, negative.tier_after) == (-100, T.BRONZE)
        await db.commit()

        # Saldo mínimo mudado para zero e ainda a validar: vale o aprovado (negativo).
        row = await db.get(SystemSetting, lr.SETTING_KEY)
        assert row is not None
        doc = lr.normalize(row.value)
        doc["items"]["min_balance"]["value"] = "zero"
        row.value = doc
        await db.commit()
        assert lr.activation_missing(doc, await lr.current_confirmers(db)) == ["min_balance"]
        still = await _adjust(db, other, sup, -100)
        assert (still.points, still.rule_points, still.balance_after) == (-100, None, -200)


# ------------------------------------------------------------------ estorno e ocorrência


@requires_db
async def test_reversal(engine: AsyncEngine, world: World) -> None:
    """(6) O estorno lança os pontos ao contrário, com a mesma OS e atividade, `reverses_id`, a
    ocorrência dele, o motivo e o autor; de novo, 409; do estorno e da recategorização, 422; o
    original fica como estava."""
    async with _maker(engine)() as db:
        await _activate(db)
        tech = await db.get(User, world.tech.user.id)
        sup = await db.get(User, world.supervisor.user.id)
        assert tech and sup
        ticket = await _ticket(db, world)
        await ledger.open_balance(db, tech, 73, None)
        # A atividade existe (Etapa 2: activity_id é FK para ticket_activities).
        activity = (await _activity(db, ticket, tech)).id
        gain = await ledger.post(
            db,
            tech,
            kind=K.COMPLETION,
            points=12,
            reason="  Atendimento   concluído ",
            occurrence=f"completion:{activity}:{tech.id}",
            actor=None,
            ticket_id=ticket.id,
            activity_id=activity,
        )
        assert (gain.reason, gain.balance_after, gain.created_by_id) == (
            "Atendimento concluído",
            1013,
            None,
        )
        await db.commit()

        undo = await ledger.reverse(db, gain.id, reason=" Lançado\tna OS errada ", actor=sup)
        assert (undo.kind, undo.points, undo.reverses_id) == (K.REVERSAL, -12, gain.id)
        assert (undo.seq, undo.balance_before, undo.balance_after) == (3, 1013, 1001)
        assert (undo.occurrence, undo.generation) == (f"reversal:{gain.id}", 0)
        assert (undo.ticket_id, undo.activity_id) == (ticket.id, activity)
        assert (undo.created_by_id, undo.reason) == (sup.id, "Lançado na OS errada")
        assert (undo.tier_before, undo.tier_after) == (T.SILVER, T.SILVER)
        await db.commit()

        with pytest.raises(CodedError) as caught:
            await ledger.reverse(db, gain.id, reason=REASON, actor=sup)
        _coded(caught, "LEVEL_ALREADY_REVERSED", 409, "Este lançamento já foi estornado")
        with pytest.raises(CodedError) as caught:
            await ledger.reverse(db, undo.id, reason=REASON, actor=sup)
        _coded(caught, "LEVEL_NOT_REVERSIBLE", 422, "Estorno e recategorização não se estornam")
        recategorization = await ledger.post(
            db,
            tech,
            kind=K.RECATEGORIZATION,
            points=0,
            reason="Faixas novas aprovadas",
            occurrence=_occurrence("recategorization"),
            actor=None,
        )
        assert recategorization.balance_after == 1001
        with pytest.raises(CodedError) as caught:
            await ledger.reverse(db, recategorization.id, reason=REASON, actor=sup)
        _coded(caught, "LEVEL_NOT_REVERSIBLE", 422, "Estorno e recategorização não se estornam")
        with pytest.raises(CodedError) as caught:
            await ledger.reverse(db, gain.id, reason="curto", actor=sup)
        _coded(caught, "LEVEL_REASON", 422, "Escreva o motivo com 10 a 500 caracteres")
        with pytest.raises(NotFound) as missing:
            await ledger.reverse(db, uuid.uuid4(), reason=REASON, actor=sup)
        assert str(missing.value) == "Lançamento não encontrado"
        await db.commit()

    async with _maker(engine)() as db:
        original = await db.get(E, gain.id)
        assert original is not None
        assert (original.points, original.balance_before, original.balance_after) == (
            12,
            1001,
            1013,
        )
        assert (original.reverses_id, original.reason) == (None, "Atendimento concluído")
        rows = list(await db.scalars(select(E).where(E.technician_id == tech.id).order_by(E.seq)))
        assert [(e.seq, e.kind) for e in rows] == [
            (1, K.OPENING),
            (2, K.COMPLETION),
            (3, K.REVERSAL),
            (4, K.RECATEGORIZATION),
        ]
        current = await ledger.current(db, tech.id)
        assert current is not None and (current.points, current.seq) == (1001, 4)


@requires_db
async def test_same_occurrence_once_per_generation(engine: AsyncEngine, world: World) -> None:
    """(7) A mesma ocorrência não entra duas vezes (409); estornada, a correção entra na geração
    seguinte, e só uma vez."""
    async with _maker(engine)() as db:
        await _activate(db)
        tech = await db.get(User, world.tech.user.id)
        sup = await db.get(User, world.supervisor.user.id)
        assert tech and sup
        await ledger.open_balance(db, tech, 73, None)
        occurrence = f"abandonment:{uuid.uuid4()}"
        abandonment = {"kind": K.ABANDONMENT, "reason": "Abandono confirmado", "actor": sup}
        first = await ledger.post(db, tech, points=-80, occurrence=occurrence, **abandonment)
        assert (first.generation, first.balance_after) == (0, 921)
        with pytest.raises(CodedError) as caught:
            await ledger.post(db, tech, points=-80, occurrence=occurrence, **abandonment)
        _coded(caught, "LEVEL_DUPLICATE", 409, "Esta ocorrência já foi lançada no elo")

        await ledger.reverse(db, first.id, reason=REASON, actor=sup)
        second = await ledger.post(db, tech, points=-90, occurrence=occurrence, **abandonment)
        assert (second.generation, second.balance_before, second.balance_after) == (1, 1001, 911)
        with pytest.raises(CodedError) as caught:
            await ledger.post(db, tech, points=-90, occurrence=occurrence, **abandonment)
        _coded(caught, "LEVEL_DUPLICATE", 409, "Esta ocorrência já foi lançada no elo")
        await ledger.reverse(db, second.id, reason=REASON, actor=sup)
        third = await ledger.post(db, tech, points=-85, occurrence=occurrence, **abandonment)
        assert (third.generation, third.balance_after) == (2, 916)
        await db.commit()


# ------------------------------------------------------------------ correção pelo histórico refeito

# (pontos aplicados, rule_points, saldo depois, categoria depois)
Expected = tuple[int, int | None, int, LevelTier]
# Os casos da §14.2: cada passo é ((operação, argumento), esperado em zero, esperado em negativo;
# None = o mesmo de zero). "reverse" e "again" apontam o passo (índice) estornado ou lançado de
# novo; "open" depois do 1º passo é a abertura de novo (geração 1).
CORRECTIONS: dict[str, list[tuple[tuple[str, int], Expected, Expected | None]]] = {
    "A": [
        (("open", 73), (1001, None, 1001, T.SILVER), None),
        (("abandonment", -80), (-80, None, 921, T.SILVER), None),
        (("reverse", 0), (-921, -1001, 0, T.BRONZE), (-1001, None, -80, T.BRONZE)),
        (("open", 101), (1421, 1501, 1421, T.GOLD), (1501, None, 1421, T.GOLD)),
    ],
    "B": [
        (("open", 0), (200, None, 200, T.BRONZE), None),
        (("abandonment", -80), (-80, None, 120, T.BRONZE), None),
        (("abandonment", -80), (-80, None, 40, T.BRONZE), None),
        (("reverse", 0), (-40, -200, 0, T.BRONZE), (-200, None, -160, T.BRONZE)),
        (("open", 73), (841, 1001, 841, T.BRONZE), (1001, None, 841, T.BRONZE)),
    ],
    "C": [
        (("open", 0), (200, None, 200, T.BRONZE), None),
        (("adjust", 100), (100, None, 300, T.BRONZE), None),
        (("adjust", -280), (-280, None, 20, T.BRONZE), None),
        (("reverse", 1), (-20, -100, 0, T.BRONZE), (-100, None, -80, T.BRONZE)),
        (("reverse", 2), (200, 280, 200, T.BRONZE), (280, None, 200, T.BRONZE)),
    ],
    "D": [
        (("open", 0), (200, None, 200, T.BRONZE), None),
        (("adjust", -80), (-80, None, 120, T.BRONZE), None),
        (("adjust", -150), (-120, -150, 0, T.BRONZE), (-150, None, -30, T.BRONZE)),
        (("reverse", 1), (50, 80, 50, T.BRONZE), (80, None, 50, T.BRONZE)),
    ],
    "E": [
        (("open", 0), (200, None, 200, T.BRONZE), None),
        (("completion", 10), (10, None, 210, T.BRONZE), None),
        (("adjust", -1000), (-210, -1000, 0, T.BRONZE), (-1000, None, -790, T.BRONZE)),
        (("reverse", 1), (0, -10, 0, T.BRONZE), (-10, None, -800, T.BRONZE)),
        (("again", 1), (0, 10, 0, T.BRONZE), (10, None, -790, T.BRONZE)),
    ],
    # F (além da §14.2): o E até a conclusão de novo; sai a penalidade, e a conclusão lançada de
    # novo com 0 passa a valer os 10 dela; o estorno dela tira esses 10 (mais que os 0 aplicados).
    "F": [
        (("open", 0), (200, None, 200, T.BRONZE), None),
        (("completion", 10), (10, None, 210, T.BRONZE), None),
        (("adjust", -1000), (-210, -1000, 0, T.BRONZE), (-1000, None, -790, T.BRONZE)),
        (("reverse", 1), (0, -10, 0, T.BRONZE), (-10, None, -800, T.BRONZE)),
        (("again", 1), (0, 10, 0, T.BRONZE), (10, None, -790, T.BRONZE)),
        (("reverse", 2), (210, None, 210, T.BRONZE), (1000, None, 210, T.BRONZE)),
        (("reverse", 4), (-10, 0, 200, T.BRONZE), (-10, None, 200, T.BRONZE)),
    ],
}


async def _correction_step(
    db: AsyncSession, tech: User, sup: User, op: str, arg: int, done: list[E]
) -> E:
    """Um passo dos casos da §14.2 (`done` = os lançamentos dos passos anteriores)."""
    if op == "open":
        return await ledger.open_balance(db, tech, arg, sup)
    if op == "adjust":
        return await _adjust(db, tech, sup, arg)
    if op == "reverse":
        return await ledger.reverse(db, done[arg].id, reason=REASON, actor=sup)
    if op == "again":
        original = done[arg]
        rule = original.rule_points if original.rule_points is not None else original.points
        return await ledger.post(
            db,
            tech,
            kind=original.kind,
            points=rule,
            reason=original.reason,
            occurrence=original.occurrence,
            actor=None,
        )
    kind = {"abandonment": K.ABANDONMENT, "completion": K.COMPLETION}[op]
    return await ledger.post(
        db,
        tech,
        kind=kind,
        points=arg,
        reason=LEVEL_ENTRY_KIND_LABELS[kind],
        occurrence=_occurrence(op),
        actor=sup if kind == K.ABANDONMENT else None,
    )


@requires_db
@pytest.mark.parametrize("mode", ["zero", "negative"])
async def test_corrections_follow_the_rebuilt_history(
    engine: AsyncEngine, world: World, mode: str
) -> None:
    """(§14.2) Os casos A a E (e o F) nos dois modos, com os números exatos: o estorno é a
    diferença do histórico válido refeito sem o original e com ele (`rule_points` = os aplicados do
    original ao contrário, quando outro), e o lançamento de novo (geração 1) entra no lugar da
    ocorrência (`rule_points` = os da regra, quando outro). Em zero, a correção nunca apaga
    penalidade nem cria pontos; em negativo, tudo é exato."""
    async with _maker(engine)() as db:
        await _activate(db, min_balance=mode)
        sup = await db.get(User, world.supervisor.user.id)
        assert sup is not None
        for case, steps in CORRECTIONS.items():
            tech = await _technician(db, f"Tecnico {case}")
            done: list[E] = []
            for (op, arg), zero, negative in steps:
                entry = await _correction_step(db, tech, sup, op, arg, done)
                expected = negative if mode == "negative" and negative is not None else zero
                got = (entry.points, entry.rule_points, entry.balance_after, entry.tier_after)
                assert got == expected, (case, mode, op, arg)
                if op == "reverse":
                    assert entry.reverses_id == done[arg].id
                again = op == "again" or (op == "open" and bool(done))
                assert entry.generation == (1 if again else 0), (case, op)
                if done:
                    assert entry.balance_before == done[-1].balance_after
                done.append(entry)
            last = await ledger.current(db, tech.id)
            assert last is not None
            assert (last.points, last.seq) == (done[-1].balance_after, len(steps)), case

        # O ajuste de novo (o mesmo diálogo) que o histórico refeito engole: em zero, o 422 do
        # ajuste sem efeito; em negativo, exato.
        tech = await _technician(db, "Tecnico Ajuste")
        await ledger.open_balance(db, tech, 0, sup)
        dialog = {"reason": REASON, "actor": sup, "request_id": uuid.uuid4()}
        gain = await ledger.adjust(db, tech, points=100, **dialog)
        await _adjust(db, tech, sup, -1000)
        undo = await ledger.reverse(db, gain.id, reason=REASON, actor=sup)
        again = ledger.adjust(db, tech, points=100, **dialog)
        if mode == "zero":
            assert (undo.points, undo.rule_points, undo.balance_after) == (0, -100, 0)
            with pytest.raises(CodedError) as caught:
                await again
            _coded(
                caught,
                "LEVEL_ADJUST_NO_EFFECT",
                422,
                "Com o saldo mínimo em zero, este ajuste não muda o saldo",
            )
        else:
            assert (undo.points, undo.rule_points, undo.balance_after) == (-100, None, -800)
            entry = await again
            assert (entry.points, entry.rule_points, entry.generation) == (100, None, 1)
            assert entry.balance_after == -700
        await db.commit()


@requires_db
@pytest.mark.parametrize(("before", "after"), [("zero", "negative"), ("negative", "zero")])
async def test_corrections_refuse_a_history_that_no_longer_matches(
    engine: AsyncEngine, world: World, before: str, after: str
) -> None:
    """(14.7) O saldo mínimo trocado com pontos no livro (a central recusa, 422
    LEVEL_MIN_BALANCE_LOCKED; aqui, direto no documento): o saldo gravado deixa de ser o do
    histórico refeito, e o estorno e o lançamento de novo dão 409 LEVEL_HISTORY_MISMATCH sem lançar
    nada (de zero para negativo, o estorno da perda cortada criaria 800 pontos; de negativo para
    zero, a penalidade estornada ficaria). O lançamento novo segue sobre o saldo gravado."""
    async with _maker(engine)() as db:
        await _activate(db, min_balance=before)
        sup = await db.get(User, world.supervisor.user.id)
        assert sup is not None
        tech = await _technician(db, "Tecnico Troca")
        await ledger.open_balance(db, tech, 0, None)  # Bronze, 200
        penalty = await _adjust(db, tech, sup, -1000)
        dialog = {"reason": REASON, "actor": sup, "request_id": uuid.uuid4()}
        gain = await ledger.adjust(db, tech, points=100, **dialog)
        await ledger.reverse(db, gain.id, reason=REASON, actor=sup)
        stored = await ledger.current(db, tech.id)
        assert stored is not None and stored.points == (0 if before == "zero" else -800)
        await db.commit()

        await _activate(db, min_balance=after)
        attempts = (
            lambda: ledger.reverse(db, penalty.id, reason=REASON, actor=sup),
            lambda: ledger.adjust(db, tech, points=100, **dialog),
        )
        for attempt in attempts:
            with pytest.raises(CodedError) as caught:
                await attempt()
            _coded(
                caught,
                "LEVEL_HISTORY_MISMATCH",
                409,
                "O saldo do técnico não confere com o histórico do elo: a correção não foi lançada",
            )
        count = select(func.count()).select_from(E).where(E.technician_id == tech.id)
        assert await db.scalar(count) == 4

        more = await _adjust(db, tech, sup, 50)
        assert (more.balance_before, more.balance_after) == (stored.points, stored.points + 50)
        await db.commit()


def _opening_points(count: int) -> int:
    """A abertura com as sugestões do QA: o início da faixa da contagem + 100."""
    return 1950 if count >= 151 else 1501 if count >= 101 else 1001 if count >= 51 else 200


@dataclass
class _Gone:
    """Uma ocorrência estornada (pode entrar de novo): o tipo, a última geração e, no ajuste, o id
    do diálogo."""

    kind: LevelEntryKind
    generation: int
    dialog: uuid.UUID | None


@dataclass
class _Model:
    """O modelo de referência, em Python puro: o histórico válido refeito pela regra da §14.2. Cada
    ocorrência tem a posição da 1ª vez que entrou no livro e, enquanto vale, (lançamento, pontos da
    regra, pontos aplicados)."""

    mode: str
    order: dict[str, int] = field(default_factory=dict)
    valid: dict[str, tuple[uuid.UUID, int, int]] = field(default_factory=dict)
    gone: dict[str, _Gone] = field(default_factory=dict)

    def balance(self, *, without: str | None = None, extra: tuple[str, int] | None = None) -> int:
        """Os válidos (menos `without`; mais `extra` = (ocorrência, regra), no lugar dela ou no
        fim) na ordem da ocorrência, do zero, com o saldo mínimo a cada passo."""
        steps = [(self.order[o], rule) for o, (_, rule, _) in self.valid.items() if o != without]
        if extra is not None:
            steps.append((self.order.get(extra[0], len(self.order)), extra[1]))
        balance = 0
        for _, points in sorted(steps):
            if self.mode == "zero" and points < 0:
                points = max(points, -max(balance, 0))
            balance += points
        return balance


@dataclass
class _Run:
    """Uma sequência sorteada: a sessão, o técnico, quem lança, o sorteio e o modelo."""

    db: AsyncSession
    tech: User
    sup: User
    rng: random.Random
    model: _Model


def _within(applied: int, rule: int) -> bool:
    """O aplicado entre 0 e o da regra (ganho de 0 até a regra; perda da regra até 0)."""
    return 0 <= applied <= rule if rule >= 0 else rule <= applied <= 0


def _key(rng: random.Random) -> uuid.UUID:
    """Um id tirado do sorteio: as chaves (e a ordem em que são sorteadas) se repetem a cada
    rodada."""
    return uuid.UUID(int=rng.getrandbits(128))


# As operações sorteadas depois da abertura, com o peso de cada uma.
OPERATIONS = {"adjust": 2, "completion": 1, "abandonment": 1, "reverse": 2, "again": 2}
NEW_KINDS = {
    "open": K.OPENING,
    "adjust": K.ADJUSTMENT,
    "completion": K.COMPLETION,
    "abandonment": K.ABANDONMENT,
}
OPENING_COUNTS = (0, 50, 51, 73, 100, 101, 150, 151, 400)


async def _random_reverse(run: _Run, where: object) -> None:
    """Estorna um lançamento válido qualquer e confere com o modelo."""
    model = run.model
    occurrence = run.rng.choice(sorted(model.valid))
    entry_id, rule, applied = model.valid[occurrence]
    expected = model.balance(without=occurrence) - model.balance()
    entry = await ledger.reverse(run.db, entry_id, reason=REASON, actor=run.sup)
    assert (entry.points, entry.reverses_id) == (expected, entry_id), where
    assert entry.rule_points == (-applied if -applied != expected else None), where
    assert _within(entry.points, -rule), where
    original = await run.db.get(E, entry_id)
    assert original is not None
    kind = LevelEntryKind(original.kind)
    dialog = uuid.UUID(occurrence.split(":", 1)[1]) if kind == K.ADJUSTMENT else None
    model.gone[occurrence] = _Gone(kind, original.generation, dialog)
    del model.valid[occurrence]


async def _random_post(run: _Run, op: str, where: object) -> None:
    """Lança uma ocorrência nova (abertura, ajuste, conclusão, abandono) ou, em "again", de novo
    uma estornada, e confere com o modelo (o ajuste que não mudaria o saldo é recusado)."""
    db, tech, sup, rng, model = run.db, run.tech, run.sup, run.rng, run.model
    occurrence = ""
    gone: _Gone | None = None
    if op == "again":
        occurrence = rng.choice(sorted(model.gone))
        gone = model.gone[occurrence]
    kind = gone.kind if gone is not None else NEW_KINDS[op]
    if kind == K.OPENING:
        count = rng.choice(OPENING_COUNTS)
        rule, occurrence = _opening_points(count), f"opening:{tech.id}"
        call = ledger.open_balance(db, tech, count, sup)
    elif kind == K.ADJUSTMENT:
        dialog = gone.dialog if gone is not None and gone.dialog else _key(rng)
        rule = rng.choice((rng.randint(1, 400), -rng.randint(1, 1200)))
        occurrence = f"adjustment:{dialog}"
        call = ledger.adjust(db, tech, points=rule, reason=REASON, actor=sup, request_id=dialog)
    else:
        gain = kind == K.COMPLETION
        rule = rng.randint(1, 30) if gain else -rng.randint(80, 200)
        occurrence = occurrence or f"{kind.value}:{_key(rng)}"
        call = ledger.post(
            db,
            tech,
            kind=kind,
            points=rule,
            reason=LEVEL_ENTRY_KIND_LABELS[kind],
            occurrence=occurrence,
            actor=None if gain else sup,
        )
    expected = model.balance(extra=(occurrence, rule)) - model.balance()
    if kind == K.ADJUSTMENT and expected == 0:
        with pytest.raises(CodedError) as caught:
            await call
        assert caught.value.code == "LEVEL_ADJUST_NO_EFFECT", where
        return
    entry = await call
    generation = gone.generation + 1 if gone is not None else 0
    assert (entry.occurrence, entry.generation) == (occurrence, generation), where
    assert entry.points == expected, where
    assert entry.rule_points == (rule if rule != expected else None), where
    assert _within(entry.points, rule), where
    model.order.setdefault(occurrence, len(model.order))
    model.valid[occurrence] = (entry.id, rule, entry.points)
    model.gone.pop(occurrence, None)


@requires_db
@pytest.mark.parametrize("mode", ["zero", "negative"])
async def test_random_sequences_match_the_rebuilt_history(
    engine: AsyncEngine, world: World, mode: str
) -> None:
    """(§14.2) 25 sequências de 8 operações sorteadas com semente fixa, nos dois modos: abertura,
    ajustes ±, conclusões, abandonos, estorno de um lançamento válido qualquer e o lançamento de
    novo de uma ocorrência estornada. Depois de cada uma, o saldo do livro é o do modelo de
    referência; em zero, nunca negativo; o ganho e a perda aplicados ficam entre 0 e o da regra (no
    estorno, entre 0 e a regra do original ao contrário)."""
    rng = random.Random(f"elo-14.2-{mode}")
    names, weights = list(OPERATIONS), list(OPERATIONS.values())
    bands = lr.QA_VALUES["points_bands"]
    async with _maker(engine)() as db:
        await _activate(db, min_balance=mode)
        sup = await db.get(User, world.supervisor.user.id)
        assert sup is not None
        for n in range(25):
            model = _Model(mode)
            run = _Run(db, await _technician(db, f"Tecnico Sorteio {n}"), sup, rng, model)
            for step in range(8):
                op = "open" if step == 0 else rng.choices(names, weights)[0]
                if (op == "reverse" and not model.valid) or (op == "again" and not model.gone):
                    op = "adjust"
                where = (mode, n, step, op)
                if op == "reverse":
                    await _random_reverse(run, where)
                else:
                    await _random_post(run, op, where)
                last = await ledger.current(db, run.tech.id)
                assert last is not None
                assert last.points == model.balance(), where
                assert last.tier == lr.tier_for_balance(bands, last.points), where
                if mode == "zero":
                    assert last.points >= 0, where
            await db.commit()


# ------------------------------------------------------------------ ajuste


@requires_db
async def test_adjustment_needs_points_reason_and_author(engine: AsyncEngine, world: World) -> None:
    """(8) Ajuste de −10.000 a 10.000, diferente de zero, com motivo de 10 a 500 caracteres (o texto
    limpo é o gravado) e o autor; o mesmo diálogo duas vezes, 409. Abertura, ajuste e estorno só
    pelas funções próprias; o sinal de cada tipo é conferido antes do banco."""
    async with _maker(engine)() as db:
        await _activate(db)
        tech = await db.get(User, world.tech.user.id)
        sup = await db.get(User, world.supervisor.user.id)
        assert tech and sup
        ticket = await _ticket(db, world)
        await ledger.open_balance(db, tech, 73, None)

        for points in (0, 10001, -10001, True, 1.5, "10"):
            with pytest.raises(CodedError) as caught:
                await ledger.adjust(
                    db, tech, points=points, reason=REASON, actor=sup, request_id=uuid.uuid4()
                )
            _coded(
                caught,
                "LEVEL_ADJUST_POINTS",
                422,
                "Use um número inteiro de −10.000 a 10.000, diferente de zero",
            )
        for reason in ("", "   curto   ", "x" * 501, None, "​" * 12, "abc\u0000defgh"):
            with pytest.raises(CodedError) as caught:
                await ledger.adjust(
                    db, tech, points=5, reason=reason, actor=sup, request_id=uuid.uuid4()
                )
            _coded(caught, "LEVEL_REASON", 422, "Escreva o motivo com 10 a 500 caracteres")
        with pytest.raises(ValueError):
            await ledger.adjust(
                db, tech, points=5, reason=REASON, actor=None, request_id=uuid.uuid4()
            )

        request = uuid.uuid4()
        entry = await ledger.adjust(
            db,
            tech,
            points=-10000,
            reason="  Ajuste\tcombinado   com a operação ",
            actor=sup,
            request_id=request,
            ticket_id=ticket.id,
        )
        assert (entry.kind, entry.points, entry.balance_after) == (K.ADJUSTMENT, -10000, -8999)
        assert (entry.reason, entry.created_by_id) == ("Ajuste combinado com a operação", sup.id)
        assert (entry.occurrence, entry.ticket_id) == (f"adjustment:{request}", ticket.id)
        with pytest.raises(CodedError) as caught:
            await ledger.adjust(db, tech, points=10, reason=REASON, actor=sup, request_id=request)
        _coded(caught, "LEVEL_DUPLICATE", 409, "Esta ocorrência já foi lançada no elo")
        top = await _adjust(db, tech, sup, 10000)
        assert top.balance_after == 1001
        exact = await ledger.adjust(
            db, tech, points=1, reason="x" * 500, actor=sup, request_id=uuid.uuid4()
        )
        assert len(exact.reason) == 500

        for kind in (K.OPENING, K.ADJUSTMENT, K.REVERSAL):
            with pytest.raises(ValueError):
                await ledger.post(
                    db, tech, kind=kind, points=5, reason=REASON, occurrence="x", actor=sup
                )
        for kind, points in (
            (K.COMPLETION, 0),
            (K.ON_TIME, -1),
            (K.LATE, 1),
            (K.ABANDONMENT, 80),
            (K.REWORK_FAILURE, 1),
            (K.RECATEGORIZATION, 1),
            (K.COMPLETION, True),
        ):
            with pytest.raises(ValueError):
                await ledger.post(
                    db, tech, kind=kind, points=points, reason=REASON, occurrence="x", actor=None
                )
        with pytest.raises(ValueError):
            await ledger.post(
                db, tech, kind=K.COMPLETION, points=5, reason="  ", occurrence="x", actor=None
            )
        await db.commit()


# ------------------------------------------------------------------ banco


async def _insert(conn: AsyncConnection, **values: Any) -> None:
    columns = ", ".join(values)
    params = ", ".join(f":{key}" for key in values)
    await conn.execute(
        text(f"INSERT INTO technician_level_entries ({columns}) VALUES ({params})"), values
    )


async def _refused(engine: AsyncEngine, sql: str, params: dict[str, Any]) -> IntegrityError:
    """O erro do banco para `sql` (numa transação desfeita)."""
    async with engine.connect() as conn:
        with pytest.raises(IntegrityError) as caught:
            await conn.execute(text(sql), params)
        await conn.rollback()
    return caught.value


async def _refused_insert(engine: AsyncEngine, **values: Any) -> IntegrityError:
    async with engine.connect() as conn:
        with pytest.raises(IntegrityError) as caught:
            await _insert(conn, **values)
        await conn.rollback()
    return caught.value


@requires_db
async def test_entries_never_change(engine: AsyncEngine, world: World) -> None:
    """(9) UPDATE e DELETE por SQL: o gatilho recusa com o nome dele (a API responde a frase); as
    FKs não deixam apagar técnico, autor nem OS; os checks barram saldo errado e o resto que o
    serviço já confere; os índices de reserva barram a ordem e a ocorrência repetidas. TRUNCATE
    (a limpeza) passa."""
    async with _maker(engine)() as db:
        await _activate(db)
        tech = await _technician(db, "Tecnico Alfa")
        sup = await db.get(User, world.supervisor.user.id)
        assert sup is not None
        ticket = await _ticket(db, world)
        opening = await ledger.open_balance(db, tech, 73, None)
        adjustment = await ledger.adjust(
            db,
            tech,
            points=5,
            reason=REASON,
            actor=sup,
            request_id=uuid.uuid4(),
            ticket_id=ticket.id,
        )
        await db.commit()

    for sql in (
        "UPDATE technician_level_entries SET reason = 'Outro motivo qualquer' WHERE id = :id",
        "UPDATE technician_level_entries SET points = points WHERE id = :id",
        "DELETE FROM technician_level_entries WHERE id = :id",
    ):
        error = await _refused(engine, sql, {"id": opening.id})
        assert constraint_name(error) == IMMUTABLE == "technician_level_entries_immutable"
        assert db_sqlstate(error) == "23001"
        assert integrity_message(error) == IMMUTABLE_MESSAGE
        assert IMMUTABLE_MESSAGE == "Lançamento de pontos não muda nem se apaga: use o estorno"

    for sql, params, name in (
        ("DELETE FROM users WHERE id = :id", {"id": tech.id}, "technician_id_users"),
        ("DELETE FROM tickets WHERE id = :id", {"id": ticket.id}, "ticket_id_tickets"),
    ):
        error = await _refused(engine, sql, params)
        assert constraint_name(error) == f"fk_technician_level_entries_{name}"
        assert db_sqlstate(error) == "23503"

    base: dict[str, Any] = {
        "technician_id": tech.id,
        "seq": 3,
        "kind": "adjustment",
        "points": 10,
        "balance_before": 1006,
        "balance_after": 1016,
        "tier_before": "silver",
        "tier_after": "silver",
        "reason": REASON,
        "generation": 0,
        "created_by_id": sup.id,
    }
    newcomer = await _technician_on(engine, "Tecnico Beta")
    checks: list[tuple[dict[str, Any], str]] = [
        ({"balance_after": 1015}, "balance"),
        ({"seq": 0}, "counters"),
        ({"generation": -1}, "counters"),
        ({"technician_id": newcomer, "seq": 1, "balance_before": 0, "balance_after": 10}, "first"),
        ({"tier_before": None}, "tier_before"),
        ({"reverses_id": opening.id}, "reversal"),
        ({"kind": "reversal"}, "reversal"),
        ({"created_by_id": None}, "author"),
        ({"reason": "   "}, "reason"),
        ({"opening_count": 3}, "opening_count"),
        ({"rule_points": 10}, "rule_points"),
        ({"kind": "completion", "points": -10, "balance_after": 996}, "sign"),
        ({"kind": "completion", "points": 0, "balance_after": 1006}, "sign"),
        ({"kind": "on_time", "points": 0, "rule_points": -3, "balance_after": 1006}, "sign"),
        ({"kind": "abandonment"}, "sign"),
        ({"kind": "recategorization"}, "sign"),
        ({"points": 0, "balance_after": 1006}, "sign"),
        ({"kind": "bonus"}, "sign"),
    ]
    for changes, check in checks:
        values = {**base, "id": uuid.uuid4(), "occurrence": _occurrence("sql"), **changes}
        error = await _refused_insert(engine, **values)
        assert constraint_name(error) == f"ck_technician_level_entries_{check}", changes
        assert db_sqlstate(error) == "23514", changes
    # O estorno e o lançamento de novo aplicam outro valor que o da regra, para mais ou para menos,
    # e a conclusão de novo pode aplicar 0 (§14.2): o banco aceita (numa transação desfeita).
    for changes in (
        {"rule_points": 20},
        {"rule_points": -5},
        {"kind": "completion", "points": 0, "rule_points": 10, "balance_after": 1006},
    ):
        values = {**base, "id": uuid.uuid4(), "occurrence": _occurrence("sql"), **changes}
        async with engine.connect() as conn:
            await _insert(conn, **values)
            await conn.rollback()

    for changes, name, message in (
        ({"seq": 2}, "seq", "Outro lançamento deste técnico entrou agora. Tente de novo"),
        (
            {"occurrence": adjustment.occurrence},
            "occurrence",
            "Esta ocorrência já foi lançada no elo",
        ),
    ):
        values = {"id": uuid.uuid4(), "occurrence": _occurrence("sql"), **base, **changes}
        error = await _refused_insert(engine, **values)
        assert constraint_name(error) == f"uq_technician_level_entries_{name}"
        assert integrity_message(error) == message

    # Um estorno por lançamento (o serviço confere antes; o índice fica de reserva).
    async with _maker(engine)() as db:
        tech_row = await db.get(User, tech.id)
        sup_row = await db.get(User, sup.id)
        assert tech_row and sup_row
        undo = await ledger.reverse(db, adjustment.id, reason=REASON, actor=sup_row)
        await db.commit()
    twice = {
        **base,
        "id": uuid.uuid4(),
        "seq": 4,
        "kind": "reversal",
        "points": -5,
        "balance_before": 1001,
        "balance_after": 996,
        "occurrence": _occurrence("reversal"),
        "reverses_id": adjustment.id,
    }
    error = await _refused_insert(engine, **twice)
    assert constraint_name(error) == "uq_technician_level_entries_reverses_id"
    assert integrity_message(error) == "Este lançamento já foi estornado"
    assert undo.seq == 3

    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE technician_level_entries"))
        assert await conn.scalar(text("SELECT count(*) FROM technician_level_entries")) == 0


async def _technician_on(engine: AsyncEngine, name: str) -> uuid.UUID:
    async with _maker(engine)() as db:
        user = await _technician(db, name)
        await db.commit()
        return user.id


@requires_db
async def test_demo_wipe_truncates_the_ledger(engine: AsyncEngine, world: World) -> None:
    """(14.5) A limpeza da demonstração (importador do Field Control) tira o livro por TRUNCATE (o
    gatilho de linha não dispara) e conta 0 nele: o asyncpg dá −1 no TRUNCATE, e nenhuma contagem
    sai negativa. Etapa 2: também saem a abertura do elo (registro, revisões e o registro da
    ativação) e as atividades com as marcas, na ordem das FKs (o livro aponta para a atividade), e o
    elo volta a inativo com a versão seguinte (as regras e as aprovações ficam)."""
    async with _maker(engine)() as db:
        await _activate(db)
        tech = await db.get(User, world.tech.user.id)
        sup = await db.get(User, world.supervisor.user.id)
        assert tech and sup
        await ledger.open_balance(db, tech, 73, None)
        await _adjust(db, tech, sup, 5)
        ticket = await _ticket(db, world)
        now = datetime.now(UTC)
        activity = await _activity(db, ticket, tech)
        await ledger.post(
            db,
            tech,
            kind=K.COMPLETION,
            points=7,
            reason="Atendimento concluído: OS-000123 · atividade 1",
            occurrence=f"completion:{activity.id}:{tech.id}",
            actor=None,
            ticket_id=ticket.id,
            activity_id=activity.id,
        )
        db.add(TicketActivityBackfill(ticket_id=ticket.id))
        db.add(
            LevelOpeningReview(
                activity_id=activity.id,
                decision=OpeningDecision.COUNT,
                activity_technician_id=tech.id,
                reason=REASON,
                decided_by_id=sup.id,
                decided_at=now,
            )
        )
        db.add(
            LevelOpening(
                activated_at=now,
                activated_by_id=sup.id,
                cutoff_at=now,
                fingerprint="0123456789abcdef",
                rules={},
                totals={},
                technicians=[],
            )
        )
        db.add(
            LevelOpeningRecord(
                activity_id=activity.id,
                ticket_id=ticket.id,
                technician_id=tech.id,
                credited_id=tech.id,
                status=OpeningRecordStatus.COUNTED,
                finished_at=activity.finished_at,
            )
        )
        await db.commit()
        setting = await db.get(SystemSetting, lr.SETTING_KEY)
        assert setting is not None
        version = setting.value["version"]

        wiped = await wipe_demo(db)
        assert wiped["technician_level_entries"] == 0
        assert min(wiped.values()) >= 0 and wiped["users"] == 5
        assert await db.scalar(select(func.count()).select_from(E)) == 0
        for table in (
            "level_opening_records",
            "level_opening_reviews",
            "level_openings",
            "ticket_activities",
            "ticket_activity_backfill",
        ):
            assert wiped[table] == 1, table
            assert await db.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table
        assert wiped["level.rules"] == 1
        doc = await db.scalar(
            text("SELECT value FROM system_settings WHERE key = :k"), {"k": lr.SETTING_KEY}
        )
        assert (doc["activated_at"], doc["activated_by"]) == (None, None)
        assert doc["version"] == version + 1
        assert doc["items"]["count_bands"]["approved"] is not None
        await db.rollback()


# ------------------------------------------------------------------ concorrência


@requires_db
async def test_parallel_adjustments_chain(engine: AsyncEngine, world: World) -> None:
    """(10) Dois ajustes do mesmo técnico ao mesmo tempo: o segundo espera a trava do técnico e
    encadeia no primeiro (seq 2 e 3, saldo antes = saldo depois do outro)."""
    maker = _maker(engine)
    async with maker() as db:
        await _activate(db)
        tech = await db.get(User, world.tech.user.id)
        assert tech is not None
        await ledger.open_balance(db, tech, 73, None)
        await db.commit()
    locked = asyncio.Event()

    async def adjust(points: int, *, first: bool) -> tuple[int, int, int]:
        if not first:
            await locked.wait()
        async with maker() as db:
            technician = await db.get(User, world.tech.user.id)
            actor = await db.get(User, world.supervisor.user.id)
            assert technician and actor
            entry = await ledger.adjust(
                db,
                technician,
                points=points,
                reason=REASON,
                actor=actor,
                request_id=uuid.uuid4(),
            )
            if first:
                locked.set()
                await asyncio.sleep(0.3)  # o outro pedido chega e espera a trava do técnico
            await db.commit()
            return entry.seq, entry.balance_before, entry.balance_after

    one, two = await asyncio.gather(adjust(10, first=True), adjust(20, first=False))
    assert one == (2, 1001, 1011)
    assert two == (3, 1011, 1031)
    async with maker() as db:
        last = await ledger.current(db, world.tech.user.id)
        assert last is not None and (last.seq, last.points) == (3, 1031)
