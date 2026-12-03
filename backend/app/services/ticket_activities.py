"""Atividades da OS (a visita): a máquina, a montagem antes de cada escrita e os ganchos.

A OS é a missão; a atividade é a visita ("Atividade 2"). Uma linha por visita em
ticket_activities (models/ticket_activity.py), mantida pelo fluxo de hoje. "Atividades do dia"
(services/activities.py) é outra coisa: derivada na hora, uma linha por OS.

**Invariante I.** OS aberta (O = new, triage, assigned, scheduled, en_route, in_progress,
on_hold_*, reopened) com responsável T tem exatamente uma atividade em aberto, de T; fora disso,
nenhuma.

**A máquina** (pura: recebe valores, muda as linhas `Row` e devolve os efeitos; não lê banco).
Nova atividade de T em t: `seq` = máximo + 1, nativa, os auxiliares de agora sem T, aberta em t; a
agenda da OS só entra se não venceu (início ≥ t), com o carimbo t.
- R1 `assignee_changed` (o responsável muda; trocar só o grupo não conta): OS resolvida ou
  fechada → corrige a última concluída (técnico novo, ou nenhum; fora dos auxiliares;
  `corrected_from` = o técnico dela antes, ou o "era" que ela já tinha quando estava sem técnico,
  e nulo quando volta para quem era; `corrected_at/by`; efeito "corrigida"); cancelada → nada;
  aberta → fecha a aberta como `reassigned` e abre a do novo.
- R2 `status_changed`: → en_route e → in_progress garantem a aberta e marcam a 1ª saída e a 1ª
  chegada (pelo app, pelo app sem internet ou pela central); de em campo (en_route, in_progress,
  on_hold_*) → assigned, scheduled, new ou triage: a aberta iniciada fecha `rescheduled` e abre
  outra ("Nova visita"); → resolved fecha a aberta como `completed` (efeito "concluída"); →
  cancelled fecha `cancelled`; → reopened (de resolved, closed ou cancelled) abre o retorno; →
  closed e on_hold_*: nada; o resto repara a invariante I.
- R3 `schedule_changed`: a agenda da aberta não iniciada acompanha a da OS: no lugar (o carimbo
  muda com o início; só o fim não mexe; sem agenda, nulo), ou, com o início dela vencido e
  mudado, fecha `rescheduled` e abre outra com a agenda nova (mesmo no passado: remarcar é
  explícito).
- R4 `unproductive`: a improdutiva do momento v (a hora do aparelho aceita; sem ela, o início da
  última ida a campo quando a agenda nova ficou; senão agora) vai para a visita anterior do
  técnico se ela terminou remarcada depois de v e a aberta é posterior a v; senão fecha a aberta
  como `unproductive` e abre outra do técnico.
- R5 `helpers_changed`: os auxiliares da aberta.
- R6 `times_corrected`: "Corrigir horários" acha a atividade de cada campo pelo valor antigo
  (senão: na OS do Field Control a concluída de maior `seq`; na nativa a de menor chegada; no fim,
  a concluída de maior `seq`), grava o novo, zera a hora do aparelho do campo e guarda o par
  antigo/novo.
- `fill_declared`: a ação que a central já tinha feito pelo técnico chega pelo sync ("já
  aplicada"): a hora do aparelho anterior à gravada preenche só o campo vazio.

**Montagem e ganchos.** `prepare(db, ticket, now)` é o 1º passo de todo caminho que grava na OS:
trava a linha da OS (só a coluna id, sem reler a OS) e, com a marca do histórico sem falha, monta
pelo histórico (services/ticket_activities_history.py) com a OS de antes da operação. Os ganchos
(`on_*`) rodam nos pontos únicos de escrita da OS (services/tickets.py): OS ainda marcada → não
mexem (vai para o log); senão máquina → grava as linhas por SQL direto (a linha da OS nunca é
gravada: a versão não sobe) → efeitos para services/level_hooks.py, cada um no seu SAVEPOINT (erro
de regra do livro ou do banco desfaz só o efeito e vai para o log; impasse e falha de serialização
sobem). Os ganchos nunca montam histórico e nunca pegam FOR UPDATE nas atividades (o UPDATE delas
pega FOR NO KEY UPDATE: não mudam id, ticket_id nem seq).
"""

import contextlib
import dataclasses
import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import insert, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.base import NO_VALUE

from app.core.enums import ActivityResult, ActivitySource, ArrivalSource, TicketStatus, UserRole
from app.db.base import utcnow
from app.db.errors import constraint_name, db_sqlstate, retryable
from app.models import Ticket, TicketActivity, User
from app.models.ticket import ticket_helpers
from app.models.ticket_activity import REASON_MAX
from app.schemas.common import Ref
from app.schemas.ticket_activities import TicketActivityOut
from app.services.errors import CodedError

if TYPE_CHECKING:
    from app.schemas.ticket import TicketTransition

log = logging.getLogger(__name__)

S = TicketStatus
R = ActivityResult
A = ArrivalSource

# Abertas (O), finais (F) e em campo, como no contrato (§2.2).
OPEN_STATES = frozenset(
    {
        S.NEW,
        S.TRIAGE,
        S.ASSIGNED,
        S.SCHEDULED,
        S.EN_ROUTE,
        S.IN_PROGRESS,
        S.ON_HOLD_CUSTOMER,
        S.ON_HOLD_VENDOR,
        S.REOPENED,
    }
)
FINAL_STATES = frozenset({S.RESOLVED, S.CLOSED, S.CANCELLED})
# Trocar o técnico aqui é corrigir quem atendeu (não entregar a OS).
DONE_STATES = frozenset({S.RESOLVED, S.CLOSED})
IN_FIELD = frozenset({S.EN_ROUTE, S.IN_PROGRESS, S.ON_HOLD_CUSTOMER, S.ON_HOLD_VENDOR})
BACK_TO_QUEUE = frozenset({S.ASSIGNED, S.SCHEDULED, S.NEW, S.TRIAGE})
# Destinos em que a máquina não faz nada: o gancho nem vai ao banco.
QUIET = frozenset({S.CLOSED, S.ON_HOLD_CUSTOMER, S.ON_HOLD_VENDOR})
# A hora do aparelho que o sync "já aplicada" pode completar.
DECLARED_STEPS = frozenset({S.EN_ROUTE, S.IN_PROGRESS, S.RESOLVED})


# --------------------------------------------------------------------------- linhas e efeitos


@dataclass(eq=False)
class Row:
    """Uma atividade na máquina: as colunas de ticket_activities. `saved` é o que está gravado
    (None na que ainda não foi): `save_rows` grava só a diferença."""

    ticket_id: uuid.UUID
    seq: int
    opened_at: datetime
    technician_id: uuid.UUID | None = None
    source: ActivitySource = ActivitySource.NATIVE
    external_ref: str | None = None
    technician_name: str | None = None
    helper_ids: list[uuid.UUID] = field(default_factory=list)
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    scheduled_set_at: datetime | None = None
    en_route_at: datetime | None = None
    en_route_declared_at: datetime | None = None
    arrived_at: datetime | None = None
    arrived_declared_at: datetime | None = None
    arrival_source: ArrivalSource | None = None
    arrival_distance_m: int | None = None
    finished_at: datetime | None = None
    finished_declared_at: datetime | None = None
    result: ActivityResult = ActivityResult.OPEN
    reason_id: uuid.UUID | None = None
    reason: str | None = None
    corrected_from_id: uuid.UUID | None = None
    corrected_at: datetime | None = None
    corrected_by_id: uuid.UUID | None = None
    times_corrected: dict[str, list[str]] | None = None
    times_corrected_at: datetime | None = None
    times_corrected_by_id: uuid.UUID | None = None
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    saved: dict[str, Any] | None = field(default=None, repr=False)

    @property
    def is_open(self) -> bool:
        return self.result == R.OPEN

    @property
    def started(self) -> bool:
        """A visita começou: saiu ou chegou."""
        return self.en_route_at is not None or self.arrived_at is not None

    def values(self) -> dict[str, Any]:
        """As colunas, em cópia (as listas e o JSON não ficam compartilhados)."""
        return {name: _copied(getattr(self, name)) for name in COLUMNS}


# As colunas de ticket_activities que a máquina conhece (todas menos created_at e updated_at).
COLUMNS: tuple[str, ...] = tuple(f.name for f in dataclasses.fields(Row) if f.name != "saved")


def _copied(value: Any) -> Any:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return {k: list(v) if isinstance(v, list) else v for k, v in value.items()}
    return value


@dataclass(frozen=True)
class Facts:
    """O que a máquina lê da OS: valores, na hora do gancho (a situação já mudada no R2; o
    responsável já gravado no R1)."""

    ticket_id: uuid.UUID
    status: TicketStatus
    assignee_id: uuid.UUID | None
    helper_ids: tuple[uuid.UUID, ...] = ()
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None


@dataclass(frozen=True)
class Completed:
    """Efeito "concluída" (R2 → resolved)."""

    row: Row


@dataclass(frozen=True)
class Corrected:
    """Efeito "corrigida" (R1 numa OS resolvida ou fechada): o técnico da atividade passou de
    `old_id` para `new_id`."""

    row: Row
    old_id: uuid.UUID | None
    new_id: uuid.UUID | None


Effect = Completed | Corrected


# --------------------------------------------------------------------------- a máquina (pura)


def find_open(rows: Iterable[Row]) -> Row | None:
    """A atividade em aberto (no máximo uma)."""
    return next((row for row in rows if row.result == R.OPEN), None)


def helpers_without(
    helper_ids: Iterable[uuid.UUID], *excluded: uuid.UUID | None
) -> list[uuid.UUID]:
    """Os auxiliares sem o responsável, sem repetição e numa ordem fixa."""
    out = {h for h in helper_ids if h is not None and h not in excluded}
    return sorted(out, key=str)


def new_row(
    rows: list[Row],
    facts: Facts,
    technician_id: uuid.UUID | None,
    at: datetime,
    *,
    schedule: tuple[datetime | None, datetime | None] | None = None,
) -> Row:
    """Nova atividade de T em t (entra em `rows`): `seq` = máximo + 1, nativa, os auxiliares de
    agora sem T, em aberto. A agenda da OS só entra se não venceu (início ≥ t), com o carimbo t;
    `schedule` (início, fim) põe outra, mesmo no passado (a remarcação explícita do R3)."""
    if schedule is None:
        start = facts.scheduled_start
        schedule = (start, facts.scheduled_end) if start is not None and start >= at else None
    start, end = schedule if schedule is not None else (None, None)
    row = Row(
        ticket_id=facts.ticket_id,
        seq=max((r.seq for r in rows), default=0) + 1,
        opened_at=at,
        technician_id=technician_id,
        helper_ids=helpers_without(facts.helper_ids, technician_id),
        scheduled_start=start,
        scheduled_end=end,
        scheduled_set_at=at if start is not None else None,
    )
    rows.append(row)
    return row


def close(
    row: Row, result: ActivityResult, at: datetime, *, declared_at: datetime | None = None
) -> None:
    """Fecha a atividade com o resultado, o fim do servidor e a hora do aparelho (se houver)."""
    row.result = result
    row.finished_at = at
    row.finished_declared_at = declared_at


def ensure_open(rows: list[Row], facts: Facts, at: datetime) -> Row | None:
    """ "Garante a aberta": a aberta, ou uma nova do responsável agora (repara dado antigo)."""
    row = find_open(rows)
    if row is None and facts.assignee_id is not None:
        row = new_row(rows, facts, facts.assignee_id, at)
    return row


def repair(rows: list[Row], facts: Facts, at: datetime) -> None:
    """Repara a invariante I: OS aberta com responsável e sem atividade em aberto ganha uma."""
    if facts.status in OPEN_STATES and facts.assignee_id is not None and find_open(rows) is None:
        new_row(rows, facts, facts.assignee_id, at)


def last_completed(rows: Iterable[Row]) -> Row | None:
    """A concluída de maior `seq`."""
    done = [row for row in rows if row.result == R.COMPLETED]
    return max(done, key=lambda row: row.seq, default=None)


def set_schedule(row: Row, start: datetime | None, end: datetime | None, at: datetime) -> None:
    """A agenda no lugar: o carimbo vira `at` quando o início muda (nulo sem agenda); mudar só o
    fim não mexe nele."""
    if start != row.scheduled_start:
        row.scheduled_set_at = at if start is not None else None
    row.scheduled_start = start
    row.scheduled_end = end


def assignee_changed(
    rows: list[Row],
    facts: Facts,
    new_id: uuid.UUID | None,
    at: datetime,
    *,
    actor_id: uuid.UUID | None = None,
) -> list[Effect]:
    """R1: o responsável da OS passou a `new_id` (`facts.status` = a situação antes de qualquer
    mudança de status da mesma atribuição).

    Na OS resolvida ou fechada, a última concluída passa a `new_id` (nulo: fica sem técnico, como
    quando a central limpa o responsável porque ninguém atendeu). O "era" (`corrected_from_id`) é o
    técnico dela antes; se ela estava sem técnico (passou por "sem técnico"), fica o "era" que ela
    já tinha, e some quando ela volta para quem era. O efeito "corrigida" leva o técnico dela antes
    e o novo."""
    if facts.status in DONE_STATES:
        done = last_completed(rows)
        if done is None:
            return []
        done.helper_ids = helpers_without(done.helper_ids, new_id)
        before = done.technician_id
        if before == new_id:
            return []
        was = before if before is not None else done.corrected_from_id
        done.technician_id = new_id
        done.corrected_from_id = was if was != new_id else None
        done.corrected_at = at
        done.corrected_by_id = actor_id
        return [Corrected(done, before, new_id)]
    if facts.status == S.CANCELLED:
        return []
    row = find_open(rows)
    if row is not None:
        close(row, R.REASSIGNED, at)
    if new_id is not None:
        new_row(rows, facts, new_id, at)
    return []


def status_changed(
    rows: list[Row],
    facts: Facts,
    from_status: TicketStatus,
    to: TicketStatus,
    at: datetime,
    *,
    by_technician: bool,
    declared_at: datetime | None = None,
    distance_m: int | None = None,
) -> list[Effect]:
    """R2: a OS passou de `from_status` para `to` (`facts.status` = `to`). `by_technician`: o autor
    é técnico (a chegada é do app; com `declared_at`, sem internet); senão, da central."""
    if to == S.EN_ROUTE:
        row = ensure_open(rows, facts, at)
        if row is not None and row.en_route_at is None:
            row.en_route_at = at
            row.en_route_declared_at = declared_at
        return []
    if to == S.IN_PROGRESS:
        row = ensure_open(rows, facts, at)
        if row is not None and row.arrived_at is None:  # a retomada (já chegou) não muda nada
            row.arrived_at = at
            row.arrived_declared_at = declared_at
            if not by_technician:
                row.arrival_source = A.CENTRAL
            else:
                row.arrival_source = A.APP_OFFLINE if declared_at is not None else A.APP
            row.arrival_distance_m = distance_m
        return []
    if to == S.RESOLVED:
        row = ensure_open(rows, facts, at)
        if row is None:
            return []
        close(row, R.COMPLETED, at, declared_at=declared_at)
        return [Completed(row)]
    if to == S.CANCELLED:
        row = find_open(rows)
        if row is not None:
            close(row, R.CANCELLED, at)
        return []
    if to in QUIET:
        return []
    if to == S.REOPENED and from_status in FINAL_STATES:
        # O retorno: uma visita nova (a agenda vencida fica de fora).
        if facts.assignee_id is not None and find_open(rows) is None:
            new_row(rows, facts, facts.assignee_id, at)
        return []
    if from_status in IN_FIELD and to in BACK_TO_QUEUE:
        row = find_open(rows)
        if row is not None and row.started:
            close(row, R.RESCHEDULED, at)
            if facts.assignee_id is not None:
                new_row(rows, facts, facts.assignee_id, at)
    repair(rows, facts, at)
    return []


def schedule_changed(rows: list[Row], facts: Facts, at: datetime) -> None:
    """R3: a agenda da OS mudou para (início, fim) de `facts`. Aberta iniciada ou nenhuma: nada (a
    agenda da OS concluída não mexe na atividade)."""
    row = find_open(rows)
    if row is None or row.started:
        return
    start, end = facts.scheduled_start, facts.scheduled_end
    start_changed = start != row.scheduled_start
    if not start_changed and end == row.scheduled_end:
        return
    overdue = row.scheduled_start is not None and row.scheduled_start < at
    if start_changed and overdue and facts.assignee_id is not None:
        close(row, R.RESCHEDULED, at)
        new_row(rows, facts, facts.assignee_id, at, schedule=(start, end))
        return
    set_schedule(row, start, end, at)


def _previous_of(rows: Iterable[Row], row: Row) -> Row | None:
    """A atividade anterior do mesmo técnico (a de maior `seq` antes dela)."""
    before = [
        other
        for other in rows
        if other is not row and other.seq < row.seq and other.technician_id == row.technician_id
    ]
    return max(before, key=lambda other: other.seq, default=None)


def unproductive(
    rows: list[Row],
    facts: Facts,
    at: datetime,
    *,
    visit_at: datetime,
    reason_id: uuid.UUID | None,
    reason: str | None,
    declared_at: datetime | None = None,
) -> None:
    """R4: improdutiva no momento `visit_at` (v), com a agenda da OS já decidida em `facts`."""
    reason = reason[:REASON_MAX] if reason else None
    row = find_open(rows)
    if row is not None and row.technician_id is not None and row.opened_at > visit_at:
        previous = _previous_of(rows, row)
        if (
            previous is not None
            and previous.result == R.RESCHEDULED
            and previous.finished_at is not None
            and previous.finished_at > visit_at
        ):
            # A visita que deu errado é a anterior (a central já tinha remarcado): ela vira a
            # improdutiva, e a aberta continua com a agenda que a OS ficou.
            previous.result = R.UNPRODUCTIVE
            previous.reason_id = reason_id
            previous.reason = reason
            previous.finished_declared_at = declared_at
            set_schedule(row, facts.scheduled_start, facts.scheduled_end, at)
            return
    row = ensure_open(rows, facts, at)
    if row is None:
        return
    close(row, R.UNPRODUCTIVE, at, declared_at=declared_at)
    row.reason_id = reason_id
    row.reason = reason
    technician = facts.assignee_id or row.technician_id
    if technician is not None:
        new_row(rows, facts, technician, at)


def helpers_changed(rows: list[Row], facts: Facts) -> None:
    """R5: os auxiliares da aberta = os de agora sem o responsável."""
    row = find_open(rows)
    if row is not None:
        row.helper_ids = helpers_without(facts.helper_ids, row.technician_id, facts.assignee_id)


# (chave em `changes` do times_corrected, chave em `times_corrected` da atividade, coluna, coluna da
# hora do aparelho)
TIME_FIELDS: tuple[tuple[str, str, str, str], ...] = (
    ("en_route_at", "en_route", "en_route_at", "en_route_declared_at"),
    ("arrived_at", "arrival", "arrived_at", "arrived_declared_at"),
    ("resolved_at", "finished", "finished_at", "finished_declared_at"),
)


def _corrected_row(
    rows: Sequence[Row], column: str, old: datetime | None, *, legacy: bool
) -> Row | None:
    """A atividade do campo corrigido: a do valor antigo; sem ela, na conclusão a concluída de
    maior `seq`; na saída e na chegada, na OS do Field Control a concluída de maior `seq` e na
    nativa a de menor chegada."""
    if column == "finished_at":
        done = [row for row in rows if row.result == R.COMPLETED]
        exact = next((row for row in done if old is not None and row.finished_at == old), None)
        return exact or last_completed(done)
    exact = next((row for row in rows if old is not None and getattr(row, column) == old), None)
    if exact is not None:
        return exact
    if legacy:
        return last_completed(rows)
    arrived = [row for row in rows if row.arrived_at is not None]
    return min(arrived, key=lambda row: (row.arrived_at, row.seq), default=None)


def times_corrected(
    rows: list[Row],
    changes: Mapping[str, Any],
    at: datetime,
    *,
    legacy: bool,
    actor_id: uuid.UUID | None = None,
) -> None:
    """R6: "Corrigir horários" (`changes` do evento times_corrected: {campo: [antigo, novo]}, ISO).
    Só corrige valor que existe; a fonte da chegada não muda."""
    for key, label, column, device_column in TIME_FIELDS:
        pair = changes.get(key)
        if not isinstance(pair, list | tuple) or len(pair) != 2:
            continue
        old, new = parse_moment(pair[0]), parse_moment(pair[1])
        if new is None:
            continue
        row = _corrected_row(rows, column, old, legacy=legacy)
        if row is None:
            continue
        before = getattr(row, column)
        if before is None or before == new:
            continue
        setattr(row, column, new)
        setattr(row, device_column, None)
        corrected = _copied(row.times_corrected or {})
        kept = corrected.get(label)
        original = kept[0] if isinstance(kept, list) and kept else before.isoformat()
        corrected[label] = [original, new.isoformat()]
        row.times_corrected = corrected
        row.times_corrected_at = at
        row.times_corrected_by_id = actor_id


def _last(rows: Iterable[Row]) -> Row | None:
    return max(rows, key=lambda row: row.seq, default=None)


def fill_declared(
    rows: list[Row],
    to: TicketStatus,
    technician_id: uuid.UUID,
    declared_at: datetime,
    *,
    distance_m: int | None = None,
) -> None:
    """A ação que a central já tinha feito pelo técnico chegou pelo sync: a hora do aparelho
    (aceita, anterior à gravada) preenche só o campo vazio da última atividade dele com aquele
    passo. O horário do servidor não muda."""
    mine = [row for row in rows if row.technician_id == technician_id]
    if to == S.EN_ROUTE:
        row = _last(r for r in mine if r.en_route_at is not None)
        if (
            row is not None
            and row.en_route_at is not None
            and row.en_route_declared_at is None
            and declared_at < row.en_route_at
        ):
            row.en_route_declared_at = declared_at
    elif to == S.IN_PROGRESS:
        row = _last(r for r in mine if r.arrived_at is not None)
        if (
            row is not None
            and row.arrived_at is not None
            and row.arrived_declared_at is None
            and declared_at < row.arrived_at
        ):
            row.arrived_declared_at = declared_at
            row.arrival_source = A.APP_OFFLINE
            if row.arrival_distance_m is None:
                row.arrival_distance_m = distance_m
    elif to == S.RESOLVED:
        row = _last(r for r in mine if r.result == R.COMPLETED)
        if (
            row is not None
            and row.finished_at is not None
            and row.finished_declared_at is None
            and declared_at < row.finished_at
        ):
            row.finished_declared_at = declared_at


# --------------------------------------------------------------------------- valores lidos


def parse_moment(value: Any) -> datetime | None:
    """Data ISO (como os eventos guardam) ou datetime; o resto vira None."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            return datetime.fromisoformat(value)
    return None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    with contextlib.suppress(TypeError, ValueError, AttributeError):
        return uuid.UUID(str(value)) if value is not None else None
    return None


# --------------------------------------------------------------------------- banco

TABLE = TicketActivity.__table__


async def load_rows(db: AsyncSession, ticket_id: uuid.UUID) -> list[Row]:
    """As atividades da OS em ordem de `seq` (por SQL direto: nada entra na sessão do ORM)."""
    result = await db.execute(
        select(*(TABLE.c[name] for name in COLUMNS))
        .where(TABLE.c.ticket_id == ticket_id)
        .order_by(TABLE.c.seq)
    )
    rows: list[Row] = []
    for mapping in result.mappings():
        row = Row(**dict(mapping))
        row.helper_ids = list(row.helper_ids or [])
        row.saved = row.values()
        rows.append(row)
    return rows


async def save_rows(db: AsyncSession, rows: Sequence[Row], now: datetime) -> None:
    """Grava o que a máquina mudou: primeiro o UPDATE só das colunas que mudaram (a aberta que
    fecha), depois o INSERT das novas em ordem de `seq` (nunca duas em aberto). `ticket_id` e
    `seq` nunca mudam."""
    for row in rows:
        if row.saved is None:
            continue
        values = row.values()
        changed = {key: value for key, value in values.items() if value != row.saved.get(key)}
        if changed:
            await db.execute(
                update(TABLE).where(TABLE.c.id == row.id).values(**changed, updated_at=now)
            )
            row.saved = values
    new = sorted((row for row in rows if row.saved is None), key=lambda row: row.seq)
    if new:
        await db.execute(
            insert(TABLE),
            [{**row.values(), "created_at": now, "updated_at": now} for row in new],
        )
        for row in new:
            row.saved = row.values()


async def _helper_ids(db: AsyncSession, ticket: Ticket) -> tuple[uuid.UUID, ...]:
    """Os auxiliares de agora: os carregados na OS (com a mudança da operação) ou, sem eles, os
    gravados."""
    loaded = sa_inspect(ticket).attrs.helpers.loaded_value
    if loaded is not NO_VALUE and loaded is not None:
        return tuple(user.id for user in loaded)
    found = await db.scalars(
        select(ticket_helpers.c.user_id).where(ticket_helpers.c.ticket_id == ticket.id)
    )
    return tuple(found)


async def facts_of(db: AsyncSession, ticket: Ticket) -> Facts:
    return Facts(
        ticket_id=ticket.id,
        status=ticket.status,
        assignee_id=ticket.assignee_id,
        helper_ids=await _helper_ids(db, ticket),
        scheduled_start=ticket.scheduled_start,
        scheduled_end=ticket.scheduled_end,
    )


async def _context(db: AsyncSession, ticket: Ticket, hook: str) -> tuple[list[Row], Facts] | None:
    """As linhas e os fatos para um gancho; None com a OS ainda marcada para montar pelo histórico
    (falha registrada ou caminho sem `prepare`): o gancho não mexe, e a montagem seguinte inclui os
    eventos da operação."""
    from app.services import ticket_activities_history as history

    if await history.mark_state(db, ticket.id) != "none":
        log.info(
            "Atividades da OS %s: ainda marcada para o histórico, %s não mexeu", ticket.id, hook
        )
        return None
    return await load_rows(db, ticket.id), await facts_of(db, ticket)


async def _dispatch(
    db: AsyncSession,
    ticket: Ticket,
    effects: Sequence[Effect],
    actor: User | None,
    now: datetime,
) -> None:
    """Os efeitos para o livro de pontos (services/level_hooks.py), cada um no seu SAVEPOINT, com
    as linhas já gravadas. Erro de regra do livro ou do banco desfaz só o efeito e vai para o log
    (o código, sem dado), e a operação da OS segue; impasse e falha de serialização sobem."""
    if not effects:
        return
    from app.services import level_hooks  # o livro importa as regras: só na hora do efeito

    # O que a operação deixou pendente vai ao banco antes do SAVEPOINT (o begin_nested faria o
    # mesmo flush, mas um erro aqui é da operação, não do efeito).
    await db.flush()
    for effect in effects:
        activity = await db.get(TicketActivity, effect.row.id, populate_existing=True)
        if activity is None:
            continue
        try:
            async with db.begin_nested():
                if isinstance(effect, Completed):
                    await level_hooks.on_completed(db, ticket, activity, now)
                else:
                    await level_hooks.on_corrected(
                        db, ticket, activity, effect.old_id, effect.new_id, actor, now
                    )
        except CodedError as exc:
            log.warning(
                "Elo: o efeito da atividade %s não entrou no livro (%s)", activity.id, exc.code
            )
        except DBAPIError as exc:
            if retryable(exc):
                raise
            log.warning(
                "Elo: o efeito da atividade %s não entrou no livro (%s %s)",
                activity.id,
                db_sqlstate(exc) or "?",
                constraint_name(exc) or "?",
            )


# --------------------------------------------------------------------------- montagem


async def prepare(db: AsyncSession, ticket: Ticket, now: datetime) -> None:
    """O 1º passo de todo caminho que grava na OS, com o `now` da operação: trava a linha da OS
    (só a coluna id: nunca relê a OS, que apagaria o que a operação já mudou; a versão segue
    conferida no flush) e, com a marca do histórico sem falha, monta as atividades pelo histórico
    (os eventos nativos de `created_at < now` e todos os do Field Control, a OS de antes da
    operação) num SAVEPOINT. Marca com falha: não
    tenta de novo. Sem marca: só a trava."""
    from app.services import ticket_activities_history as history

    await db.execute(select(Ticket.id).where(Ticket.id == ticket.id).with_for_update())
    if await history.mark_state(db, ticket.id) == "pending":
        await history.build_marked(db, ticket, now)


async def build_pending(db: AsyncSession, ticket: Ticket) -> bool:
    """O GET das atividades: OS com marca sem falha monta agora (`prepare`), e quem chamou grava
    (True). Sem marca ou com falha, só lê (False)."""
    from app.services import ticket_activities_history as history

    if await history.mark_state(db, ticket.id) != "pending":
        return False
    await prepare(db, ticket, utcnow())
    return True


async def listing(db: AsyncSession, ticket_id: uuid.UUID) -> list[TicketActivityOut]:
    """As atividades da OS em ordem de `seq`, com os nomes e o papel de agora do responsável de
    cada uma (uma consulta de usuários): a aba só leva à ficha de técnico com "technician"."""
    rows = await load_rows(db, ticket_id)
    wanted: set[uuid.UUID] = set()
    for row in rows:
        wanted.update(
            i
            for i in (
                row.technician_id,
                row.corrected_from_id,
                row.corrected_by_id,
                *row.helper_ids,
            )
            if i is not None
        )
    names: dict[uuid.UUID, str] = {}
    roles: dict[uuid.UUID, UserRole] = {}
    if wanted:
        found = await db.execute(select(User.id, User.name, User.role).where(User.id.in_(wanted)))
        for user_id, name, role in found.all():
            names[user_id] = name
            roles[user_id] = role

    def ref(user_id: uuid.UUID | None) -> Ref | None:
        if user_id is None or user_id not in names:
            return None
        return Ref(id=user_id, name=names[user_id])

    def role_of(user_id: uuid.UUID | None) -> UserRole | None:
        return roles.get(user_id) if user_id is not None else None

    out: list[TicketActivityOut] = []
    for row in rows:
        helpers = [r for r in (ref(h) for h in row.helper_ids) if r is not None]
        out.append(
            TicketActivityOut(
                id=row.id,
                seq=row.seq,
                source=row.source,
                external_ref=row.external_ref,
                technician=ref(row.technician_id),
                technician_name=row.technician_name,
                helpers=sorted(helpers, key=lambda r: (r.name.casefold(), str(r.id))),
                scheduled_start=row.scheduled_start,
                scheduled_end=row.scheduled_end,
                en_route_at=row.en_route_at,
                en_route_declared_at=row.en_route_declared_at,
                arrived_at=row.arrived_at,
                arrived_declared_at=row.arrived_declared_at,
                arrival_source=row.arrival_source,
                arrival_distance_m=row.arrival_distance_m,
                finished_at=row.finished_at,
                finished_declared_at=row.finished_declared_at,
                result=row.result,
                reason=row.reason,
                opened_at=row.opened_at,
                corrected_from=ref(row.corrected_from_id),
                corrected_at=row.corrected_at,
                corrected_by=ref(row.corrected_by_id),
                times_corrected=row.times_corrected,
                times_corrected_at=row.times_corrected_at,
                technician_role=role_of(row.technician_id),
            )
        )
    return out


# --------------------------------------------------------------------------- ganchos


def _by_technician(actor: User | None) -> bool:
    return actor is not None and actor.role == UserRole.TECHNICIAN


async def on_status(
    db: AsyncSession,
    ticket: Ticket,
    from_status: TicketStatus,
    to: TicketStatus,
    actor: User | None,
    *,
    now: datetime,
    data: Mapping[str, Any] | None = None,
) -> None:
    """R2, depois da mudança de status (`tickets._change_status`). `data`: o do evento
    (`declared_at` aceito e `distance_m`)."""
    if to in QUIET:
        return
    context = await _context(db, ticket, "on_status")
    if context is None:
        return
    rows, facts = context
    data = data or {}
    effects = status_changed(
        rows,
        facts,
        from_status,
        to,
        now,
        by_technician=_by_technician(actor),
        declared_at=parse_moment(data.get("declared_at")),
        distance_m=_int(data.get("distance_m")),
    )
    await save_rows(db, rows, now)
    await _dispatch(db, ticket, effects, actor, now)


async def on_assignee(
    db: AsyncSession,
    ticket: Ticket,
    old_id: uuid.UUID | None,
    new_id: uuid.UUID | None,
    actor: User | None,
    *,
    now: datetime,
) -> None:
    """R1, logo depois de gravar o responsável novo (`old_id` → `new_id`, a pessoa mudou) e de
    tirá-lo dos auxiliares, antes das mudanças de status da mesma atribuição."""
    context = await _context(db, ticket, "on_assignee")
    if context is None:
        return
    rows, facts = context
    effects = assignee_changed(rows, facts, new_id, now, actor_id=actor.id if actor else None)
    await save_rows(db, rows, now)
    await _dispatch(db, ticket, effects, actor, now)


async def on_helpers(db: AsyncSession, ticket: Ticket, *, now: datetime) -> None:
    """R5, depois de gravar os auxiliares (`tickets._set_helpers`)."""
    context = await _context(db, ticket, "on_helpers")
    if context is None:
        return
    rows, facts = context
    helpers_changed(rows, facts)
    await save_rows(db, rows, now)


async def on_schedule(
    db: AsyncSession, ticket: Ticket, actor: User | None, *, now: datetime
) -> None:
    """R3, com a agenda nova já gravada na OS."""
    context = await _context(db, ticket, "on_schedule")
    if context is None:
        return
    rows, facts = context
    schedule_changed(rows, facts, now)
    await save_rows(db, rows, now)


async def on_unproductive(
    db: AsyncSession,
    ticket: Ticket,
    actor: User | None,
    *,
    now: datetime,
    data: Mapping[str, Any],
    visit_at: datetime,
) -> None:
    """R4, depois de decidir a agenda e antes da mudança de status. `data`: o do evento
    unproductive_visit (`reason_id`, `reason`, `declared_at` aceito); `visit_at`: o momento v."""
    context = await _context(db, ticket, "on_unproductive")
    if context is None:
        return
    rows, facts = context
    reason = data.get("reason")
    unproductive(
        rows,
        facts,
        now,
        visit_at=visit_at,
        reason_id=_uuid(data.get("reason_id")),
        reason=reason if isinstance(reason, str) else None,
        declared_at=parse_moment(data.get("declared_at")),
    )
    await save_rows(db, rows, now)


async def on_times_corrected(
    db: AsyncSession,
    ticket: Ticket,
    changes: Mapping[str, Any],
    actor: User | None,
    *,
    now: datetime,
) -> None:
    """R6, com o `changes` do evento times_corrected."""
    context = await _context(db, ticket, "on_times_corrected")
    if context is None:
        return
    rows, _ = context
    times_corrected(
        rows,
        changes,
        now,
        legacy=ticket.legacy is not None,
        actor_id=actor.id if actor else None,
    )
    await save_rows(db, rows, now)


async def on_declared(
    db: AsyncSession,
    ticket: Ticket,
    to: TicketStatus,
    user: User,
    client_timestamp: datetime | None,
    payload: "TicketTransition",
    *,
    now: datetime,
) -> None:
    """O sync "já aplicada" (a central já fez a mudança pelo técnico): com a hora do aparelho que
    `tickets._declared` aceita, anterior à gravada, preenche só o campo vazio da última atividade do
    técnico com aquele passo (na chegada, a fonte vira "Pelo app sem internet" e a distância do
    payload entra se faltava). O horário do servidor, a OS e o histórico não mudam."""
    if to not in DECLARED_STEPS:
        return
    from app.services import tickets as tickets_svc  # tickets usa este módulo: import tardio

    accepted = tickets_svc._declared(client_timestamp, ticket, now)
    moment = parse_moment(accepted.get("declared_at"))
    if moment is None:
        return
    context = await _context(db, ticket, "on_declared")
    if context is None:
        return
    rows, _ = context
    distance = None
    if payload.latitude is not None and payload.longitude is not None:
        distance = _int(
            tickets_svc._distance_to_store(ticket, payload.latitude, payload.longitude).get(
                "distance_m"
            )
        )
    fill_declared(rows, to, user.id, moment, distance_m=distance)
    await save_rows(db, rows, now)
