"""Elo por pontos (Etapa 2): a abertura pelo histórico de atendimentos e a ativação.

**O que conta** (`classify`, puro). Recebidos = atividades concluídas com o fim até o corte (agora
na simulação; o instante da ativação no registro), fora as OS ainda marcadas para montar pelo
histórico, na ordem (fim, seq, id). Cada uma cai na 1ª regra que valer: 1. sem técnico
identificável; 2. o responsável não é técnico; 3. a OS está cancelada; 4. nativa concluída sem
chegada; 5. o mesmo técnico de novo na OS (a 1ª que passou nas regras 1 a 4 conta; as seguintes
esperam revisão); senão conta. Auxiliar não conta (aparece como informação).

**Revisão** (level_opening_reviews, por cima): "Não contar" tira qualquer recebido; "Contar" põe a
exceção para o técnico dela ou para o escolhido (regras 1 e 2, ou nome repetido: outro cadastro do
mesmo grupo, inclusive o que conta por padrão, que sai do cadastro original). Vale enquanto a
atividade tem o mesmo motivo e o mesmo técnico da hora da revisão e, com técnico escolhido, ele
ainda é técnico; senão fica desatualizada e vale a situação de agora (`settle`). Situação final:
conta, contada na revisão, não conta ou a revisar (fora até a revisão).

**Por técnico** (todos com papel técnico, de qualquer situação e acesso): os considerados
(creditados a ele), os a revisar da atividade dele, como auxiliar, a contagem de hoje até o corte
(`file_count`: o atendimento das Estatísticas, numa consulta agrupada), a categoria pela abertura
por atendimentos e a abertura (início da faixa de pontos + bônus). A impressão (`fingerprint`)
junta as três regras e a categoria de cada técnico: contagem que muda sem mudar categoria não muda
a impressão. Com OS por montar, a simulação não aparece (parcial); só com falhas, aparece sem elas.

**Travas.** Revisar e ativar pegam a trava exclusiva das regras: esperam os lançamentos e os
efeitos das atividades em curso (que pegam a compartilhada) e conferem o elo ativo depois dela. A
ativação lê o corte no relógio do servidor logo depois da trava, confere regras, histórico, livro
vazio e a impressão, abre todos os saldos em lote, grava o registro (level_openings e
level_opening_records, sem FK para a OS: nada que ela grava pega a linha de uma OS) e o
`activated_at`, numa transação. Técnicos (`base.technicians` em Visualizar) é conferido aqui antes
de travar ou gravar, menos no `prepare` (só conta OS). Fila: a OS de outra fila vem mascarada e
revisar nela dá 403 QUEUE_FORBIDDEN; as contagens ficam globais.

Não importa tickets no topo: a máscara vem de technician_levels.hidden_tickets e o 403 importa
dentro da função.
"""

import copy
import hashlib
import json
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, insert, or_, select, union
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import permissions
from app.core.config import settings
from app.core.enums import (
    ActivityResult,
    ActivitySource,
    LevelTier,
    OpeningDecision,
    OpeningExceptionKind,
    OpeningRecordStatus,
    OperationalStatus,
    TicketStatus,
    UserRole,
)
from app.core.labels import LEVEL_TIER_LABELS
from app.core.text import clean, fold
from app.db.base import utcnow
from app.models import (
    LevelOpening,
    LevelOpeningRecord,
    LevelOpeningReview,
    TechnicianLevelEntry,
    Ticket,
    TicketActivity,
    TicketActivityBackfill,
    User,
)
from app.models.ticket import ticket_helpers
from app.schemas.common import Ref
from app.schemas.level_opening import (
    LevelOpeningFailedTicket,
    LevelOpeningKindCount,
    LevelOpeningOut,
    LevelOpeningPreparation,
    LevelOpeningPrepareOut,
    LevelOpeningRecordOut,
    LevelOpeningRecordsPage,
    LevelOpeningRepeatedName,
    LevelOpeningRepeatedTechnician,
    LevelOpeningReviewIn,
    LevelOpeningReviewOut,
    LevelOpeningReviewResult,
    LevelOpeningRules,
    LevelOpeningTechnician,
    LevelOpeningTicketRef,
    RecordFilter,
)
from app.schemas.level_rules import RULE_KEYS, RULE_LABELS
from app.schemas.ticket import format_ticket_code
from app.services import access, level_ledger, level_rules, technician_levels
from app.services import ticket_activities_history as history
from app.services.errors import AccessDenied, CodedError, NotFound

X = OpeningExceptionKind
ST = OpeningRecordStatus
D = OpeningDecision

# As três regras da abertura (a simulação, a impressão e o registro).
OPENING_KEYS: tuple[str, ...] = ("count_bands", "points_bands", "opening_bonus")
# A ativação grava as aberturas e os registros pelo INSERT do Core, em blocos (o asyncpg aceita até
# 32.767 argumentos por comando).
INSERT_CHUNK = 1000
# As OS que falharam ao montar, na Situação (as primeiras por id).
FAILED_SHOWN = 50
TECHNICIANS_ITEM = "base.technicians"
KIND_ORDER: tuple[OpeningExceptionKind, ...] = tuple(OpeningExceptionKind)
CONSIDERED = frozenset({ST.COUNTED, ST.INCLUDED})
REVIEWED = frozenset({ST.INCLUDED, ST.EXCLUDED})

# Erros (servidor: sem ponto final).
ACTIVATION_DISABLED = "A ativação do elo por pontos ainda não foi liberada neste servidor"
ALREADY_ACTIVE = "O elo por pontos já está ativo"
HISTORY_NOT_READY = "O histórico ainda não está pronto: faltam {n} OS"
LEDGER_NOT_EMPTY = "Já há lançamentos no livro de pontos: a ativação não roda"
OPENING_CHANGED = "A simulação mudou: confira de novo antes de ativar"
OPENING_CLOSED = "A abertura já foi registrada: não muda mais aqui"
OPENING_RECORD = "Só atendimentos concluídos entram na abertura"
COUNT_DEFAULT = "Este atendimento já conta"
TECHNICIAN_NEEDED = "Escolha o técnico que fez o atendimento"
TECHNICIAN_EXTRA = (
    "Só sem técnico identificável, com responsável que não é técnico ou com nome repetido se "
    "escolhe o técnico"
)
TECHNICIAN_GROUP = "Escolha outro cadastro com o mesmo nome"
DUPLICATE = "Este técnico já tem um atendimento contado nesta OS"
REVIEW_CHANGED = "Outra pessoa revisou estes atendimentos agora: confira de novo"
RECORD_NOT_FOUND = "Atendimento não encontrado"


# ------------------------------------------------------------------ classificação (pura)


@dataclass(frozen=True)
class Completed:
    """Um atendimento concluído como a classificação lê: a atividade, a OS e o papel do técnico."""

    activity_id: uuid.UUID
    ticket_id: uuid.UUID
    number: int
    seq: int
    technician_id: uuid.UUID | None
    technician_name: str | None
    technician_role: UserRole | None
    source: ActivitySource
    arrived_at: datetime | None
    finished_at: datetime
    ticket_status: TicketStatus
    helper_ids: tuple[uuid.UUID, ...] = ()


@dataclass
class Record:
    """Um recebido com a situação: o motivo da exceção (`kind`, None = conta por padrão), a
    situação final, quem recebe o atendimento (`credited_id`) e a revisão, desatualizada ou não."""

    activity_id: uuid.UUID
    ticket_id: uuid.UUID
    number: int
    seq: int
    technician_id: uuid.UUID | None
    technician_name: str | None
    source: ActivitySource
    finished_at: datetime
    kind: OpeningExceptionKind | None
    status: OpeningRecordStatus
    credited_id: uuid.UUID | None
    helper_ids: tuple[uuid.UUID, ...] = ()
    review: LevelOpeningReview | None = None
    stale: bool = False


def classify(rows: Sequence[Completed]) -> list[OpeningExceptionKind | None]:
    """O motivo de cada recebido, na ordem dada (fim, seq, id), pela 1ª regra que valer; None =
    conta. A regra 5 olha só as concluídas anteriores do mesmo técnico na mesma OS que passaram
    nas regras 1 a 4 (a revisão não muda quem é a 1ª)."""
    first: set[tuple[uuid.UUID, uuid.UUID]] = set()
    kinds: list[OpeningExceptionKind | None] = []
    for row in rows:
        kind: OpeningExceptionKind | None
        if row.technician_id is None:
            kind = X.NO_TECHNICIAN
        elif row.technician_role != UserRole.TECHNICIAN:
            kind = X.NOT_TECHNICIAN
        elif row.ticket_status == TicketStatus.CANCELLED:
            kind = X.CANCELLED_TICKET
        elif row.source == ActivitySource.NATIVE and row.arrived_at is None:
            kind = X.NO_ARRIVAL
        elif (row.ticket_id, row.technician_id) in first:
            kind = X.DUPLICATE
        else:
            kind = None
            first.add((row.ticket_id, row.technician_id))
        kinds.append(kind)
    return kinds


def review_holds(
    review: LevelOpeningReview,
    kind: OpeningExceptionKind | None,
    technician_id: uuid.UUID | None,
    technicians: set[uuid.UUID] | frozenset[uuid.UUID],
) -> bool:
    """A revisão vale: o mesmo motivo e o mesmo técnico da hora da revisão e, no "Contar" com
    técnico escolhido, ele ainda tem papel técnico."""
    if review.kind != kind or review.activity_technician_id != technician_id:
        return False
    if review.decision == D.COUNT and review.technician_id is not None:
        return review.technician_id in technicians
    return True


def settle(
    kind: OpeningExceptionKind | None,
    technician_id: uuid.UUID | None,
    review: LevelOpeningReview | None,
    technicians: set[uuid.UUID] | frozenset[uuid.UUID],
) -> tuple[OpeningRecordStatus, uuid.UUID | None, bool]:
    """(situação final, creditado, revisão desatualizada) de um recebido."""
    if review is not None and review_holds(review, kind, technician_id, technicians):
        if review.decision == D.EXCLUDE:
            return ST.EXCLUDED, None, False
        credited = review.technician_id or technician_id
        if credited is not None:
            return ST.INCLUDED, credited, False
    stale = review is not None
    if kind is None:
        return ST.COUNTED, technician_id, stale
    return ST.PENDING, None, stale


def status_matches(record: Record, wanted: RecordFilter) -> bool:
    """O filtro de situação dos registros ("reviewed" = contada na revisão ou não conta)."""
    if wanted == "all":
        return True
    if wanted == "reviewed":
        return record.status in REVIEWED
    return record.status == wanted


# ------------------------------------------------------------------ leitura do banco


@dataclass(frozen=True)
class Tech:
    id: uuid.UUID
    name: str
    email: str
    operational_status: OperationalStatus


async def technicians_now(db: AsyncSession) -> list[Tech]:
    """Todos com papel técnico, de qualquer situação e acesso, em ordem de id."""
    rows = await db.execute(
        select(User.id, User.name, User.email, User.operational_status)
        .where(User.role == UserRole.TECHNICIAN)
        .order_by(User.id)
    )
    return [Tech(*row) for row in rows.all()]


async def completed(
    db: AsyncSession, cutoff: datetime, ticket_ids: Iterable[uuid.UUID] | None = None
) -> list[Completed]:
    """Os recebidos (concluídas com o fim até o corte, fora as OS ainda marcadas para montar pelo
    histórico), na ordem (fim, seq, id); `ticket_ids`: só essas OS."""
    A = TicketActivity
    marked = (
        select(TicketActivityBackfill.ticket_id)
        .where(TicketActivityBackfill.ticket_id == A.ticket_id)
        .exists()
    )
    stmt = (
        select(
            A.id,
            A.ticket_id,
            Ticket.number,
            A.seq,
            A.technician_id,
            A.technician_name,
            User.role,
            A.source,
            A.arrived_at,
            A.finished_at,
            Ticket.status,
            A.helper_ids,
        )
        .join(Ticket, Ticket.id == A.ticket_id)
        .outerjoin(User, User.id == A.technician_id)
        .where(A.result == ActivityResult.COMPLETED, A.finished_at <= cutoff, ~marked)
        .order_by(A.finished_at, A.seq, A.id)
    )
    if ticket_ids is not None:
        stmt = stmt.where(A.ticket_id.in_(list(ticket_ids)))
    out: list[Completed] = []
    for row in (await db.execute(stmt)).all():
        *head, helpers = row
        out.append(Completed(*head, helper_ids=tuple(helpers or ())))
    return out


async def classify_records(
    db: AsyncSession,
    cutoff: datetime,
    technicians: set[uuid.UUID] | frozenset[uuid.UUID],
    ticket_ids: Iterable[uuid.UUID] | None = None,
) -> list[Record]:
    """Os recebidos com o motivo, a revisão e a situação final (`technicians`: os ids com papel
    técnico agora). Com `ticket_ids`, só essas OS (a regra 5 e os considerados são por OS)."""
    rows = await completed(db, cutoff, ticket_ids)
    kinds = classify(rows)
    stmt = select(LevelOpeningReview)
    if ticket_ids is not None:
        stmt = stmt.where(LevelOpeningReview.activity_id.in_([row.activity_id for row in rows]))
    reviews = {review.activity_id: review for review in await db.scalars(stmt)}
    out: list[Record] = []
    for row, kind in zip(rows, kinds, strict=True):
        review = reviews.get(row.activity_id)
        status, credited, stale = settle(kind, row.technician_id, review, technicians)
        out.append(
            Record(
                activity_id=row.activity_id,
                ticket_id=row.ticket_id,
                number=row.number,
                seq=row.seq,
                technician_id=row.technician_id,
                technician_name=row.technician_name,
                source=row.source,
                finished_at=row.finished_at,
                kind=kind,
                status=status,
                credited_id=credited,
                helper_ids=row.helper_ids,
                review=review,
                stale=stale,
            )
        )
    return out


async def file_counts(db: AsyncSession, cutoff: datetime) -> dict[uuid.UUID, int]:
    """A contagem de hoje até o corte (a das Estatísticas, technician_levels.attended_clause sem
    janela): por técnico, as OS resolvidas ou fechadas até o corte, com visita (chegada ou Field
    Control), em que ele é o responsável ou outro técnico de agora; uma por OS, numa consulta."""
    done = (
        Ticket.status.in_((TicketStatus.RESOLVED, TicketStatus.CLOSED)),
        Ticket.resolved_at.is_not(None),
        Ticket.resolved_at <= cutoff,
        or_(Ticket.arrived_at.is_not(None), Ticket.legacy.is_not(None)),
    )
    own = select(Ticket.assignee_id.label("user_id"), Ticket.id.label("ticket_id")).where(
        Ticket.assignee_id.is_not(None), *done
    )
    joined = (
        select(
            ticket_helpers.c.user_id.label("user_id"), ticket_helpers.c.ticket_id.label("ticket_id")
        )
        .join(Ticket, Ticket.id == ticket_helpers.c.ticket_id)
        .where(*done)
    )
    both = union(own, joined).subquery()
    rows = await db.execute(select(both.c.user_id, func.count()).group_by(both.c.user_id))
    return {user_id: int(count) for user_id, count in rows.all()}


async def _context(db: AsyncSession, records: Sequence[Record]) -> dict[str, Any]:
    tickets = await db.scalar(select(func.count()).select_from(Ticket))
    by_result = (
        await db.execute(
            select(TicketActivity.result, func.count()).group_by(TicketActivity.result)
        )
    ).all()
    results = {ActivityResult(result).value: int(count) for result, count in by_result}
    return {
        "tickets": int(tickets or 0),
        "tickets_with_completed": len({record.ticket_id for record in records}),
        "activities": sum(results.values()),
        "results": results,
    }


# ------------------------------------------------------------------ simulação


@dataclass(frozen=True)
class RulesInUse:
    """As regras da abertura que a simulação usa: com as 13 aprovadas, as que valem; senão, as de
    agora (com o que falta, como em GET /level-rules)."""

    approved: bool
    missing: dict[str, list[str]]
    values: dict[str, Any]


async def rules_in_use(db: AsyncSession, doc: Mapping[str, Any]) -> RulesInUse:
    confirmers = await level_rules.current_confirmers(db)
    state = level_rules.states(doc, confirmers)
    missing = {
        "define": [key for key in RULE_KEYS if state[key] == "pending"],
        "approve": [key for key in RULE_KEYS if state[key] == "to_validate"],
    }
    approved = not missing["define"] and not missing["approve"]
    source = level_rules.effective(doc) if approved else level_rules.values_of(doc)
    values = {key: copy.deepcopy(source.get(key)) for key in OPENING_KEYS}
    return RulesInUse(approved, missing, values)


@dataclass
class TechnicianLine:
    """Um técnico na simulação (e no registro, `level_openings.technicians`)."""

    id: uuid.UUID
    counted: int
    pending: int
    helper: int
    file_count: int
    tier: LevelTier
    opening_points: int

    def stored(self) -> dict[str, Any]:
        return {
            "technician_id": str(self.id),
            "counted": self.counted,
            "pending": self.pending,
            "helper": self.helper,
            "file_count": self.file_count,
            "tier": self.tier.value,
            "opening_points": self.opening_points,
        }


@dataclass
class Simulation:
    cutoff: datetime
    values: dict[str, Any]
    records: list[Record]
    technicians: list[TechnicianLine]
    fingerprint: str
    totals: dict[str, Any]
    reconciliation: dict[str, Any]
    context: dict[str, Any] = field(default_factory=dict)


def opening_points(values: Mapping[str, Any], tier: LevelTier) -> int:
    return level_rules.opening_balance(values["points_bands"], values["opening_bonus"], tier)


def fingerprint(values: Mapping[str, Any], lines: Iterable[TechnicianLine]) -> str:
    """16 hex do sha256 das três regras e da categoria de cada técnico (ordenado)."""
    payload = {
        "rules": {key: values[key] for key in OPENING_KEYS},
        "techs": sorted([str(line.id), line.tier.value] for line in lines),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def totals(values: Mapping[str, Any], lines: Sequence[TechnicianLine]) -> dict[str, Any]:
    by_tier = Counter(line.tier for line in lines)
    return {
        "technicians": len(lines),
        "tiers": [
            {
                "tier": tier.value,
                "technicians": by_tier.get(tier, 0),
                "opening_points": opening_points(values, tier),
            }
            for tier in level_rules.TIERS
        ],
    }


def reconciliation(records: Sequence[Record]) -> dict[str, Any]:
    """Recebidos = considerados (por padrão e na revisão) + revisados para não contar + a
    revisar, por motivo."""
    status = Counter(record.status for record in records)
    pending = Counter(record.kind for record in records if record.status == ST.PENDING)
    return {
        "received": len(records),
        "counted": {
            "total": status[ST.COUNTED] + status[ST.INCLUDED],
            "by_default": status[ST.COUNTED],
            "by_review": status[ST.INCLUDED],
        },
        "excluded": status[ST.EXCLUDED],
        "pending": [
            {"kind": kind.value, "count": pending[kind]} for kind in KIND_ORDER if pending.get(kind)
        ],
    }


async def simulate(
    db: AsyncSession,
    *,
    cutoff: datetime,
    values: Mapping[str, Any],
    technicians: Sequence[Tech],
) -> Simulation:
    """A simulação da abertura no corte, com as regras dadas, para todos os técnicos."""
    ids = frozenset(tech.id for tech in technicians)
    records = await classify_records(db, cutoff, ids)
    counted = Counter(
        record.credited_id
        for record in records
        if record.status in CONSIDERED and record.credited_id is not None
    )
    pending = Counter(
        record.technician_id
        for record in records
        if record.status == ST.PENDING and record.technician_id is not None
    )
    helper = Counter(
        helper_id
        for record in records
        for helper_id in set(record.helper_ids)
        if helper_id != record.technician_id
    )
    files = await file_counts(db, cutoff)
    lines: list[TechnicianLine] = []
    for tech in technicians:
        count = counted.get(tech.id, 0)
        tier = level_rules.tier_for_count(values["count_bands"], count)
        lines.append(
            TechnicianLine(
                id=tech.id,
                counted=count,
                pending=pending.get(tech.id, 0),
                helper=helper.get(tech.id, 0),
                file_count=files.get(tech.id, 0),
                tier=tier,
                opening_points=opening_points(values, tier),
            )
        )
    return Simulation(
        cutoff=cutoff,
        values=dict(values),
        records=records,
        technicians=lines,
        fingerprint=fingerprint(values, lines),
        totals=totals(values, lines),
        reconciliation=reconciliation(records),
        context=await _context(db, records),
    )


# ------------------------------------------------------------------ saída


def _ticket_ref(ticket_id: uuid.UUID, number: int, hidden: bool) -> LevelOpeningTicketRef:
    if hidden:
        return LevelOpeningTicketRef(hidden=True)
    return LevelOpeningTicketRef(id=ticket_id, code=format_ticket_code(number))


def _order(name: str, user_id: uuid.UUID) -> tuple[str, str, str]:
    return (fold(name), name, str(user_id))


def repeated_groups(technicians: Iterable[Tech]) -> list[list[Tech]]:
    """Os cadastros de técnico com o mesmo nome (core.text.fold: sem acento nem maiúsculas), em
    grupos de dois ou mais."""
    groups: dict[str, list[Tech]] = defaultdict(list)
    for tech in technicians:
        key = fold(tech.name)
        if key:
            groups[key].append(tech)
    found = [
        sorted(members, key=lambda t: _order(t.name, t.id))
        for members in groups.values()
        if len(members) > 1
    ]
    return sorted(found, key=lambda members: _order(members[0].name, members[0].id))


def _repeated_out(
    technicians: Iterable[Tech], counted: Mapping[uuid.UUID, int]
) -> list[LevelOpeningRepeatedName]:
    return [
        LevelOpeningRepeatedName(
            name=group[0].name,
            technicians=[
                LevelOpeningRepeatedTechnician(
                    technician=Ref(id=tech.id, name=tech.name), counted=counted.get(tech.id, 0)
                )
                for tech in group
            ],
        )
        for group in repeated_groups(technicians)
    ]


def _technician_out(tech: Tech, line: Mapping[str, Any]) -> LevelOpeningTechnician:
    return LevelOpeningTechnician(
        technician=Ref(id=tech.id, name=tech.name),
        email=tech.email,
        operational_status=tech.operational_status,
        counted=int(line["counted"]),
        pending=int(line["pending"]),
        helper=int(line["helper"]),
        file_count=int(line["file_count"]),
        tier=LevelTier(line["tier"]),
        opening_points=int(line["opening_points"]),
    )


def _rules_out(
    values: Mapping[str, Any], *, approved: bool, missing: Mapping[str, list[str]]
) -> LevelOpeningRules:
    return LevelOpeningRules.model_validate(
        {
            "approved": approved,
            "missing": {"define": list(missing["define"]), "approve": list(missing["approve"])},
            **{key: values[key] for key in OPENING_KEYS},
        }
    )


async def _failed_tickets(db: AsyncSession, viewer: User) -> list[LevelOpeningFailedTicket]:
    """As primeiras OS que falharam ao montar, por id (OS de outra fila, mascarada)."""
    rows = (
        await db.execute(
            select(Ticket.id, Ticket.number)
            .join(TicketActivityBackfill, TicketActivityBackfill.ticket_id == Ticket.id)
            .where(TicketActivityBackfill.failed_at.is_not(None))
            .order_by(Ticket.id)
            .limit(FAILED_SHOWN)
        )
    ).all()
    hidden = await technician_levels.hidden_tickets(db, viewer, [row[0] for row in rows])
    return [
        LevelOpeningFailedTicket(ticket=_ticket_ref(ticket_id, number, ticket_id in hidden))
        for ticket_id, number in rows
    ]


def _not_ready(marks: int) -> CodedError:
    return CodedError(
        HISTORY_NOT_READY.format(n=level_rules.fmt(marks)), "LEVEL_HISTORY_NOT_READY", 422
    )


async def read(db: AsyncSession, viewer: User, *, can_edit: bool) -> LevelOpeningOut:
    """GET /level-opening: a simulação no corte de agora ou, com o elo ativo, o registro da
    ativação. Confere Técnicos (403 do item). Com OS por montar, sem técnicos, totais, conciliação,
    contexto nem impressão (a simulação parcial não aparece); as regras e os nomes repetidos
    continuam (os considerados deles em 0 até o histórico ficar pronto)."""
    permissions.require(viewer, TECHNICIANS_ITEM)
    await access.ensure_system_profiles(db)
    doc = await level_rules.load(db)
    if level_rules.is_active(doc):
        return await registered(db, doc, can_edit=can_edit)
    rules = await rules_in_use(db, doc)
    pending, failed, total = await history.counts(db)
    preparation = LevelOpeningPreparation(
        pending=pending,
        total=total,
        failed=failed,
        failed_tickets=await _failed_tickets(db, viewer) if failed else [],
    )
    cutoff = utcnow()
    techs = await technicians_now(db)
    common: dict[str, Any] = {
        "active": False,
        "activated_at": None,
        "activated_by": None,
        "activation_enabled": settings.LEVEL_ACTIVATION_ENABLED,
        "can_edit": can_edit,
        "cutoff": cutoff,
        "rules": _rules_out(rules.values, approved=rules.approved, missing=rules.missing),
        "preparation": preparation,
    }
    if pending > 0:
        return LevelOpeningOut(
            **common,
            fingerprint=None,
            totals=None,
            reconciliation=None,
            context=None,
            technicians=[],
            repeated_names=_repeated_out(techs, {}),
        )
    sim = await simulate(db, cutoff=cutoff, values=rules.values, technicians=techs)
    by_id = {tech.id: tech for tech in techs}
    lines = sorted(sim.technicians, key=lambda line: _order(by_id[line.id].name, line.id))
    return LevelOpeningOut.model_validate(
        {
            **common,
            "fingerprint": sim.fingerprint,
            "totals": sim.totals,
            "reconciliation": sim.reconciliation,
            "context": sim.context,
            "technicians": [_technician_out(by_id[line.id], line.stored()) for line in lines],
            "repeated_names": _repeated_out(techs, {line.id: line.counted for line in lines}),
        }
    )


async def registered(
    db: AsyncSession, doc: Mapping[str, Any], *, can_edit: bool
) -> LevelOpeningOut:
    """O registro da ativação (elo ativo): as regras, os totais, a conciliação, o contexto, o corte
    e os técnicos gravados, com o nome, o e-mail e a situação do cadastro de agora; a preparação
    zerada. Aberturas posteriores e correções da abertura não entram (ficam na ficha)."""
    zero = LevelOpeningPreparation(pending=0, total=0, failed=0, failed_tickets=[])
    opening = await db.scalar(select(LevelOpening).limit(1))
    if opening is None:
        # Elo ativo sem o registro (documento mudado por fora): sem números.
        effective = level_rules.effective(doc)
        values = (
            effective
            if all(key in effective for key in OPENING_KEYS)
            else level_rules.values_of(doc)
        )
        by = level_rules.person_ref(doc.get("activated_by"))
        at = level_rules.activated_at_of(doc)
        return LevelOpeningOut(
            active=True,
            activated_at=at,
            activated_by=Ref(**by) if by else None,
            activation_enabled=settings.LEVEL_ACTIVATION_ENABLED,
            can_edit=can_edit,
            cutoff=at or utcnow(),
            rules=_rules_out(values, approved=True, missing={"define": [], "approve": []}),
            preparation=zero,
            fingerprint=None,
            totals=None,
            reconciliation=None,
            context=None,
            technicians=[],
            repeated_names=[],
        )
    stored = [line for line in opening.technicians or [] if isinstance(line, Mapping)]
    ids = {uuid.UUID(str(line["technician_id"])) for line in stored}
    rows = await db.execute(
        select(User.id, User.name, User.email, User.operational_status).where(
            User.id.in_(ids | {opening.activated_by_id})
        )
    )
    users = {row[0]: Tech(*row) for row in rows.all()}
    techs = [users[i] for i in ids if i in users]
    lines = sorted(
        (line for line in stored if uuid.UUID(str(line["technician_id"])) in users),
        key=lambda line: _order(
            users[uuid.UUID(str(line["technician_id"]))].name, line["technician_id"]
        ),
    )
    counted = {uuid.UUID(str(line["technician_id"])): int(line["counted"]) for line in stored}
    by_user = users.get(opening.activated_by_id)
    values = {key: (opening.rules.get(key) or {}).get("value") for key in OPENING_KEYS}
    snapshot = opening.totals or {}
    return LevelOpeningOut.model_validate(
        {
            "active": True,
            "activated_at": opening.activated_at,
            "activated_by": {"id": by_user.id, "name": by_user.name} if by_user else None,
            "activation_enabled": settings.LEVEL_ACTIVATION_ENABLED,
            "can_edit": can_edit,
            "cutoff": opening.cutoff_at,
            "rules": _rules_out(values, approved=True, missing={"define": [], "approve": []}),
            "preparation": zero,
            "fingerprint": opening.fingerprint,
            "totals": snapshot.get("totals"),
            "reconciliation": snapshot.get("reconciliation"),
            "context": snapshot.get("context"),
            "technicians": [
                _technician_out(users[uuid.UUID(str(line["technician_id"]))], line)
                for line in lines
            ],
            "repeated_names": _repeated_out(techs, counted),
        }
    )


# ------------------------------------------------------------------ registros (atendimentos)


async def frozen_records(db: AsyncSession) -> list[Record]:
    """Os atendimentos do registro da ativação, como entraram (o técnico, a situação, o motivo e o
    fim gravados), com a revisão congelada (desatualizada quando a decisão não bate com a situação
    gravada)."""
    R = LevelOpeningRecord
    A = TicketActivity
    rows = (
        await db.execute(
            select(
                R.activity_id,
                R.ticket_id,
                Ticket.number,
                A.seq,
                R.technician_id,
                A.technician_name,
                A.source,
                R.finished_at,
                R.kind,
                R.status,
                R.credited_id,
            )
            .join(A, A.id == R.activity_id)
            .join(Ticket, Ticket.id == R.ticket_id)
        )
    ).all()
    reviews = {
        review.activity_id: review for review in await db.scalars(select(LevelOpeningReview))
    }
    out: list[Record] = []
    for row in rows:
        record = Record(*row)
        review = reviews.get(record.activity_id)
        if review is not None:
            record.review = review
            matches = (review.decision == D.EXCLUDE and record.status == ST.EXCLUDED) or (
                review.decision == D.COUNT and record.status == ST.INCLUDED
            )
            record.stale = not matches
        out.append(record)
    return out


async def _names(db: AsyncSession, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = await db.execute(select(User.id, User.name).where(User.id.in_(wanted)))
    return {user_id: name for user_id, name in rows.all()}


def _record_out(
    record: Record, hidden: bool, names: Mapping[uuid.UUID, str]
) -> LevelOpeningRecordOut:
    def ref(user_id: uuid.UUID | None) -> Ref | None:
        if user_id is None or user_id not in names:
            return None
        return Ref(id=user_id, name=names[user_id])

    review = None
    if record.review is not None:
        by = ref(record.review.decided_by_id) or Ref(id=record.review.decided_by_id, name="")
        review = LevelOpeningReviewOut(
            decision=record.review.decision,
            # OS de outra fila: ficam a decisão, o técnico escolhido, quem e quando.
            reason=None if hidden else record.review.reason,
            technician=ref(record.review.technician_id),
            by=by,
            at=record.review.decided_at,
            stale=record.stale,
        )
    return LevelOpeningRecordOut(
        activity_id=record.activity_id,
        ticket=_ticket_ref(record.ticket_id, record.number, hidden),
        seq=record.seq,
        technician=ref(record.technician_id),
        technician_name=record.technician_name,
        credited=ref(record.credited_id),
        finished_at=record.finished_at,
        source=record.source,
        kind=record.kind,
        status=record.status,
        review=review,
    )


async def records(
    db: AsyncSession,
    viewer: User,
    *,
    status: RecordFilter = "pending",
    kind: OpeningExceptionKind | None = None,
    technician_id: uuid.UUID | None = None,
    page: int = 1,
    page_size: int = 50,
) -> LevelOpeningRecordsPage:
    """GET /level-opening/records: os recebidos com a situação, do fim mais recente para o mais
    antigo (depois `seq`), filtrados pela situação (`reviewed` = contada na revisão ou não conta),
    pelo motivo e pelo técnico (o da atividade ou o creditado). `kinds`: a contagem por motivo com
    a situação e o técnico do filtro. OS de outra fila mascarada (sem o motivo da revisão), com as
    contagens globais. Elo ativo: o registro congelado. Com OS por montar: 422."""
    permissions.require(viewer, TECHNICIANS_ITEM)
    doc = await level_rules.load(db)
    if level_rules.is_active(doc):
        items = await frozen_records(db)
    else:
        pending, failed, _ = await history.counts(db)
        if pending:
            raise _not_ready(pending + failed)
        techs = await technicians_now(db)
        items = await classify_records(db, utcnow(), frozenset(tech.id for tech in techs))
    if technician_id is not None:
        items = [r for r in items if technician_id in (r.technician_id, r.credited_id)]
    items = [r for r in items if status_matches(r, status)]
    kinds = Counter(r.kind for r in items if r.kind is not None)
    if kind is not None:
        items = [r for r in items if r.kind == kind]
    items.sort(key=lambda r: (r.seq, str(r.activity_id)))
    items.sort(key=lambda r: r.finished_at, reverse=True)
    shown = items[(page - 1) * page_size : page * page_size]
    hidden = await technician_levels.hidden_tickets(db, viewer, {r.ticket_id for r in shown})
    names = await _names(
        db,
        [
            user_id
            for r in shown
            for user_id in (
                r.technician_id,
                r.credited_id,
                r.review.technician_id if r.review else None,
                r.review.decided_by_id if r.review else None,
            )
        ],
    )
    return LevelOpeningRecordsPage(
        items=[_record_out(r, r.ticket_id in hidden, names) for r in shown],
        total=len(items),
        page=page,
        page_size=page_size,
        kinds=[LevelOpeningKindCount(kind=k, count=kinds[k]) for k in KIND_ORDER if kinds.get(k)],
    )


# ------------------------------------------------------------------ preparar o histórico


async def prepare(db: AsyncSession, *, retry_failed: bool = False) -> LevelOpeningPrepareOut:
    """POST /level-opening/prepare: com `retry_failed`, as OS que falharam voltam à fila (commit);
    depois um bloco do histórico (services/ticket_activities_history.prepare_block) e o progresso.
    Faz commit."""
    if retry_failed:
        await history.retry_failed(db)
        await db.commit()
    await history.prepare_block(db)
    await db.commit()
    pending, failed, total = await history.counts(db)
    return LevelOpeningPrepareOut(pending=pending, total=total, failed=failed)


# ------------------------------------------------------------------ revisões


def _groups_by_member(technicians: Iterable[Tech]) -> dict[uuid.UUID, frozenset[uuid.UUID]]:
    """Cada técnico de um grupo de nomes repetidos → os ids do grupo."""
    out: dict[uuid.UUID, frozenset[uuid.UUID]] = {}
    for group in repeated_groups(technicians):
        ids = frozenset(tech.id for tech in group)
        for tech in group:
            out[tech.id] = ids
    return out


def check_count(
    record: Record,
    chosen: uuid.UUID | None,
    technicians: set[uuid.UUID] | frozenset[uuid.UUID],
    groups: Mapping[uuid.UUID, frozenset[uuid.UUID]],
) -> None:
    """O "Contar" de um recebido: regras 1 e 2 pedem o técnico escolhido (com papel técnico);
    técnico da atividade num grupo de nomes repetidos aceita outro cadastro do grupo (opcional);
    sem técnico escolhido, as regras 3 a 5 contam para o técnico da atividade, e o que já conta
    por padrão dá 422 LEVEL_OPENING_COUNT_DEFAULT; técnico escolhido fora desses casos, 422
    LEVEL_OPENING_TECHNICIAN."""
    if record.kind in (X.NO_TECHNICIAN, X.NOT_TECHNICIAN):
        if chosen is None or chosen not in technicians:
            raise CodedError(TECHNICIAN_NEEDED, "LEVEL_OPENING_TECHNICIAN", 422)
        return
    group = groups.get(record.technician_id) if record.technician_id is not None else None
    if chosen is not None:
        if group is None:
            raise CodedError(TECHNICIAN_EXTRA, "LEVEL_OPENING_TECHNICIAN", 422)
        if chosen == record.technician_id or chosen not in group:
            raise CodedError(TECHNICIAN_GROUP, "LEVEL_OPENING_TECHNICIAN", 422)
        return
    if record.kind is None:
        raise CodedError(COUNT_DEFAULT, "LEVEL_OPENING_COUNT_DEFAULT", 422)


def check_duplicate(
    items: Sequence[Record], ticket_records: Sequence[Record], chosen: uuid.UUID
) -> None:
    """Creditar ao escolhido numa OS em que ele já tem atendimento considerado (conta ou contado
    na revisão, inclusive outro item do mesmo pedido) pede `duplicate`: 422
    LEVEL_OPENING_DUPLICATE."""
    asked = {item.activity_id for item in items}
    by_ticket: dict[uuid.UUID, list[Record]] = defaultdict(list)
    for record in ticket_records:
        by_ticket[record.ticket_id].append(record)
    for item in items:
        for other in by_ticket[item.ticket_id]:
            if other.activity_id == item.activity_id:
                continue
            if other.activity_id in asked or (
                other.status in CONSIDERED and other.credited_id == chosen
            ):
                raise CodedError(DUPLICATE, "LEVEL_OPENING_DUPLICATE", 422)


async def review(
    db: AsyncSession, viewer: User, body: LevelOpeningReviewIn
) -> LevelOpeningReviewResult:
    """POST /level-opening/reviews, tudo ou nada: Técnicos (403, antes da trava); trava exclusiva
    das regras; elo ativo 422 LEVEL_OPENING_CLOSED; OS por montar 422 LEVEL_HISTORY_NOT_READY; cada
    atendimento: inexistente 404, OS de outra fila 403 QUEUE_FORBIDDEN, não recebido 422
    LEVEL_OPENING_RECORD; a revisão gravada diferente da que a tela mostrou (`seen`) 409
    LEVEL_OPENING_REVIEW_CHANGED; "Voltar ao padrão" apaga; "Não contar" sem técnico escolhido;
    "Contar" pelas regras de `check_count` e `check_duplicate`; motivo de 10 a 500 (422
    LEVEL_REASON). Grava com o motivo da exceção e o técnico da atividade de agora."""
    permissions.require(viewer, TECHNICIANS_ITEM)
    await level_rules.lock(db)
    doc = await level_rules.load(db)
    if level_rules.is_active(doc):
        raise CodedError(OPENING_CLOSED, "LEVEL_OPENING_CLOSED", 422)
    pending, failed, _ = await history.counts(db)
    if pending:
        raise _not_ready(pending + failed)
    now = utcnow()
    ids = list(body.activity_ids)
    A = TicketActivity
    found = {
        row[0]: row
        for row in (
            await db.execute(
                select(A.id, A.ticket_id, A.result, A.finished_at).where(A.id.in_(ids))
            )
        ).all()
    }
    if any(activity_id not in found for activity_id in ids):
        raise NotFound(RECORD_NOT_FOUND)
    ticket_ids = {found[activity_id][1] for activity_id in ids}
    if await technician_levels.hidden_tickets(db, viewer, ticket_ids):
        from app.services.tickets import QUEUE_FORBIDDEN

        raise AccessDenied(QUEUE_FORBIDDEN, code="QUEUE_FORBIDDEN")
    marked = set(
        await db.scalars(
            select(TicketActivityBackfill.ticket_id).where(
                TicketActivityBackfill.ticket_id.in_(ticket_ids)
            )
        )
    )
    for activity_id in ids:
        _, ticket_id, result, finished_at = found[activity_id]
        if (
            result != ActivityResult.COMPLETED
            or finished_at is None
            or finished_at > now
            or ticket_id in marked
        ):
            raise CodedError(OPENING_RECORD, "LEVEL_OPENING_RECORD", 422)

    stored = {
        current.activity_id: current
        for current in await db.scalars(
            select(LevelOpeningReview).where(LevelOpeningReview.activity_id.in_(ids))
        )
    }
    for activity_id in ids:
        current = stored.get(activity_id)
        if (current.decided_at if current is not None else None) != body.seen.get(activity_id):
            raise CodedError(REVIEW_CHANGED, "LEVEL_OPENING_REVIEW_CHANGED", 409)

    if body.decision == "clear":
        result = await db.execute(
            delete(LevelOpeningReview)
            .where(LevelOpeningReview.activity_id.in_(ids))
            .execution_options(synchronize_session=False)
        )
        return LevelOpeningReviewResult(updated=max(result.rowcount or 0, 0))  # type: ignore[attr-defined]

    techs = await technicians_now(db)
    tech_ids = frozenset(tech.id for tech in techs)
    ticket_records = await classify_records(db, now, tech_ids, ticket_ids)
    by_id = {record.activity_id: record for record in ticket_records}
    items = [by_id[activity_id] for activity_id in ids]
    chosen = body.technician_id
    if body.decision == "exclude":
        if chosen is not None:
            raise CodedError(TECHNICIAN_EXTRA, "LEVEL_OPENING_TECHNICIAN", 422)
    else:
        groups = _groups_by_member(techs)
        for item in items:
            check_count(item, chosen, tech_ids, groups)
        if chosen is not None and not body.duplicate:
            check_duplicate(items, ticket_records, chosen)
    reason = clean(body.reason) if isinstance(body.reason, str) else ""
    if not level_rules.REASON_MIN <= len(reason) <= level_rules.REASON_MAX:
        raise CodedError(level_ledger.REASON, "LEVEL_REASON", 422)

    decision = OpeningDecision(body.decision)
    rows = [
        {
            "activity_id": item.activity_id,
            "decision": decision,
            "technician_id": chosen if decision == D.COUNT else None,
            "kind": item.kind,
            "activity_technician_id": item.technician_id,
            "reason": reason,
            "decided_by_id": viewer.id,
            "decided_at": now,
        }
        for item in items
    ]
    stmt = pg_insert(LevelOpeningReview.__table__).values(rows)
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=["activity_id"],
            set_={
                key: stmt.excluded[key]
                for key in (
                    "decision",
                    "technician_id",
                    "kind",
                    "activity_technician_id",
                    "reason",
                    "decided_by_id",
                    "decided_at",
                )
            },
        )
    )
    return LevelOpeningReviewResult(updated=len(rows))


# ------------------------------------------------------------------ ativação


def activation_note(lines: Sequence[TechnicianLine]) -> str:
    """ "Abertura de 12 técnicos: Bronze 9 · Prata 2 · Ouro 1 · Diamante 0"."""
    by_tier = Counter(line.tier for line in lines)
    total = len(lines)
    noun = "técnico" if total == 1 else "técnicos"
    parts = " · ".join(
        f"{LEVEL_TIER_LABELS[tier]} {level_rules.fmt(by_tier.get(tier, 0))}"
        for tier in level_rules.TIERS
    )
    return f"Abertura de {level_rules.fmt(total)} {noun}: {parts}"


async def _record(db: AsyncSession, sim: Simulation, actor: User) -> None:
    """O registro da ativação: level_openings (as regras com o texto, os totais, a conciliação, o
    contexto e a lista da impressão) e um level_opening_records por recebido, em blocos."""
    rules = {
        key: {"value": sim.values[key], "text": level_rules.value_text(key, sim.values)}
        for key in OPENING_KEYS
    }
    db.add(
        LevelOpening(
            activated_at=sim.cutoff,
            activated_by_id=actor.id,
            cutoff_at=sim.cutoff,
            fingerprint=sim.fingerprint,
            rules=rules,
            totals={
                "totals": sim.totals,
                "reconciliation": sim.reconciliation,
                "context": sim.context,
            },
            technicians=[line.stored() for line in sim.technicians],
        )
    )
    await db.flush()
    rows = [
        {
            "activity_id": record.activity_id,
            "ticket_id": record.ticket_id,
            "technician_id": record.technician_id,
            "credited_id": record.credited_id,
            "status": record.status,
            "kind": record.kind,
            "finished_at": record.finished_at,
        }
        for record in sim.records
    ]
    table = LevelOpeningRecord.__table__
    chunk = max(INSERT_CHUNK, 1)
    for start in range(0, len(rows), chunk):
        await db.execute(insert(table), rows[start : start + chunk])


async def activate(
    db: AsyncSession, actor: User, fingerprint_seen: str, *, can_edit: bool
) -> LevelOpeningOut:
    """POST /level-opening/activate, numa transação (quem chama faz o commit):
    0. Técnicos (403, antes da trava); 1. a chave LEVEL_ACTIVATION_ENABLED (422
    LEVEL_ACTIVATION_DISABLED); 2. a trava exclusiva das regras (espera os lançamentos em curso) e
    o corte = o relógio do servidor logo depois dela; 3. ativo: 409 LEVEL_ALREADY_ACTIVE; 4. regra
    a definir ou a validar: 422 LEVEL_RULES_PENDING; 5. OS por montar ou com falha: 422
    LEVEL_HISTORY_NOT_READY; 6. livro com qualquer lançamento: 409 LEVEL_LEDGER_NOT_EMPTY; 7. a
    simulação com as regras que valem e o corte; 8. impressão diferente da que a tela mostrou: 409
    LEVEL_OPENING_CHANGED; 9. as aberturas de todos os técnicos em lote; 10. o registro; 11. o
    documento (`activated_at` = o corte, `activated_by`, versão + 1 e a linha "activate" com a
    nota) e o flush. A resposta é o registro, montado depois do flush."""
    permissions.require(actor, TECHNICIANS_ITEM)
    if not settings.LEVEL_ACTIVATION_ENABLED:
        raise CodedError(ACTIVATION_DISABLED, "LEVEL_ACTIVATION_DISABLED", 422)
    row, doc = await level_rules.locked(db)
    cutoff = utcnow()
    if level_rules.is_active(doc):
        raise CodedError(ALREADY_ACTIVE, "LEVEL_ALREADY_ACTIVE", 409)
    await access.ensure_system_profiles(db)
    missing = level_rules.activation_missing(doc, await level_rules.current_confirmers(db))
    if missing or row is None:
        labels = ", ".join(RULE_LABELS[key] for key in missing or RULE_KEYS)
        raise CodedError(
            level_ledger.RULES_PENDING.format(labels=labels), "LEVEL_RULES_PENDING", 422
        )
    pending, failed, _ = await history.counts(db)
    if pending + failed:
        raise _not_ready(pending + failed)
    if await db.scalar(select(TechnicianLevelEntry.id).limit(1)) is not None:
        raise CodedError(LEDGER_NOT_EMPTY, "LEVEL_LEDGER_NOT_EMPTY", 409)
    effective = level_rules.effective(doc)
    values = {key: effective[key] for key in OPENING_KEYS}
    techs = await technicians_now(db)
    sim = await simulate(db, cutoff=cutoff, values=values, technicians=techs)
    if sim.fingerprint != fingerprint_seen:
        raise CodedError(OPENING_CHANGED, "LEVEL_OPENING_CHANGED", 409)

    await level_ledger.open_balances(
        db,
        [(line.id, line.counted) for line in sim.technicians],
        rules=effective,
        actor=actor,
        at=cutoff,
        chunk=INSERT_CHUNK,
    )
    await _record(db, sim, actor)
    doc["activated_at"] = cutoff.isoformat()
    doc["activated_by"] = {"id": str(actor.id), "name": actor.name}
    level_rules.write(
        db, row, doc, actor, utcnow(), "activate", [], note=activation_note(sim.technicians)
    )
    # Logo depois do documento: nenhuma leitura das regras no meio (`load` relê a linha).
    await db.flush()
    return await registered(db, doc, can_edit=can_edit)
