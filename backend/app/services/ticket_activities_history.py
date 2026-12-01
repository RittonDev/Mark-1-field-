"""Elo por pontos (Etapa 2): as atividades montadas pelo histórico da OS (as marcas e os lotes).

Toda OS que existia na migração e2a4c6e8f0b1 (e toda que o importador do Field Control cria)
ganha a marca em ticket_activity_backfill; a OS criada pela API nasce com atividades e nunca é
marcada. A montagem de uma OS (`build_marked`) reivindica a marca num SAVEPOINT (DELETE ...
RETURNING: duas montagens da mesma OS nunca rodam juntas), monta e grava; a que falha volta ao
SAVEPOINT (a marca volta), ganha `failed_at` e `error` (só o tipo do erro e o nome da restrição,
sem dado), vai para o log e não segura nada: o `prepare` da operação não tenta de novo, o lote
pula e os ganchos não mexem nas atividades dela até `retry_failed`. A montagem nunca lança
pontos.

Quem monta: o `prepare` de cada escrita na OS e o GET das atividades
(services/ticket_activities.py, com a linha da OS travada), os blocos de `prepare_block` e
`prepare_batch` e o job "Atividades do histórico" (por último em app.main._JOBS). O bloco carrega
os eventos, os apontamentos, os auxiliares e os nomes de todas as OS dele de uma vez (nenhuma
consulta por evento).

**A montagem** (`assemble`, pura: a OS de antes da operação, os eventos nativos de `created_at <
now` e todos os do Field Control, que guardam a hora do Field Control: um deles com hora no futuro
não pode sumir da montagem; o mesmo com os apontamentos do Field Control).
- Field Control (os eventos com `data.source = "fieldcontrol"`, um conjunto fechado, com as
  correções de horário desfeitas, como nas nativas abaixo):
  1. âncoras = os `assigned` (a task em `data.task`; o técnico em `data.technician_id`, ou só o
     nome em `to_value`), em ordem de hora e de task; desfechos: a concluída (para resolved, o
     autor é o técnico), a improdutiva (`unproductive_visit`) e a cancelada (para cancelled, com
     a nota "Atividade cancelada no Field Control", sem autor); chegadas = os para in_progress;
  2. a chegada da concluída vem do apontamento do Field Control dela (o mesmo técnico e o mesmo
     fim; o do Field Control não tem `worklog_added` e foi criado no fim): o `in_progress` do
     técnico na hora do início, que fica reservado (sem ele, sem chegada); sem apontamento, o
     livre mais recente até o fim;
  3. a da improdutiva: o `in_progress` livre mais recente do autor até o fim, fora os reservados;
  4. as separadas: a âncora que é a única com a hora de uma cancelada fica separada (sem
     completedAt, a cancelada fica na hora da criação da task, que é a da âncora dela), sem ser
     reservada. Concluídas e improdutivas, em ordem de hora, sem as separadas: a âncora livre
     mais antiga até a hora delas do mesmo técnico; depois, as que sobraram, a só com nome igual
     ao do autor (a normalização da migração e4b6d8f0a2c3) ou, sem autor, a só com nome (a
     atividade guarda o nome); uma 3ª passada, com as mesmas regras e só sobre as separadas, para
     as que ainda ficaram sem âncora (a da outra task criada no instante da cancelada). Por último
     as canceladas: a âncora livre de hora igual (a separada que sobrou), senão a mais antiga até
     a hora delas (na OS aberta, fora a mais recente do responsável: é a da task efetiva);
  5. âncoras sem desfecho, pelo estado do Field Control (a situação e o responsável de antes do
     1º evento nativo): `unfinished` (o fim é o 1º desfecho ou âncora seguinte, senão o último
     evento do Field Control) ou, na OS aberta com responsável T, a aberta (a âncora sem desfecho
     mais recente, se for de T e nenhuma âncora seguinte teve concluída nem improdutiva; senão
     uma nova de T, na hora do último evento do Field Control);
  6. a chegada da aberta e de cada `unfinished` (o `in_progress` livre mais antigo do técnico
     dela na janela); fonte "Field Control" só com chegada, sem agenda nem auxiliares; `seq` por
     (abertura, fim, task, técnico).
- Nativas (e os eventos nativos de uma OS do Field Control, partindo do que ele montou): a mesma
  máquina dos ganchos (services/ticket_activities.py), evento a evento, sem despachar os efeitos.
  As correções de horário são desfeitas antes de tudo, em todos os eventos da OS (também nos do
  Field Control: o "Corrigir horários" move a saída, o 1º para in_progress e o último para
  resolved de qualquer origem): do `times_corrected` mais novo ao mais antigo, o evento movido
  volta ao valor antigo, menos quando outro do mesmo destino já está na hora antiga (OS do Field
  Control com várias visitas: o antigo gravado é o início de outra task; a 1ª visita fica sem a
  chegada); o próprio `times_corrected` aplica a R6 na hora dele. No mesmo instante, created <
  assigned < helpers_changed < updated < unproductive_visit < status_changed < times_corrected
  (dois `status_changed`: primeiro o que sai da situação corrente). Estado inicial: a situação
  do `created`, sem responsável; a agenda
  inicial é o valor antigo do 1º evento que o guarda (o `updated`, ou o `previous_schedule` da
  improdutiva, que só tem o início), nula se antes houve mudança sem o antigo (para scheduled,
  "Desmarcar") e a de agora sem evento de agenda; os auxiliares iniciais são os de agora com os
  `helpers_changed` desfeitos. A criação com técnico passa a agenda dela para a atividade, como
  o gancho. No fim, a aberta não iniciada fica com a agenda de agora da OS (quando ela não é
  anterior à abertura) e a invariante é reparada com a OS.
"""

import dataclasses
import logging
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import String, cast, exists, func, or_, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import noload

from app.core.enums import (
    ActivityResult,
    ActivitySource,
    ArrivalSource,
    TicketEventType,
    TicketStatus,
    UserRole,
)
from app.db.base import utcnow
from app.db.errors import constraint_name, retryable
from app.db.session import SessionLocal
from app.models import (
    Ticket,
    TicketActivityBackfill,
    TicketEvent,
    TicketWorklog,
    UnproductiveReason,
    User,
)
from app.models.ticket import ticket_helpers
from app.models.ticket_activity import ERROR_MAX, EXTERNAL_REF_MAX, TECHNICIAN_NAME_MAX
from app.services import ticket_activities
from app.services.ticket_activities import Facts, Row

log = logging.getLogger(__name__)

MarkState = Literal["none", "pending", "failed"]

S = TicketStatus
R = ActivityResult
K = TicketEventType

# A marca sem falha, reivindicada por quem vai montar (some de quem chegar depois).
CLAIM = text(
    "DELETE FROM ticket_activity_backfill WHERE ticket_id = :id AND failed_at IS NULL"
    " RETURNING ticket_id"
)
# O bloco: as OS marcadas (sem falha) em ordem de id, travadas; a OS em edição fica para o
# `prepare` dela.
PICK = text(
    "SELECT b.ticket_id FROM ticket_activity_backfill b JOIN tickets t ON t.id = b.ticket_id"
    " WHERE b.failed_at IS NULL ORDER BY b.ticket_id LIMIT :n FOR UPDATE OF t SKIP LOCKED"
)
BLOCK_SIZE = 100
BATCH_LIMIT = 2000
BATCH_BUDGET_S = 15.0

FIELDCONTROL = "fieldcontrol"
# A nota da task cancelada no Field Control (importers/fieldcontrol.py, a cancelada da task).
FC_CANCELLED_NOTE = "Atividade cancelada no Field Control"
# Os eventos que a montagem lê (o `updated`, só com a agenda).
MACHINE_KINDS = frozenset(
    {
        K.CREATED,
        K.ASSIGNED,
        K.HELPERS_CHANGED,
        K.UPDATED,
        K.UNPRODUCTIVE_VISIT,
        K.STATUS_CHANGED,
        K.TIMES_CORRECTED,
    }
)
SCHEDULE_KEYS = ("scheduled_start", "scheduled_end")
# O desempate no mesmo instante: a ordem dos ganchos numa mesma operação.
RANK: dict[TicketEventType, int] = {
    K.CREATED: 0,
    K.ASSIGNED: 1,
    K.HELPERS_CHANGED: 2,
    K.UPDATED: 3,
    K.UNPRODUCTIVE_VISIT: 4,
    K.STATUS_CHANGED: 5,
    K.TIMES_CORRECTED: 6,
}
# O que "Corrigir horários" move: (chave em changes, o status do evento movido, o último deles).
MOVED: tuple[tuple[str, TicketStatus, bool], ...] = (
    ("en_route_at", S.EN_ROUTE, False),
    ("arrived_at", S.IN_PROGRESS, False),
    ("resolved_at", S.RESOLVED, True),
)
# A ida a campo que a improdutiva olha (tickets._visit_began).
FIELD_RUN = frozenset({S.EN_ROUTE.value, S.IN_PROGRESS.value})


# --------------------------------------------------------------------------- marcas


async def mark_state(db: AsyncSession, ticket_id: uuid.UUID) -> MarkState:
    """A marca da OS: "none" (sem marca: as atividades valem), "pending" (falta montar) ou
    "failed" (a montagem falhou)."""
    row = (
        await db.execute(
            select(TicketActivityBackfill.failed_at).where(
                TicketActivityBackfill.ticket_id == ticket_id
            )
        )
    ).first()
    if row is None:
        return "none"
    return "pending" if row[0] is None else "failed"


def error_text(exc: BaseException) -> str:
    """O que a marca guarda da falha: o tipo do erro e o nome da restrição (sem dado: o texto do
    erro do banco leva valores)."""
    name = type(exc).__name__
    constraint = constraint_name(exc) if isinstance(exc, DBAPIError) else None
    return (f"{name}: {constraint}" if constraint else name)[:ERROR_MAX]


async def build_marked(db: AsyncSession, ticket: Ticket, now: datetime) -> bool:
    """Monta as atividades da OS marcada, num SAVEPOINT: reivindica a marca sem falha, chama
    `build_activities` e dá flush. True quando montou agora; False sem marca a reivindicar (outra
    sessão montou, ou a marca tem falha) ou com falha. Na falha o SAVEPOINT volta (a marca também),
    a marca ganha `failed_at` e `error`, e o id vai para o log. Conflito com outra gravação
    (40P01, 40001) sobe: a operação inteira é repetida, e a marca fica como estava. No bloco, os
    dados da OS já vêm carregados com os das outras (`_block`)."""
    # O pendente da sessão vai antes do SAVEPOINT (um erro dele não é da montagem).
    await db.flush()
    try:
        async with db.begin_nested():
            claimed = (await db.execute(CLAIM, {"id": ticket.id})).first()
            if claimed is None:
                return False
            await build_activities(db, ticket, now)
            await db.flush()
    except Exception as exc:
        if retryable(exc):
            raise
        error = error_text(exc)
        await db.execute(
            update(TicketActivityBackfill)
            .where(TicketActivityBackfill.ticket_id == ticket.id)
            .values(failed_at=now, error=error)
            .execution_options(synchronize_session=False)
        )
        log.warning("Atividades da OS %s: a montagem pelo histórico falhou (%s)", ticket.id, error)
        return False
    return True


# --------------------------------------------------------------------------- o que a montagem lê


@dataclass(frozen=True)
class Event:
    """Um evento da OS como a montagem lê (`at` = `created_at`)."""

    id: uuid.UUID
    kind: TicketEventType
    at: datetime
    actor_id: uuid.UUID | None = None
    from_value: str | None = None
    to_value: str | None = None
    note: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)

    @property
    def fieldcontrol(self) -> bool:
        return self.data.get("source") == FIELDCONTROL


@dataclass(frozen=True)
class Worklog:
    """Um apontamento do Field Control (um por task concluída: o técnico, o início e o fim)."""

    id: uuid.UUID
    user_id: uuid.UUID | None
    started_at: datetime
    ended_at: datetime


@dataclass(frozen=True)
class Person:
    name: str
    role: UserRole


@dataclass(frozen=True)
class TicketState:
    """A OS como está (a de antes da operação)."""

    id: uuid.UUID
    status: TicketStatus
    assignee_id: uuid.UUID | None
    created_at: datetime
    helper_ids: tuple[uuid.UUID, ...] = ()
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    estimated_minutes: int | None = None
    legacy: bool = False


@dataclass
class Source:
    """Tudo o que a montagem de uma OS lê. `users` (nome e papel) e `reasons` (os motivos de
    improdutiva que existem) dizem também quais ids ainda existem: id que não existe vira nulo."""

    ticket: TicketState
    events: list[Event] = field(default_factory=list)
    worklogs: list[Worklog] = field(default_factory=list)
    users: Mapping[uuid.UUID, Person] = field(default_factory=dict)
    reasons: frozenset[uuid.UUID] = frozenset()


def _uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if value is None:
        return None
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _status(value: Any) -> TicketStatus | None:
    try:
        return TicketStatus(value)
    except ValueError:
        return None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _moment(value: Any) -> datetime | None:
    """Data ISO (como os eventos guardam); sem fuso, UTC."""
    moment = ticket_activities.parse_moment(value)
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment


def _ids(value: Any) -> set[uuid.UUID]:
    if not isinstance(value, list | tuple):
        return set()
    return {found for found in (_uuid(item) for item in value) if found is not None}


def _pair(changes: Any, key: str) -> tuple[datetime | None, datetime | None] | None:
    """O par [antigo, novo] de `changes` (None quando a chave não veio)."""
    if not isinstance(changes, Mapping):
        return None
    pair = changes.get(key)
    if not isinstance(pair, list | tuple) or len(pair) != 2:
        return None
    return _moment(pair[0]), _moment(pair[1])


def _plain(value: str | None) -> str:
    return (value or "").strip(" ").lower()


def same_name(anchor_name: str | None, person_name: str | None) -> bool:
    """O nome da âncora é o da pessoa, com a normalização da migração e4b6d8f0a2c3:
    lower(btrim(to_value)) = lower(btrim(left(btrim(nome), 64)))."""
    if not _plain(anchor_name) or not person_name:
        return False
    return _plain(anchor_name) == _plain(person_name.strip(" ")[:64])


def _is_status(event: Event, to: TicketStatus) -> bool:
    return event.kind == K.STATUS_CHANGED and event.to_value == to.value


def _by_time(event: Event) -> tuple[datetime, str]:
    return event.at, str(event.id)


# --------------------------------------------------------------------------- Field Control


@dataclass(eq=False)
class _Anchor:
    event: Event
    task: str | None
    technician_id: uuid.UUID | None
    name: str | None
    taken: bool = False
    # Separada (passo 4): a única âncora com a hora de uma cancelada.
    held: bool = False

    @property
    def at(self) -> datetime:
        return self.event.at


@dataclass(eq=False)
class _Arrival:
    event: Event
    taken: bool = False


@dataclass(eq=False)
class _Outcome:
    event: Event
    result: ActivityResult
    author: uuid.UUID | None
    arrival: datetime | None = None
    anchor: _Anchor | None = None

    @property
    def at(self) -> datetime:
        return self.event.at


def _anchor(event: Event, users: Mapping[uuid.UUID, Person]) -> _Anchor:
    """O `assigned` do Field Control: a task e o técnico (o id em `data.technician_id`, ou em
    `to_value` quando é um id, se a pessoa existe), senão só o nome."""
    task = event.data.get("task")
    technician_id = _uuid(event.data.get("technician_id"))
    if technician_id not in users:
        technician_id = _uuid(event.to_value)
        if technician_id not in users:
            technician_id = None
    name = None
    if technician_id is None and _uuid(event.to_value) is None:
        name = (event.to_value or "").strip()[:TECHNICIAN_NAME_MAX] or None
    return _Anchor(
        event=event,
        task=str(task)[:EXTERNAL_REF_MAX] if task not in (None, "") else None,
        technician_id=technician_id,
        name=name,
    )


def _take(
    arrivals: Sequence[_Arrival],
    accept: Callable[[uuid.UUID | None], bool],
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    latest: bool = False,
) -> datetime | None:
    """Reserva a chegada livre (a mais antiga, ou a mais recente) do técnico na janela."""
    pool = [
        arrival
        for arrival in arrivals
        if not arrival.taken
        and accept(arrival.event.actor_id)
        and (start is None or arrival.event.at >= start)
        and (end is None or arrival.event.at <= end)
    ]
    if not pool:
        return None
    chosen = pool[-1] if latest else pool[0]
    chosen.taken = True
    return chosen.event.at


def _claim(
    anchors: Sequence[_Anchor], accept: Callable[[_Anchor], bool], *, until: datetime | None = None
) -> _Anchor | None:
    """Fica com a âncora livre mais antiga (na ordem das âncoras) que serve."""
    for anchor in anchors:
        if not anchor.taken and (until is None or anchor.at <= until) and accept(anchor):
            anchor.taken = True
            return anchor
    return None


def _match(
    outcomes: Sequence[_Outcome],
    anchors: Sequence[_Anchor],
    users: Mapping[uuid.UUID, Person],
    *,
    held: bool,
) -> None:
    """Passo 4: as concluídas e improdutivas ainda sem âncora (em ordem de hora) ficam com a âncora
    livre mais antiga até a hora delas, só entre as separadas (`held`) ou só entre as outras: 1º a
    do técnico (o autor); depois, as que sobraram, a só com nome igual ao do autor ou, sem autor, a
    sem técnico (a atividade guarda o nome)."""
    for out in outcomes:
        if out.anchor is None and out.author is not None:
            out.anchor = _claim(
                anchors,
                lambda a, author=out.author: a.held == held and a.technician_id == author,
                until=out.at,
            )
    for out in outcomes:
        if out.anchor is not None:
            continue
        if out.author is None:
            out.anchor = _claim(
                anchors, lambda a: a.held == held and a.technician_id is None, until=out.at
            )
        elif (person := users.get(out.author)) is not None:
            out.anchor = _claim(
                anchors,
                lambda a, name=person.name: (
                    a.held == held and a.technician_id is None and same_name(a.name, name)
                ),
                until=out.at,
            )


def _of(anchor: _Anchor, technician_id: uuid.UUID, name: str | None) -> bool:
    """A âncora é do técnico: o id, ou só o nome igual ao dele."""
    if anchor.technician_id is not None:
        return anchor.technician_id == technician_id
    return same_name(anchor.name, name)


def _arrive_completed(
    done: Sequence[_Outcome], worklogs: Sequence[Worklog], arrivals: Sequence[_Arrival]
) -> None:
    """Passo 2: a chegada da concluída pelo apontamento do Field Control dela (o mesmo técnico e o
    mesmo fim; empate pelo início): o `in_progress` do técnico na hora do início, que fica
    reservado; sem ele (task sem início), sem chegada. As sem apontamento depois: o livre mais
    recente até o fim."""
    pool = sorted(worklogs, key=lambda w: (w.ended_at, w.started_at, str(w.id)))
    used: set[uuid.UUID] = set()
    without: list[_Outcome] = []
    for out in sorted(done, key=lambda o: _by_time(o.event)):
        found = next(
            (
                w
                for w in pool
                if w.id not in used and w.user_id == out.author and w.ended_at == out.at
            ),
            None,
        )
        if found is None:
            without.append(out)
            continue
        used.add(found.id)
        out.arrival = _take(
            arrivals,
            lambda actor, author=out.author: actor == author,
            start=found.started_at,
            end=found.started_at,
        )
    for out in without:
        out.arrival = _take(
            arrivals, lambda actor, author=out.author: actor == author, end=out.at, latest=True
        )


def _fc_row(
    ticket_id: uuid.UUID,
    *,
    opened_at: datetime,
    result: ActivityResult,
    technician_id: uuid.UUID | None = None,
    technician_name: str | None = None,
    external_ref: str | None = None,
    arrived_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> Row:
    return Row(
        ticket_id=ticket_id,
        seq=0,
        opened_at=opened_at,
        technician_id=technician_id,
        source=ActivitySource.FIELDCONTROL,
        external_ref=external_ref,
        technician_name=technician_name if technician_id is None else None,
        arrived_at=arrived_at,
        arrival_source=ArrivalSource.FIELDCONTROL if arrived_at is not None else None,
        finished_at=finished_at,
        result=result,
    )


def _seq_key(row: Row) -> tuple[Any, ...]:
    """Passo 6: (abertura, fim, task, técnico), com os nulos por último."""
    return (
        row.opened_at,
        row.finished_at is None,
        row.finished_at or row.opened_at,
        row.external_ref is None,
        row.external_ref or "",
        row.technician_id is None and row.technician_name is None,
        str(row.technician_id or ""),
        row.technician_name or "",
    )


def assemble_fieldcontrol(
    ticket_id: uuid.UUID,
    events: Sequence[Event],
    worklogs: Sequence[Worklog],
    *,
    status: TicketStatus,
    assignee_id: uuid.UUID | None,
    users: Mapping[uuid.UUID, Person],
) -> list[Row]:
    """As atividades do Field Control (passos 1 a 6 do docstring do módulo), com o estado do Field
    Control (`status`, `assignee_id`: a situação e o responsável de antes do 1º evento nativo)."""
    if not events:
        return []
    last = max(event.at for event in events)
    # 1. âncoras, desfechos e chegadas.
    anchors = sorted(
        (_anchor(event, users) for event in events if event.kind == K.ASSIGNED),
        key=lambda a: (a.at, a.task or "", str(a.event.id)),
    )
    arrivals = [
        _Arrival(event)
        for event in sorted(events, key=_by_time)
        if _is_status(event, S.IN_PROGRESS)
    ]
    done = [
        _Outcome(event, R.COMPLETED, event.actor_id)
        for event in events
        if _is_status(event, S.RESOLVED)
    ]
    lost = [
        _Outcome(event, R.UNPRODUCTIVE, event.actor_id)
        for event in events
        if event.kind == K.UNPRODUCTIVE_VISIT
    ]
    dropped = [
        _Outcome(event, R.CANCELLED, None)
        for event in events
        if _is_status(event, S.CANCELLED) and (event.note or "").startswith(FC_CANCELLED_NOTE)
    ]
    # 2 e 3. as chegadas das concluídas e depois das improdutivas.
    _arrive_completed(done, worklogs, arrivals)
    for out in sorted(lost, key=lambda o: _by_time(o.event)):
        out.arrival = _take(
            arrivals, lambda actor, author=out.author: actor == author, end=out.at, latest=True
        )
    # 4. as âncoras. Separada: a única âncora com a hora de uma cancelada (sem completedAt, a
    # cancelada fica na hora da criação da task, que é a da âncora dela). Nada é reservado: a
    # separada só vai para uma concluída ou improdutiva sem outra âncora (a task criada no instante
    # do cancelamento, ou a cancelada sem âncora própria) e, senão, fica com a cancelada.
    for out in dropped:
        same = [anchor for anchor in anchors if anchor.at == out.at]
        if len(same) == 1:
            same[0].held = True
    primary = sorted(
        [*done, *lost],
        key=lambda o: (o.at, o.arrival is None, o.arrival or o.at, str(o.event.id)),
    )
    # 1ª e 2ª passadas sem as separadas; a 3ª, só sobre elas, para as que ficaram sem âncora.
    _match(primary, anchors, users, held=False)
    _match(primary, anchors, users, held=True)
    # As canceladas por último: a âncora livre de hora igual (a separada que sobrou), senão a mais
    # antiga até a hora delas.
    responsible = assignee_id if status in ticket_activities.OPEN_STATES else None
    person = users.get(responsible) if responsible is not None else None
    responsible_name = person.name if person is not None else None
    for out in sorted(dropped, key=lambda o: _by_time(o.event)):
        anchor = _claim(anchors, lambda a, at=out.at: a.at == at)
        if anchor is None:
            kept = None
            if responsible is not None:
                mine = [a for a in anchors if not a.taken and _of(a, responsible, responsible_name)]
                kept = mine[-1] if mine else None
            anchor = _claim(anchors, lambda a, kept=kept: a is not kept, until=out.at)
        out.anchor = anchor

    rows: list[Row] = []
    for out in [*primary, *dropped]:
        anchor = out.anchor
        technician_id, name = out.author, None
        if technician_id is None and anchor is not None:
            technician_id, name = anchor.technician_id, anchor.name
        rows.append(
            _fc_row(
                ticket_id,
                opened_at=anchor.at if anchor is not None else (out.arrival or out.at),
                result=out.result,
                technician_id=technician_id,
                technician_name=name,
                external_ref=anchor.task if anchor is not None else None,
                arrived_at=out.arrival,
                finished_at=out.at,
            )
        )
    # 5. as âncoras sem desfecho. "Concluída ou improdutiva depois dela": a de uma âncora seguinte
    # (uma task posterior, como a task efetiva do importador) ou, sem âncora, de hora maior.
    free = [anchor for anchor in anchors if not anchor.taken]
    place = {id(anchor): index for index, anchor in enumerate(anchors)}
    opened: _Anchor | None = None
    if responsible is not None and free:
        latest = free[-1]

        def after(out: _Outcome) -> bool:
            if out.anchor is not None:
                return place[id(out.anchor)] > place[id(latest)]
            return out.at > latest.at

        if _of(latest, responsible, responsible_name) and not any(after(o) for o in primary):
            opened = latest
    moments = sorted({out.at for out in [*primary, *dropped]} | {a.at for a in anchors})
    unfinished: list[Row] = []
    open_row: Row | None = None
    for anchor in free:
        if anchor is opened:
            open_row = _fc_row(
                ticket_id,
                opened_at=anchor.at,
                result=R.OPEN,
                technician_id=responsible,
                external_ref=anchor.task,
            )
            continue
        end = next((moment for moment in moments if moment > anchor.at), last)
        unfinished.append(
            _fc_row(
                ticket_id,
                opened_at=anchor.at,
                result=R.UNFINISHED,
                technician_id=anchor.technician_id,
                technician_name=anchor.name,
                external_ref=anchor.task,
                finished_at=end,
            )
        )
    if responsible is not None and open_row is None:
        open_row = _fc_row(ticket_id, opened_at=last, result=R.OPEN, technician_id=responsible)
    # 6. as chegadas da aberta e das sem desfecho.
    for row in sorted(unfinished, key=_seq_key):
        row.arrived_at = _take(
            arrivals,
            _accepts(row.technician_id, row.technician_name, users),
            start=row.opened_at,
            end=row.finished_at,
        )
    if open_row is not None:
        open_row.arrived_at = _take(
            arrivals, lambda actor: actor == responsible, start=open_row.opened_at
        )
    rows.extend(unfinished)
    if open_row is not None:
        rows.append(open_row)
    for row in rows:
        row.arrival_source = ArrivalSource.FIELDCONTROL if row.arrived_at is not None else None
    rows.sort(key=_seq_key)
    for seq, row in enumerate(rows, start=1):
        row.seq = seq
    return rows


def _accepts(
    technician_id: uuid.UUID | None, name: str | None, users: Mapping[uuid.UUID, Person]
) -> Callable[[uuid.UUID | None], bool]:
    """De quem é a chegada da atividade: do técnico dela; na só com nome, sem autor ou do autor
    com o mesmo nome."""
    if technician_id is not None:
        return lambda actor: actor == technician_id

    def accept(actor: uuid.UUID | None) -> bool:
        if actor is None:
            return True
        person = users.get(actor)
        return person is not None and same_name(name, person.name)

    return accept


# --------------------------------------------------------------------------- nativas


def reads(event: Event) -> bool:
    """O evento alimenta a máquina (o `updated`, só com a agenda)."""
    if event.kind == K.UPDATED:
        changes = event.data.get("changes")
        return isinstance(changes, Mapping) and any(key in changes for key in SCHEDULE_KEYS)
    return event.kind in MACHINE_KINDS


def undo_corrections(events: Sequence[Event]) -> dict[uuid.UUID, datetime]:
    """A hora de cada evento com as correções desfeitas, em todos os eventos da OS (o "Corrigir
    horários" move eventos de qualquer origem, também os do Field Control): do `times_corrected`
    mais novo ao mais antigo, o que ele moveu volta ao valor antigo (a saída, o 1º `→ in_progress`
    e o último `→ resolved` com a hora nova), menos quando outro com o mesmo destino já está na
    hora antiga (OS do Field Control com várias visitas: o antigo gravado é o início de outra
    task; a 1ª visita fica sem a chegada)."""
    at = {event.id: event.at for event in events}
    moved = sorted((e for e in events if e.kind == K.STATUS_CHANGED), key=_by_time)
    fixes = sorted((e for e in events if e.kind == K.TIMES_CORRECTED), key=_by_time, reverse=True)
    for fix in fixes:
        changes = fix.data.get("changes")
        for key, target, last in MOVED:
            pair = _pair(changes, key)
            if pair is None or pair[0] is None or pair[1] is None:
                continue
            old, new = pair
            found = [e for e in moved if e.to_value == target.value and at[e.id] == new]
            if not found:
                continue
            event = found[-1] if last else found[0]
            if any(
                other is not event and other.to_value == target.value and at[other.id] == old
                for other in moved
            ):
                continue
            at[event.id] = old
    return at


def ordered(
    events: Sequence[Event], at: Mapping[uuid.UUID, datetime]
) -> list[tuple[datetime, Event]]:
    """Os eventos nativos em ordem: a hora (`at`, com as correções desfeitas), o tipo e o id."""
    return sorted(
        ((at[event.id], event) for event in events),
        key=lambda pair: (pair[0], RANK.get(pair[1].kind, len(RANK)), str(pair[1].id)),
    )


def _schedule_olds(event: Event) -> dict[str, datetime | None]:
    """Os campos da agenda que o evento mexe, com o valor de antes (None: não guardou)."""
    if event.kind == K.UPDATED:
        changes = event.data.get("changes")
        out: dict[str, datetime | None] = {}
        for key in SCHEDULE_KEYS:
            pair = _pair(changes, key)
            if pair is not None:
                out[key] = pair[0]
        return out
    if event.kind == K.UNPRODUCTIVE_VISIT and event.data.get("previous_schedule"):
        # A improdutiva só guarda o início da agenda que saiu.
        return {
            "scheduled_start": _moment(event.data.get("previous_schedule")),
            "scheduled_end": None,
        }
    if event.kind == K.STATUS_CHANGED and (_scheduling(event) or _unscheduling(event)):
        return dict.fromkeys(SCHEDULE_KEYS)
    return {}


def _scheduling(event: Event) -> datetime | None:
    """A transição para "Agendado" com a data (`data.scheduled_start`)."""
    if not _is_status(event, S.SCHEDULED):
        return None
    return _moment(event.data.get("scheduled_start"))


def _unscheduling(event: Event) -> bool:
    """O "Desmarcar": Agendado → Atribuído sem ser pela improdutiva (a agenda sai)."""
    return (
        _is_status(event, S.ASSIGNED)
        and event.from_value == S.SCHEDULED.value
        and not event.data.get("unproductive")
    )


def _initial_schedule(
    ticket: TicketState, order: Sequence[tuple[datetime, Event]]
) -> tuple[datetime | None, datetime | None]:
    """A agenda de antes do 1º evento: cada campo, o antigo do 1º evento que o mexe (None quando
    ele não guardou), ou o de agora sem evento."""
    values: dict[str, datetime | None] = {
        "scheduled_start": ticket.scheduled_start,
        "scheduled_end": ticket.scheduled_end,
    }
    decided: set[str] = set()
    for _, event in order:
        for key, old in _schedule_olds(event).items():
            if key not in decided:
                values[key] = old
                decided.add(key)
        if len(decided) == len(SCHEDULE_KEYS):
            break
    return values["scheduled_start"], values["scheduled_end"]


def _initial_helpers(
    ticket: TicketState, order: Sequence[tuple[datetime, Event]]
) -> set[uuid.UUID]:
    """Os auxiliares de antes do 1º evento: os de agora com os `helpers_changed` desfeitos do
    último ao primeiro."""
    helpers = set(ticket.helper_ids)
    for _, event in reversed(order):
        if event.kind == K.HELPERS_CHANGED:
            helpers -= _ids(event.data.get("added_ids"))
            helpers |= _ids(event.data.get("removed_ids"))
    return helpers


def _chain_head(group: Sequence[Event]) -> Event | None:
    """Dos `status_changed` do mesmo instante, o que começa a cadeia (sai de uma situação que
    nenhum outro deles deixa)."""
    if not group:
        return None
    targets = {event.to_value for event in group}
    return next((event for event in group if event.from_value not in targets), group[0])


def state_before(
    ticket: TicketState,
    order: Sequence[tuple[datetime, Event]],
    users: Mapping[uuid.UUID, Person],
) -> tuple[TicketStatus, uuid.UUID | None]:
    """A situação e o responsável de antes do 1º evento nativo (o `from_value` do 1º
    `status_changed` e do 1º `assigned`); sem eles, os de agora."""
    statuses = [(at, event) for at, event in order if event.kind == K.STATUS_CHANGED]
    status = ticket.status
    if statuses:
        first = statuses[0][0]
        head = _chain_head([event for at, event in statuses if at == first])
        if head is not None:
            status = _status(head.from_value) or ticket.status
    assigned = next((event for _, event in order if event.kind == K.ASSIGNED), None)
    assignee = _uuid(assigned.from_value) if assigned is not None else ticket.assignee_id
    return status, assignee if assignee in users else None


@dataclass
class _Replay:
    """A OS na reconstrução (o que a máquina lê em cada evento)."""

    ticket_id: uuid.UUID
    status: TicketStatus
    assignee_id: uuid.UUID | None
    helper_ids: set[uuid.UUID]
    start: datetime | None
    end: datetime | None

    def facts(self) -> Facts:
        return Facts(
            ticket_id=self.ticket_id,
            status=self.status,
            assignee_id=self.assignee_id,
            helper_ids=tuple(sorted(self.helper_ids, key=str)),
            scheduled_start=self.start,
            scheduled_end=self.end,
        )


def replay_native(
    rows: list[Row],
    source: Source,
    order: Sequence[tuple[datetime, Event]],
    *,
    status: TicketStatus,
    assignee_id: uuid.UUID | None,
) -> None:
    """Os eventos nativos (em `order`) alimentam a máquina dos ganchos, partindo de `rows` (as do
    Field Control, ou nenhuma) e do estado inicial dado; os efeitos não são despachados."""
    from app.services.tickets import VISIT_WINDOW  # tickets usa a máquina: import tardio

    ticket, users = source.ticket, source.users

    def known(user_id: uuid.UUID | None) -> uuid.UUID | None:
        return user_id if user_id in users else None

    start, end = _initial_schedule(ticket, order)
    helpers = _initial_helpers(ticket, order) - {assignee_id}
    state = _Replay(
        ticket.id, status, assignee_id, {h for h in helpers if h is not None}, start, end
    )
    created = next((at for at, event in order if event.kind == K.CREATED), None)
    creation = {"pending": created is not None, "assigned": False}
    # O `status_changed` da improdutiva (o destino diz se a agenda nova ficou), pela hora original.
    unproductive_moves = {
        event.at: event
        for _, event in order
        if event.kind == K.STATUS_CHANGED and event.data.get("unproductive")
    }
    field_moves: list[tuple[datetime, Event]] = []

    def creation_schedule() -> None:
        # A agenda da abertura vai para a atividade, mesmo no passado (tickets.create_ticket).
        creation["pending"] = False
        if creation["assigned"] and created is not None and (state.start or state.end):
            ticket_activities.schedule_changed(rows, state.facts(), created)

    def visit_began(at: datetime) -> datetime | None:
        """tickets._visit_began: o início da ida a campo mais recente das 12 h antes de `at`."""
        began: datetime | None = None
        for moment, event in reversed(field_moves):
            if moment >= at or moment < at - VISIT_WINDOW:
                continue
            if event.to_value in FIELD_RUN:
                began = _moment(event.data.get("declared_at")) or moment
            elif began is not None:
                break
        return began

    def apply(at: datetime, event: Event) -> None:
        data = event.data
        if event.kind == K.ASSIGNED:
            new_id = known(_uuid(event.to_value))
            if new_id == state.assignee_id:
                return  # só o grupo mudou
            state.assignee_id = new_id
            # Quem passa a responsável sai dos auxiliares sem evento (tickets._assign).
            if new_id is not None:
                state.helper_ids.discard(new_id)
            if created is not None and at == created:
                creation["assigned"] = True
            ticket_activities.assignee_changed(
                rows, state.facts(), new_id, at, actor_id=known(event.actor_id)
            )
        elif event.kind == K.STATUS_CHANGED:
            to = _status(event.to_value)
            if to is None:
                return
            from_status = _status(event.from_value) or state.status
            moved_to = _scheduling(event)
            if moved_to is not None and moved_to != state.start:
                # A agenda da transição vai antes da mudança (tickets.transition_ticket); o fim
                # não fica no evento: o da estimativa.
                state.start = moved_to
                minutes = ticket.estimated_minutes
                state.end = moved_to + timedelta(minutes=minutes) if minutes else None
                ticket_activities.schedule_changed(rows, state.facts(), at)
            elif _unscheduling(event):
                state.start = state.end = None
                ticket_activities.schedule_changed(rows, state.facts(), at)
            state.status = to
            actor = users.get(event.actor_id) if event.actor_id is not None else None
            ticket_activities.status_changed(
                rows,
                state.facts(),
                from_status,
                to,
                at,
                by_technician=actor is not None and actor.role == UserRole.TECHNICIAN,
                declared_at=_moment(data.get("declared_at")),
                distance_m=_int(data.get("distance_m")),
            )
            field_moves.append((at, event))
        elif event.kind == K.UPDATED:
            changes = data.get("changes")
            start_pair = _pair(changes, "scheduled_start")
            end_pair = _pair(changes, "scheduled_end")
            if start_pair is not None:
                state.start = start_pair[1]
            if end_pair is not None:
                state.end = end_pair[1]
            ticket_activities.schedule_changed(rows, state.facts(), at)
        elif event.kind == K.UNPRODUCTIVE_VISIT:
            declared = _moment(data.get("declared_at"))
            move = unproductive_moves.get(event.at)
            target = _status(move.to_value) if move is not None else state.status
            keep = target == S.SCHEDULED  # a agenda nova ficou (tickets._keeps_new_schedule)
            visit_at = at
            if declared is not None:
                visit_at = declared
            elif keep:
                visit_at = visit_began(at) or at
            if not keep:
                state.start = state.end = None
            reason_id = _uuid(data.get("reason_id"))
            reason = data.get("reason")
            ticket_activities.unproductive(
                rows,
                state.facts(),
                at,
                visit_at=visit_at,
                reason_id=reason_id if reason_id in source.reasons else None,
                reason=reason if isinstance(reason, str) else None,
                declared_at=declared,
            )
        elif event.kind == K.HELPERS_CHANGED:
            state.helper_ids |= _ids(data.get("added_ids"))
            state.helper_ids -= _ids(data.get("removed_ids"))
            if state.assignee_id is not None:
                state.helper_ids.discard(state.assignee_id)
            ticket_activities.helpers_changed(rows, state.facts())
        elif event.kind == K.TIMES_CORRECTED:
            ticket_activities.times_corrected(
                rows,
                data.get("changes") or {},
                at,
                legacy=ticket.legacy,
                actor_id=known(event.actor_id),
            )

    index = 0
    while index < len(order):
        at, first = order[index]
        stop = index + 1
        while stop < len(order) and order[stop][0] == at and order[stop][1].kind == first.kind:
            stop += 1
        if creation["pending"] and created is not None and at > created:
            creation_schedule()
        group = [event for _, event in order[index:stop]]
        if first.kind == K.STATUS_CHANGED:
            # Dois no mesmo instante: primeiro o que sai da situação corrente, depois o id.
            while group:
                event = next((e for e in group if e.from_value == state.status.value), group[0])
                group.remove(event)
                apply(at, event)
        else:
            for event in group:
                apply(at, event)
        index = stop
    if creation["pending"]:
        creation_schedule()


def _finish(rows: list[Row], source: Source, last: datetime) -> None:
    """No fim: a aberta nativa não iniciada fica com a agenda de agora da OS (quando ela não é
    anterior à abertura: a agenda do payload da transição para destino ≠ scheduled não vira
    evento), e a invariante I é reparada com a OS."""
    ticket = source.ticket
    open_row = ticket_activities.find_open(rows)
    if (
        open_row is not None
        and open_row.source == ActivitySource.NATIVE
        and not open_row.started
        and ticket.scheduled_start is not None
        and ticket.scheduled_start >= open_row.opened_at
    ):
        ticket_activities.set_schedule(
            open_row, ticket.scheduled_start, ticket.scheduled_end, max(last, open_row.opened_at)
        )
    assignee = ticket.assignee_id if ticket.assignee_id in source.users else None
    if open_row is not None and not (
        ticket.status in ticket_activities.OPEN_STATES
        and assignee is not None
        and open_row.technician_id == assignee
    ):
        # O histórico não explica a aberta (falta evento): ela fica sem desfecho.
        ticket_activities.close(open_row, R.UNFINISHED, max(last, open_row.opened_at))
    facts = Facts(
        ticket_id=ticket.id,
        status=ticket.status,
        assignee_id=assignee,
        helper_ids=ticket.helper_ids,
        scheduled_start=ticket.scheduled_start,
        scheduled_end=ticket.scheduled_end,
    )
    ticket_activities.repair(rows, facts, last)


def assemble(source: Source) -> list[Row]:
    """As atividades da OS pelo histórico (pura; o docstring do módulo tem as regras)."""
    ticket, users = source.ticket, source.users
    imported = [event for event in source.events if event.fieldcontrol]
    native = [event for event in source.events if not event.fieldcontrol and reads(event)]
    # As correções de horário desfeitas em todos os eventos: o Field Control monta com as horas de
    # antes delas (a mesma hora no último evento e no fim das `unfinished`), e o `times_corrected`
    # nativo aplica a R6 na hora dele, como o gancho faria.
    at = undo_corrections([*imported, *native])
    fc = [
        event if at[event.id] == event.at else dataclasses.replace(event, at=at[event.id])
        for event in imported
    ]
    order = ordered(native, at)
    created = next((event for _, event in order if event.kind == K.CREATED), None)
    if fc or created is None:
        status, assignee_id = state_before(ticket, order, users)
    else:
        status, assignee_id = _status(created.to_value) or S.NEW, None
    rows: list[Row] = []
    if fc:
        rows = assemble_fieldcontrol(
            ticket.id,
            fc,
            source.worklogs,
            status=status,
            assignee_id=assignee_id,
            users=users,
        )
    replay_native(rows, source, order, status=status, assignee_id=assignee_id)
    moments = [event.at for event in fc] + [moment for moment, _ in order]
    _finish(rows, source, max(moments, default=ticket.created_at))
    return rows


# --------------------------------------------------------------------------- banco

EVENTS = TicketEvent.__table__
WORKLOGS = TicketWorklog.__table__
# Os dados do bloco em montagem, na sessão (`_block`).
BLOCK_KEY = "ticket_activities_history.block"


@dataclass(frozen=True)
class _Block:
    now: datetime
    sources: Mapping[uuid.UUID, Source]


def _state_of(ticket: Ticket) -> TicketState:
    return TicketState(
        id=ticket.id,
        status=ticket.status,
        assignee_id=ticket.assignee_id,
        created_at=ticket.created_at,
        scheduled_start=ticket.scheduled_start,
        scheduled_end=ticket.scheduled_end,
        estimated_minutes=ticket.estimated_minutes,
        legacy=ticket.legacy is not None,
    )


def _referenced(event: Event) -> Iterable[uuid.UUID | None]:
    yield event.actor_id
    if event.kind == K.ASSIGNED:
        yield _uuid(event.from_value)
        yield _uuid(event.to_value)
        yield _uuid(event.data.get("technician_id"))


async def _load(
    db: AsyncSession, states: Sequence[TicketState], now: datetime
) -> dict[uuid.UUID, Source]:
    """O que a montagem lê de várias OS, numa consulta por tabela: os eventos que a máquina usa
    (os nativos de `created_at < now` e todos os do Field Control), os apontamentos do Field
    Control (sem `worklog_added` e criados no fim; todos, como os eventos dele), os auxiliares, os
    nomes e papéis das pessoas e os motivos de improdutiva que existem."""
    sources = {state.id: Source(ticket=state) for state in states}
    ids = list(sources)
    if not ids:
        return sources
    changes = EVENTS.c.data["changes"]
    found = await db.execute(
        select(
            EVENTS.c.id,
            EVENTS.c.ticket_id,
            EVENTS.c.event_type,
            EVENTS.c.actor_id,
            EVENTS.c.from_value,
            EVENTS.c.to_value,
            EVENTS.c.note.startswith(FC_CANCELLED_NOTE, autoescape=True).label("fc_cancel"),
            EVENTS.c.data,
            EVENTS.c.created_at,
        )
        .where(
            EVENTS.c.ticket_id.in_(ids),
            # O corte de hora só nos nativos: os do Field Control guardam a hora do Field Control
            # (um com hora no futuro sumiria da montagem para sempre).
            or_(EVENTS.c.created_at < now, EVENTS.c.data["source"].astext == FIELDCONTROL),
            EVENTS.c.event_type.in_(sorted(MACHINE_KINDS)),
            or_(
                EVENTS.c.event_type != K.UPDATED,
                changes.has_key("scheduled_start"),
                changes.has_key("scheduled_end"),
            ),
        )
        .order_by(EVENTS.c.ticket_id, EVENTS.c.created_at, EVENTS.c.id)
    )
    for row in found:
        sources[row.ticket_id].events.append(
            Event(
                id=row.id,
                kind=TicketEventType(row.event_type),
                at=row.created_at,
                actor_id=row.actor_id,
                from_value=row.from_value,
                to_value=row.to_value,
                # Da nota, só importa se é a da task cancelada no Field Control (a da conclusão
                # pode ser longa: não vem do banco).
                note=FC_CANCELLED_NOTE if row.fc_cancel else None,
                data=row.data if isinstance(row.data, dict) else {},
            )
        )
    legacy = [state.id for state in states if state.legacy]
    if legacy:
        native_log = exists().where(
            EVENTS.c.ticket_id == WORKLOGS.c.ticket_id,
            EVENTS.c.event_type == K.WORKLOG_ADDED,
            EVENTS.c.data["worklog_id"].astext == cast(WORKLOGS.c.id, String),
        )
        logs = await db.execute(
            select(
                WORKLOGS.c.id,
                WORKLOGS.c.ticket_id,
                WORKLOGS.c.user_id,
                WORKLOGS.c.started_at,
                WORKLOGS.c.ended_at,
            ).where(
                WORKLOGS.c.ticket_id.in_(legacy),
                WORKLOGS.c.ended_at.is_not(None),
                WORKLOGS.c.created_at == WORKLOGS.c.ended_at,
                ~native_log,
            )
        )
        for row in logs:
            sources[row.ticket_id].worklogs.append(
                Worklog(
                    id=row.id, user_id=row.user_id, started_at=row.started_at, ended_at=row.ended_at
                )
            )
    helpers: dict[uuid.UUID, list[uuid.UUID]] = {}
    for ticket_id, user_id in await db.execute(
        select(ticket_helpers.c.ticket_id, ticket_helpers.c.user_id).where(
            ticket_helpers.c.ticket_id.in_(ids)
        )
    ):
        helpers.setdefault(ticket_id, []).append(user_id)
    wanted: set[uuid.UUID | None] = {state.assignee_id for state in states}
    reason_ids: set[uuid.UUID | None] = set()
    for source in sources.values():
        source.ticket = dataclasses.replace(
            source.ticket, helper_ids=tuple(sorted(helpers.get(source.ticket.id, []), key=str))
        )
        for event in source.events:
            wanted.update(_referenced(event))
            if event.kind == K.UNPRODUCTIVE_VISIT:
                reason_ids.add(_uuid(event.data.get("reason_id")))
    wanted.discard(None)
    reason_ids.discard(None)
    users: dict[uuid.UUID, Person] = {}
    if wanted:
        for user_id, name, role in await db.execute(
            select(User.id, User.name, User.role).where(User.id.in_(wanted))
        ):
            users[user_id] = Person(name=name, role=role)
    reasons: frozenset[uuid.UUID] = frozenset()
    if reason_ids:
        reasons = frozenset(
            await db.scalars(
                select(UnproductiveReason.id).where(UnproductiveReason.id.in_(reason_ids))
            )
        )
    for source in sources.values():
        source.users = users
        source.reasons = reasons
    return sources


async def build_activities(db: AsyncSession, ticket: Ticket, now: datetime) -> None:
    """Monta e grava as atividades da OS pelo histórico (os eventos nativos de `created_at < now` e
    todos os do Field Control; "a OS" é a de antes da operação): o Field Control, as nativas e as
    mistas (contrato da Etapa 2, §2.4). No bloco, os dados vêm do que ele já carregou; sozinha,
    carrega os desta OS."""
    block = db.info.get(BLOCK_KEY)
    source = None
    if isinstance(block, _Block) and block.now == now:
        source = block.sources.get(ticket.id)
    if source is None:
        source = (await _load(db, [_state_of(ticket)], now))[ticket.id]
    await ticket_activities.save_rows(db, assemble(source), now)


async def _block(db: AsyncSession, size: int) -> tuple[int, int]:
    """Um bloco: trava até `size` OS marcadas (sem falha, em ordem de id, pulando as travadas),
    carrega o que elas leem de uma vez e monta cada uma (`build_marked`, com o SAVEPOINT e a
    reivindicação da marca). Sem commit; devolve (travadas, montadas)."""
    now = utcnow()
    ids = list((await db.execute(PICK, {"n": size})).scalars())
    if not ids:
        return 0, 0
    tickets = {
        ticket.id: ticket
        for ticket in await db.scalars(
            select(Ticket).where(Ticket.id.in_(ids)).options(noload("*"))
        )
    }
    sources = await _load(db, [_state_of(ticket) for ticket in tickets.values()], now)
    db.info[BLOCK_KEY] = _Block(now=now, sources=sources)
    built = 0
    try:
        for ticket_id in ids:
            ticket = tickets.get(ticket_id)
            if ticket is not None and await build_marked(db, ticket, now):
                built += 1
    finally:
        db.info.pop(BLOCK_KEY, None)
    return len(ids), built


async def prepare_block(db: AsyncSession, *, size: int = BLOCK_SIZE) -> int:
    """Um bloco de até `size` OS marcadas (sem falha), travadas com SKIP LOCKED, montadas e
    gravadas, com commit; devolve quantas montou. Impasse e falha de serialização (40P01, 40001)
    sobem, com o bloco desfeito."""
    _, built = await _block(db, size)
    await db.commit()
    return built


async def prepare_batch(
    maker: async_sessionmaker[AsyncSession] | None = None,
    *,
    limit: int = BATCH_LIMIT,
    budget_s: float = BATCH_BUDGET_S,
    size: int = BLOCK_SIZE,
) -> int:
    """Blocos de até `size` OS, cada um na sua sessão e transação (`maker`, por padrão a da API),
    até travar `limit` OS ou passar `budget_s` segundos, ou acabar o que dá para montar; devolve
    quantas montou. Nenhuma linha fica travada por mais de um bloco."""
    maker = maker or SessionLocal
    started = time.monotonic()
    picked = built = 0
    while picked < limit and time.monotonic() - started < budget_s:
        async with maker() as db:
            locked, done = await _block(db, min(size, limit - picked))
            await db.commit()
        picked += locked
        built += done
        if locked == 0:
            break
    return built


async def run_job(db: AsyncSession) -> int:
    """O job "Atividades do histórico": `prepare_batch` com os blocos em sessões próprias, cada um
    com o seu commit (a transação do job, com a trava das rotinas, não grava aqui); devolve quantas
    OS montou."""
    return await prepare_batch()


async def counts(db: AsyncSession) -> tuple[int, int, int]:
    """(marcas sem falha, marcas com falha, OS na base), numa consulta."""
    pending = (
        select(func.count())
        .select_from(TicketActivityBackfill)
        .where(TicketActivityBackfill.failed_at.is_(None))
        .scalar_subquery()
    )
    failed = (
        select(func.count())
        .select_from(TicketActivityBackfill)
        .where(TicketActivityBackfill.failed_at.is_not(None))
        .scalar_subquery()
    )
    total = select(func.count()).select_from(Ticket).scalar_subquery()
    row = (await db.execute(select(pending, failed, total))).one()
    return int(row[0]), int(row[1]), int(row[2])


async def retry_failed(db: AsyncSession) -> int:
    """As marcas com falha voltam a esperar a montagem (o lote e o `prepare` tentam de novo);
    devolve quantas."""
    result = await db.execute(
        update(TicketActivityBackfill)
        .where(TicketActivityBackfill.failed_at.is_not(None))
        .values(failed_at=None, error=None)
        .execution_options(synchronize_session=False)
    )
    return max(result.rowcount or 0, 0)  # type: ignore[attr-defined]
