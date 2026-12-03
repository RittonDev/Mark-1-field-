"""Regras de negócio da OS: abertura, edição, atribuição, status, acompanhamentos.

As rotas HTTP e a sincronização mobile chamam estas funções; nenhuma regra de
OS deve morar na camada de rotas.
"""

import contextlib
import csv
import io
import math
import re
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from enum import Enum
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from fastapi import UploadFile
from sqlalchemy import (
    DateTime,
    Select,
    and_,
    case,
    column,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, noload, raiseload
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.sql.elements import ColumnElement

from app.core import permissions
from app.core.config import settings
from app.core.enums import (
    ExpenseStatus,
    FormStatus,
    OfferCancelReason,
    OfferStatus,
    TicketEventType,
    TicketPriority,
    TicketStatus,
    UserRole,
    ViolationScope,
)
from app.core.security import create_download_token
from app.db.base import utcnow
from app.models import (
    Asset,
    Category,
    Customer,
    Location,
    Project,
    ServiceType,
    Team,
    Ticket,
    TicketAttachment,
    TicketComment,
    TicketEvent,
    TicketExpense,
    TicketForm,
    TicketOffer,
    TicketWorklog,
    UnproductiveReason,
    User,
    ViolationReason,
)
from app.models.ticket import ticket_helpers
from app.models.user import TICKET_MANAGER_ROLES
from app.schemas.part_request import PartRequestAttachment
from app.schemas.ticket import (
    CommentCreate,
    RecurrenceItem,
    TicketBulkTags,
    TicketCreate,
    TicketDetail,
    TicketFilters,
    TicketRecurrence,
    TicketTimesIn,
    TicketTransition,
    TicketUnproductive,
    TicketUpdate,
    TicketViolationUpdate,
    WorklogCreate,
    format_ticket_code,
)
from app.services import (
    client_report,
    durations,
    geo,
    schedule,
    search,
    sla,
    storage,
    tag_rules,
    technician_status,
    ticket_activities,
)
from app.services import field as field_rules
from app.services import payouts as payouts_svc
from app.services.errors import (
    AccessDenied,
    NotFound,
    PermissionDenied,
    VersionConflict,
    WorkflowError,
)
from app.services.form_prefill import prefill_for
from app.services.realtime import queue_event, unowned_ticket
from app.services.suggestions import km_between
from app.services.workflow import (
    OPEN_STATUSES,
    SLA_PAUSED_STATUSES,
    STATUS_INFO,
    TRANSITIONS,
    UNTOUCHED_STATUSES,
    compute_priority,
    user_can_transition,
    validate_transition,
)

S = TicketStatus
FIELD_ACTIVE = frozenset({S.ASSIGNED, S.SCHEDULED, S.EN_ROUTE, S.IN_PROGRESS})
FINAL = frozenset({S.CLOSED, S.CANCELLED})
# Quem assume sozinho uma OS sem responsável ao iniciar o atendimento.
SELF_ASSIGN_ROLES = frozenset({UserRole.ANALYST})


# --------------------------------------------------------------------------- visibilidade


QUEUE_FORBIDDEN = "Esta OS é de outra fila."


def unowned_clause() -> ColumnElement[bool]:
    """OS "sem analista": sem responsável ou com um que saiu da gestão (desativado ou com outro
    papel). Essas OS não aparecem em fila nenhuma e precisam de alguém."""
    return or_(Ticket.owner_id.is_(None), Ticket.owner_id.in_(orphan_owner_ids()))


def queue_scope_clause(user: User) -> ColumnElement[bool] | None:
    """Fila que a gestão vê (core/permissions.py). "Todas as filas": tudo (None). "Somente a
    própria fila": as OS de que a pessoa é a analista responsável ou a executora e, com a opção,
    as sem analista (para poder puxá-las)."""
    acc = permissions.of(user)
    if acc.all_queues:
        return None
    parts = [Ticket.owner_id == user.id, Ticket.assignee_id == user.id]
    if acc.queue_unowned:
        parts.append(unowned_clause())
    return or_(*parts)


def visibility_clause(user: User) -> ColumnElement[bool] | None:
    if user.can_manage_tickets:
        return queue_scope_clause(user)
    if user.role == UserRole.TECHNICIAN:
        # O técnico só vê as OS em que o analista o colocou (responsável ou outro técnico).
        return schedule.works_on(user.id)
    # Cliente (solicitante): só pelo portal (services/portal), que devolve uma lista fechada de
    # campos. As rotas internas da OS não mostram nada a ele.
    return false()


def is_helper(user: User, ticket: Ticket) -> bool:
    """Outro técnico da visita (não o responsável)."""
    return any(h.id == user.id for h in ticket.helpers)


def attachment_visible(attachment: TicketAttachment, user: User) -> bool:
    """O técnico (terceiro) vê as fotos, as fotos dos formulários, a assinatura e o que ele mesmo
    enviou. Documentos do escritório (orçamento, nota, arquivos migrados) ficam com a gestão."""
    if user.role != UserRole.TECHNICIAN:
        return True
    return (
        attachment.uploaded_by_id == user.id
        or attachment.form_id is not None
        or attachment.kind in ("photo", "signature")
    )


def hides_receipts(user: User) -> bool:
    """Comprovante de custo extra é custo: a gestão sem a tela de Custos extras não o vê entre os
    anexos nem mexe nele (o detalhe da OS já sai sem os custos)."""
    return user.can_manage_tickets and not permissions.of(user).can("commercial.expenses")


async def receipt_ids(db: AsyncSession, ticket_id: uuid.UUID) -> set[uuid.UUID]:
    """Anexos da OS que são comprovante de algum custo extra."""
    return set(
        await db.scalars(
            select(TicketExpense.receipt_attachment_id).where(
                TicketExpense.ticket_id == ticket_id,
                TicketExpense.receipt_attachment_id.is_not(None),
            )
        )
    )


def is_unowned(ticket: Ticket) -> bool:
    """A regra de unowned_clause numa OS carregada: sem responsável, ou responsável carregado e
    fora da gestão. Responsável não carregado: na dúvida, não é (nega a visibilidade)."""
    return unowned_ticket(ticket)


def in_queue_scope(user: User, ticket: Ticket) -> bool:
    """A mesma regra de queue_scope_clause numa OS só."""
    acc = permissions.of(user)
    if acc.all_queues:
        return True
    if user.id in (ticket.owner_id, ticket.assignee_id):
        return True
    return acc.queue_unowned and is_unowned(ticket)


def can_view(user: User, ticket: Ticket) -> bool:
    if user.can_manage_tickets:
        return in_queue_scope(user, ticket)
    if user.role == UserRole.TECHNICIAN:
        return ticket.assignee_id == user.id or is_helper(user, ticket)
    return False  # cliente: só pelo portal


TECHNICIAN_TIME = (
    "Só a central mexe no horário da OS: o seu tempo começa ao iniciar e termina ao concluir"
)
VIOLATION_IS_OFFICE = "Só a central justifica a violação de SLA"


def can_edit(user: User, ticket: Ticket) -> bool:
    """Editar os dados da OS (cliente, local, escopo, agenda, técnico...): só a gestão, e a
    qualquer momento, inclusive com a OS concluída, fechada ou cancelada. O técnico é terceiro e
    nunca mexe no horário; ele trabalha na OS (formulários, fotos, assinatura) via `can_work`."""
    return user.can_manage_tickets


def can_work(user: User, ticket: Ticket) -> bool:
    """Trabalhar na OS (formulários, fotos, assinatura): a gestão a qualquer momento; o técnico
    responsável enquanto a OS não foi encerrada."""
    if user.can_manage_tickets:
        return True
    if ticket.status in FINAL:
        return False
    return user.role == UserRole.TECHNICIAN and ticket.assignee_id == user.id


def can_assign(user: User, ticket: Ticket) -> bool:
    """Trocar o técnico: só a gestão, a qualquer momento (corrigir quem atendeu uma OS fechada)."""
    return user.can_manage_tickets


def can_take(user: User, ticket: Ticket) -> bool:
    """Assumir a OS é coisa de analista/supervisor: o técnico recebe a OS atribuída."""
    return (
        user.can_manage_tickets
        and ticket.status in OPEN_STATUSES
        and ticket.assignee_id != user.id
        and (user.can_manage_tickets or ticket.assignee_id is None)
        and can_view(user, ticket)
    )


def allowed_transitions(user: User, ticket: Ticket) -> list[TicketStatus]:
    result: list[TicketStatus] = []
    for to in TRANSITIONS.get(ticket.status, ()):
        if not user_can_transition(
            role=user.role,
            user_id=user.id,
            user_team_id=user.team_id,
            ticket_assignee_id=ticket.assignee_id,
            ticket_team_id=ticket.team_id,
            ticket_requester_id=ticket.requester_id,
            from_status=ticket.status,
            to_status=to,
        ):
            continue
        # Sem responsável, só quem pode assumir a OS consegue (assume automaticamente).
        if (
            STATUS_INFO[to].requires_assignee
            and ticket.assignee_id is None
            and user.role not in SELF_ASSIGN_ROLES
        ):
            continue
        result.append(to)
    return result


def to_detail(ticket: Ticket, user: User) -> TicketDetail:
    detail = TicketDetail.model_validate(ticket)
    detail.allowed_transitions = allowed_transitions(user, ticket)
    detail.can_edit = can_edit(user, ticket)
    detail.can_assign = can_assign(user, ticket)
    # Resposta automática: ao vivo até a conclusão do formulário (que grava o valor).
    for form in detail.forms:
        if form.status != FormStatus.COMPLETED:
            form.prefill = prefill_for(ticket, form.fields, form.answers)
    if not user.is_staff:
        detail.expenses = []  # custo é interno
        detail.legacy = None  # dados de origem da migração: só a equipe
        detail.part_requests = []  # pedido de peça é conversa interna com o técnico
    else:
        for request in detail.part_requests:
            request.attachments = [
                PartRequestAttachment(id=att_id, url=attachment_url(att_id, user))
                for att_id in request.attachment_ids
            ]
    # Link do relatório: a gestão sempre; o técnico responsável, com a OS concluída, para enviar
    # ao cliente pelo app (WhatsApp).
    if user.can_manage_tickets or (
        ticket.assignee_id == user.id and ticket.status in client_report.FINISHED
    ):
        detail.report_link = client_report.link_out(ticket)
    # Valores dos técnicos: a gestão vê todos; o técnico só o dele (o do colega, não).
    if not user.can_manage_tickets:
        detail.payouts = []
    else:
        _commercial_blocks(detail, permissions.of(user))
    if user.role == UserRole.TECHNICIAN:
        detail.my_payout = payouts_svc.my_payout(ticket, user)
        # Reembolso é de cada um: o técnico vê o dele e o material da OS, não o do colega.
        detail.expenses = [
            e for e in detail.expenses if e.technician is None or e.technician.id == user.id
        ]
        field_view(detail)
    return detail


def _commercial_blocks(detail: TicketDetail, acc: permissions.Access) -> None:
    """Blocos comerciais da OS só para quem tem a tela: custos (Custos extras), valores dos
    técnicos (Pagamentos) e os preços do pedido migrado do Field Control (Orçamentos)."""
    if not acc.can("commercial.expenses"):
        detail.expenses = []
    if not acc.can("commercial.payouts"):
        detail.payouts = []
    if not acc.can("commercial.quotes") and isinstance(detail.legacy, dict):
        legacy = dict(detail.legacy)
        if "values" in legacy:
            legacy["values"] = None
        if isinstance(legacy.get("items"), list):
            legacy["items"] = [
                {**item, "value": None, "total": None} if isinstance(item, dict) else item
                for item in legacy["items"]
            ]
        detail.legacy = legacy


def field_view(detail: TicketDetail) -> TicketDetail:
    """O técnico é terceiro: recebe só o necessário para a visita.

    Fica: cliente, local (nome e endereço da loja), agenda, escopo (título, descrição, tipo de
    serviço, recado), o fluxo de campo (status, chegada, permanência) e o
    próprio trabalho (formulários, fotos, assinatura, peças, solução). Sai o que é da gestão:
    prazos e motivos de SLA, analista, equipe, projeto, etiquetas, solicitante, quem abriu, nº do
    chamado do cliente, CNPJ e contato da loja (nome e telefone: quem fala com a loja é a
    central), reincidência e dados migrados.
    """
    blank: dict[str, Any] = {
        "owner": None,
        "team": None,
        "project": None,
        "category": None,
        "tags": [],
        "client_reference": None,
        "requester_name": None,
        "requester": None,
        "requester_contact": None,
        "created_by": None,
        "asset": None,
        "response_due_at": None,
        "resolution_due_at": None,
        # Veredito do Field Control sobre o prazo de solução: também é SLA (com ele o sla_status
        # sairia "met" e diria ao app quais OS tinham prazo).
        "resolution_sla_met_at": None,
        "first_response_at": None,
        "sla_paused_at": None,
        "sla_paused_seconds": 0,
        "response_violation_reason": None,
        "resolution_violation_reason": None,
        "violation_note": None,
        "reopen_count": 0,
        "recurrence_30d": 0,
        "recurrence": None,
        "legacy": None,
        # Ofertas da OS a outros técnicos: coisa da central (as dele vêm em /me/offers).
        "open_offers": 0,
        "next_offer_expires_at": None,
        "accepted_offer": None,
        # Integração (2026-12-01): o prazo, o id externo, o acordo de atendimento e a solicitação
        # vinculada são da gestão.
        "deadline_at": None,
        "external_id": None,
        "service_agreement": None,
        "request_ticket": None,
    }
    for key, value in blank.items():
        setattr(detail, key, value)
    if detail.location is not None:
        detail.location = detail.location.model_copy(
            update={"document": None, "contact_name": None, "contact_phone": None}
        )
    # Colegas da visita: só o nome (sem e-mail).
    detail.helpers = [h.model_copy(update={"email": ""}) for h in detail.helpers]
    if detail.assignee is not None:
        detail.assignee = detail.assignee.model_copy(update={"email": ""})
    for expense in detail.expenses:
        expense.created_by = None
    return detail


def attachment_url(attachment_id: uuid.UUID, user: User) -> str:
    """Link assinado de download de um anexo (válido por pouco tempo, para quem pediu)."""
    token = create_download_token(str(attachment_id), str(user.id))
    return f"{settings.API_PREFIX}/attachments/{attachment_id}/download?token={token}"


# --------------------------------------------------------------------------- carga


async def get_ticket(db: AsyncSession, ticket_id: uuid.UUID) -> Ticket:
    ticket = await db.scalar(
        select(Ticket).where(Ticket.id == ticket_id).execution_options(populate_existing=True)
    )
    if ticket is None:
        raise NotFound("OS não encontrada")
    return ticket


async def get_visible_ticket(db: AsyncSession, user: User, ticket_id: uuid.UUID) -> Ticket:
    """A OS, se a pessoa a vê. Gestão fora da fila: 403 QUEUE_FORBIDDEN (a web mostra "OS de
    outra fila"); técnico e cliente: 404, como se não existisse."""
    ticket = await get_ticket(db, ticket_id)
    if not can_view(user, ticket):
        if user.can_manage_tickets:
            raise AccessDenied(QUEUE_FORBIDDEN, code="QUEUE_FORBIDDEN")
        raise NotFound("OS não encontrada")
    return ticket


async def lookup(db: AsyncSession, user: User, number: int) -> dict[str, Any]:
    """OS pelo número (o link /chamados/{nº}): {id, code}. Não existe: 404; existe mas é de
    outra fila: 403 QUEUE_FORBIDDEN. Técnico e cliente: 404."""
    if not user.can_manage_tickets:
        raise NotFound("OS não encontrada")
    found = await db.scalar(select(Ticket.id).where(Ticket.number == number))
    if found is None:
        raise NotFound("OS não encontrada")
    vis = visibility_clause(user)
    if vis is not None:
        seen = await db.scalar(select(Ticket.id).where(Ticket.id == found, vis))
        if seen is None:
            raise AccessDenied(QUEUE_FORBIDDEN, code="QUEUE_FORBIDDEN")
    return {"id": found, "code": format_ticket_code(number)}


def check_version(ticket: Ticket, expected: int | None) -> None:
    if expected is not None and expected != ticket.version:
        raise VersionConflict(ticket.version)


# --------------------------------------------------------------------------- utilitários


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    # Data sem hora (o "Prazo" da OS, deadline_at): AAAA-MM-DD no histórico.
    if isinstance(value, date):
        return value.isoformat()
    return value


def record_event(
    db: AsyncSession,
    ticket: Ticket,
    actor: User | None,
    event_type: TicketEventType,
    *,
    from_value: str | None = None,
    to_value: str | None = None,
    note: str | None = None,
    data: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> None:
    db.add(
        TicketEvent(
            ticket_id=ticket.id,
            actor_id=actor.id if actor else None,
            event_type=event_type,
            from_value=from_value,
            to_value=to_value,
            note=(note or "").strip() or None,
            data=data or None,
            created_at=now or utcnow(),
        )
    )


async def _touch(db: AsyncSession, ticket: Ticket, now: datetime) -> None:
    """Marca atividade na OS (para ordenação e sync) sem incrementar a versão."""
    await db.execute(
        update(Ticket)
        .where(Ticket.id == ticket.id)
        .values(updated_at=now)
        .execution_options(synchronize_session=False)
    )


async def _resolve_refs(
    db: AsyncSession,
    *,
    customer_id: uuid.UUID | None,
    location_id: uuid.UUID | None,
    asset_id: uuid.UUID | None,
    category_id: uuid.UUID | None,
    team_id: uuid.UUID | None,
) -> dict[str, Any]:
    """Valida e completa as referências (cliente/local inferidos do ativo)."""
    if asset_id is not None:
        asset = await db.get(Asset, asset_id)
        if asset is None:
            raise WorkflowError("Ativo não encontrado")
        customer_id = customer_id or asset.customer_id
        location_id = location_id or asset.location_id
        if asset.customer_id != customer_id:
            raise WorkflowError("O ativo não pertence ao cliente informado")
    if location_id is not None:
        location = await db.get(Location, location_id)
        if location is None:
            raise WorkflowError("Local não encontrado")
        customer_id = customer_id or location.customer_id
        if location.customer_id != customer_id:
            raise WorkflowError("O local não pertence ao cliente informado")
    if customer_id is not None and await db.get(Customer, customer_id) is None:
        raise WorkflowError("Cliente não encontrado")
    category = None
    if category_id is not None:
        category = await db.get(Category, category_id)
        if category is None:
            raise WorkflowError("Categoria não encontrada")
    if team_id is not None and await db.get(Team, team_id) is None:
        raise WorkflowError("Grupo não encontrado")
    return {
        "customer_id": customer_id,
        "location_id": location_id,
        "asset_id": asset_id,
        "category": category,
        "team_id": team_id,
    }


async def _resolve_violation_reason(
    db: AsyncSession, reason_id: uuid.UUID, scope: ViolationScope
) -> ViolationReason:
    reason = await db.get(ViolationReason, reason_id)
    if reason is None or not reason.is_active:
        raise WorkflowError("Motivo de violação não encontrado ou inativo")
    if reason.applies_to not in (scope, ViolationScope.BOTH):
        clock = "resposta" if scope == ViolationScope.RESPONSE else "solução"
        raise WorkflowError(f"O motivo '{reason.name}' não se aplica ao prazo de {clock}")
    return reason


async def _apply_violation(
    db: AsyncSession,
    ticket: Ticket,
    *,
    response_reason_id: uuid.UUID | None,
    resolution_reason_id: uuid.UUID | None,
    note: str | None,
) -> dict[str, list[Any]]:
    """Grava os motivos informados (valida o relógio) e devolve o que mudou."""
    changes: dict[str, list[Any]] = {}
    if response_reason_id is not None:
        await _resolve_violation_reason(db, response_reason_id, ViolationScope.RESPONSE)
        if ticket.response_violation_reason_id != response_reason_id:
            changes["response_violation_reason_id"] = [
                _jsonable(ticket.response_violation_reason_id),
                str(response_reason_id),
            ]
            ticket.response_violation_reason_id = response_reason_id
    if resolution_reason_id is not None:
        await _resolve_violation_reason(db, resolution_reason_id, ViolationScope.RESOLUTION)
        if ticket.resolution_violation_reason_id != resolution_reason_id:
            changes["resolution_violation_reason_id"] = [
                _jsonable(ticket.resolution_violation_reason_id),
                str(resolution_reason_id),
            ]
            ticket.resolution_violation_reason_id = resolution_reason_id
    if note is not None and (note.strip() or None) != ticket.violation_note:
        changes["violation_note"] = [ticket.violation_note, note.strip() or None]
        ticket.violation_note = note.strip() or None
    return changes


async def _resolve_service_type(
    db: AsyncSession, service_type_id: uuid.UUID, customer_id: uuid.UUID | None
) -> ServiceType:
    service_type = await db.get(ServiceType, service_type_id)
    if service_type is None or not service_type.is_active:
        raise WorkflowError("Tipo de serviço não encontrado ou inativo")
    if (
        service_type.customer_id is not None
        and customer_id is not None
        and service_type.customer_id != customer_id
    ):
        raise WorkflowError("Este tipo de serviço é do catálogo de outro cliente")
    return service_type


def _default_end(
    start: datetime | None, end: datetime | None, estimated_minutes: int | None
) -> datetime | None:
    """Sem fim informado, a visita dura o estimado pelo tipo de serviço."""
    if start is not None and end is None and estimated_minutes:
        return start + timedelta(minutes=estimated_minutes)
    return end


def _check_schedule(start: datetime | None, end: datetime | None) -> None:
    if start is not None and end is not None and end <= start:
        raise WorkflowError("O fim da visita deve ser depois do início")


# --------------------------------------------------------------------------- status


async def _change_status(
    db: AsyncSession,
    ticket: Ticket,
    to: TicketStatus,
    actor: User | None,
    *,
    now: datetime,
    note: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Aplica a mudança de status com efeitos de SLA e datas. Não valida permissão. Depois da
    mudança, as atividades da OS acompanham (services/ticket_activities.py, R2)."""
    from_status = ticket.status
    if to in SLA_PAUSED_STATUSES and from_status not in SLA_PAUSED_STATUSES:
        sla.pause(ticket, now)
    elif from_status in SLA_PAUSED_STATUSES and to not in SLA_PAUSED_STATUSES:
        sla.resume(ticket, now)

    # Duração real: soma os trechos em "Em atendimento" (o técnico não digita nada).
    if from_status == S.IN_PROGRESS and ticket.work_started_at is not None:
        ticket.work_seconds = durations.actual_seconds(
            ticket.work_seconds, ticket.work_started_at, now
        )
        ticket.work_started_at = None
    if to == S.IN_PROGRESS:
        ticket.work_started_at = now

    if (
        ticket.first_response_at is None
        and actor is not None
        and actor.is_staff
        and from_status in UNTOUCHED_STATUSES
        and to != S.CANCELLED
    ):
        ticket.first_response_at = now

    if to == S.RESOLVED:
        ticket.resolved_at = now
        client_report.assign_link(ticket, now)
    elif to == S.CLOSED:
        # Sem assign_link: fechar só vem de resolvida, que já ganhou o link; sem link aqui é
        # porque a gestão desativou, e o fechamento (inclusive o automático) não desfaz isso.
        ticket.closed_at = now
    elif to == S.CANCELLED:
        ticket.cancelled_at = now
    elif to == S.REOPENED:
        # Vale para a solução recusada e para a central reabrindo uma OS fechada ou cancelada.
        ticket.reopen_count = (ticket.reopen_count or 0) + 1
        ticket.resolved_at = None
        ticket.closed_at = None
        ticket.cancelled_at = None
        # O veredito do Field Control (prazo de solução cumprido na visita) era do atendimento que
        # terminou: reaberta, vale o prazo original, como nas outras OS (se já venceu, estourada).
        ticket.resolution_sla_met_at = None
        # A assinatura também era daquele atendimento: o técnico volta a mexer nos formulários e,
        # com assinatura exigida, a nova conclusão pede outra. O anexo e o evento da assinatura
        # antiga ficam no histórico.
        ticket.signed_at = None
        ticket.signer_name = None
        ticket.signer_role = None
        ticket.signature_attachment_id = None

    ticket.status = to
    payload = {"from": from_status.value, "to": to.value, **(data or {})}
    event_data = data
    if to == S.REOPENED and from_status in (S.RESOLVED, S.CLOSED) and ticket.assignee_id:
        # O técnico da conclusão reaberta: o retorno conta no elo dele, mesmo que a OS troque de
        # técnico depois (services/technician_levels.py). Só no histórico, não no tempo real.
        event_data = {**(data or {}), "technician_id": str(ticket.assignee_id)}
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.STATUS_CHANGED,
        from_value=from_status.value,
        to_value=to.value,
        note=note,
        data=event_data,
        now=now,
    )
    queue_event(db, "status_changed", ticket, actor, payload)
    await ticket_activities.on_status(db, ticket, from_status, to, actor, now=now, data=data)


# Usado também pelo portal do cliente (cancelamento pelo próprio cliente). Assíncrono: await.
change_status = _change_status


# --------------------------------------------------------------------------- ofertas de OS
# Os ganchos da OS nas ofertas (services/offers.py) ficam aqui, só com o modelo: o serviço de
# ofertas usa este módulo (atribuição, histórico) e este não importa aquele.

# O que o histórico diz quando a oferta fecha sem a resposta do técnico.
OFFER_CLOSED_NOTES: dict[OfferCancelReason, str] = {
    OfferCancelReason.CENTRAL: "Cancelada pela central",
    OfferCancelReason.TAKEN: "Outro técnico aceitou a OS",
    OfferCancelReason.ASSIGNED: "A central definiu o técnico da OS",
    OfferCancelReason.TICKET_CLOSED: "A OS foi encerrada",
}
# O técnico da oferta entrou na visita (outros técnicos da OS): motivo "assigned".
OFFER_HELPER_NOTE = "A central incluiu o técnico na visita"
# O técnico ficou sem acesso ao app (desativado ou fora do papel de técnico): motivo "central".
OFFER_NO_ACCESS_NOTE = "Técnico sem acesso ao app"
# A OS saiu do ar: as ofertas pendentes fecham (motivo "ticket_closed").
_OFFER_CLOSING_STATUS = {
    S.RESOLVED: "OS resolvida",
    S.CLOSED: "OS fechada",
    S.CANCELLED: "OS cancelada",
}


def offer_live_clause(now: datetime) -> ColumnElement[bool]:
    """Oferta pendente e no prazo. A vencida continua gravada como pendente (estado efetivo
    "expired", sem rotina) e não conta como em aberto."""
    return and_(
        TicketOffer.status == OfferStatus.PENDING,
        or_(TicketOffer.expires_at.is_(None), TicketOffer.expires_at > now),
    )


class OffersSummary(NamedTuple):
    """As ofertas da OS no detalhe da gestão (offers_summary)."""

    open_offers: int
    next_offer_expires_at: datetime | None
    # A oferta aceita pelo responsável atual: quando aceitou e quando abriu o escopo.
    accepted_at: datetime | None
    scope_read_at: datetime | None


async def offers_summary(
    db: AsyncSession, ticket: Ticket, now: datetime | None = None
) -> OffersSummary:
    """As ofertas da OS para toda a gestão (os valores ficam com Pagamentos), numa consulta só: as
    que esperam resposta (o contador do detalhe e o prazo mais próximo entre elas, null se nenhuma
    tem prazo: sem rotina de vencimento, a web relê a OS nesse horário) e a aceita pelo responsável
    atual (a mais recente, se ele aceitou mais de uma vez), sem valor."""
    live = offer_live_clause(now or utcnow())
    mine = (
        and_(
            TicketOffer.status == OfferStatus.ACCEPTED,
            TicketOffer.technician_id == ticket.assignee_id,
        )
        if ticket.assignee_id is not None
        else false()
    )
    count, next_expiry, accepted_at, read_at = (
        await db.execute(
            select(
                func.count().filter(live),
                func.min(TicketOffer.expires_at).filter(live),
                func.max(TicketOffer.responded_at).filter(mine),
                # A hora da leitura da mesma oferta (a do aceite mais recente).
                func.array_agg(
                    aggregate_order_by(
                        TicketOffer.scope_read_at, TicketOffer.responded_at.desc().nulls_last()
                    )
                ).filter(mine),
            ).where(TicketOffer.ticket_id == ticket.id)
        )
    ).one()
    return OffersSummary(count or 0, next_expiry, accepted_at, read_at[0] if read_at else None)


def queue_offer_events(
    db: AsyncSession,
    ticket: Ticket,
    actor: User | None,
    action: str,
    technician_ids: Sequence[uuid.UUID],
    *,
    technician_name: str | None = None,
    reason: str | None = None,
    sender_id: uuid.UUID | None = None,
) -> None:
    """Tempo real da oferta. A gestão recebe ticket.updated com `fields: ["offers"]` e o que
    aconteceu (sem o valor, que é de Pagamentos); os técnicos da oferta, que ainda não estão na OS,
    recebem ticket.offer só para eles (o app sincroniza e busca as ofertas).

    `sender_id`: quem mandou a oferta, no aceite e na recusa (a web avisa também essa pessoa,
    mesmo sem ser o analista da OS)."""
    offer = {
        "action": action,
        "technician_name": technician_name,
        "reason": reason,
        "sender_id": _jsonable(sender_id),
    }
    queue_event(
        db,
        "updated",
        ticket,
        actor,
        {"fields": ["offers"], "offer": offer},
        internal=True,
        managers_only=True,
    )
    if technician_ids:
        queue_event(db, "offer", ticket, actor, {"action": action}, user_ids=list(technician_ids))


def cancel_offers(
    db: AsyncSession,
    ticket: Ticket,
    offers: Sequence[TicketOffer],
    actor: User | None,
    *,
    reason: OfferCancelReason,
    now: datetime,
    note: str | None = None,
) -> None:
    """Fecha como canceladas as ofertas pendentes dadas (travadas por quem chama): um evento
    offer_cancelled para todas, com os técnicos e os valores, e o aviso à gestão e a eles."""
    if not offers:
        return
    for offer in offers:
        offer.status = OfferStatus.CANCELLED
        offer.cancel_reason = reason
        offer.updated_at = now
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.OFFER_CANCELLED,
        to_value=reason.value,
        note=note or OFFER_CLOSED_NOTES.get(reason),
        data={
            "reason": reason.value,
            "offers": [
                {
                    "id": str(offer.id),
                    "technician_id": str(offer.technician_id),
                    "technician": offer.technician.name,
                    "amount": payouts_svc.money_text(offer.amount),
                }
                for offer in offers
            ],
        },
        now=now,
    )
    queue_offer_events(
        db,
        ticket,
        actor,
        "cancelled",
        [offer.technician_id for offer in offers],
        technician_name=offers[0].technician.name if len(offers) == 1 else None,
        reason=reason.value,
    )


async def close_pending_offers(
    db: AsyncSession,
    ticket: Ticket,
    actor: User | None,
    *,
    reason: OfferCancelReason,
    now: datetime,
    note: str | None = None,
    technician_ids: Sequence[uuid.UUID] | None = None,
) -> list[TicketOffer]:
    """Ganchos: definir o técnico (`_assign`) e cancelar, resolver ou fechar a OS fecham as
    ofertas pendentes no prazo (as vencidas ficam "expired"); com `technician_ids`, só as desses
    técnicos (quem entrou na visita). Trava a OS antes das ofertas, na mesma ordem do aceite, para
    não haver impasse com um técnico aceitando agora."""
    if technician_ids is not None and not technician_ids:
        return []
    await db.execute(select(Ticket.id).where(Ticket.id == ticket.id).with_for_update())
    stmt = select(TicketOffer).where(TicketOffer.ticket_id == ticket.id, offer_live_clause(now))
    if technician_ids is not None:
        stmt = stmt.where(TicketOffer.technician_id.in_(list(technician_ids)))
    offers = list(
        await db.scalars(
            stmt.order_by(TicketOffer.created_at)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if offers:
        cancel_offers(db, ticket, offers, actor, reason=reason, now=now, note=note)
        await db.flush()
    return offers


async def close_technician_offers(
    db: AsyncSession,
    technician_id: uuid.UUID,
    actor: User | None,
    *,
    now: datetime | None = None,
    note: str | None = None,
) -> int:
    """O técnico ficou sem acesso ao app (desativado em Técnicos ou em Usuários, ou fora do papel
    de técnico) ou saiu de Ativo na operação (`note` diz qual: o padrão é OFFER_NO_ACCESS_NOTE):
    ninguém responde as ofertas dele, que fecham como canceladas pela central (e reativar não as
    traz de volta). Trava as OS, em ordem de id, antes das ofertas: a ordem do aceite. Os avisos
    saem no commit da rota (`commit_and_publish`). Devolve quantas fecharam.

    Chame antes de mexer no usuário: assim a linha dele trava depois das OS, como no aceite. O
    que já estiver pendente na sessão vai ao banco antes (a releitura das ofertas traz o técnico
    do banco e apagaria a mudança não gravada)."""
    now = now or utcnow()
    await db.flush()
    ticket_ids = list(
        await db.scalars(
            select(TicketOffer.ticket_id)
            .where(TicketOffer.technician_id == technician_id, offer_live_clause(now))
            .distinct()
        )
    )
    if not ticket_ids:
        return 0
    locked = list(
        await db.scalars(
            select(Ticket.id).where(Ticket.id.in_(ticket_ids)).order_by(Ticket.id).with_for_update()
        )
    )
    # Relidas com as OS travadas: a aceita ou recusada enquanto esperava a trava não fecha.
    offers = list(
        await db.scalars(
            select(TicketOffer)
            .where(
                TicketOffer.technician_id == technician_id,
                TicketOffer.ticket_id.in_(locked),
                offer_live_clause(now),
            )
            .order_by(TicketOffer.ticket_id, TicketOffer.created_at)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if not offers:
        return 0
    closing_ids = {o.ticket_id for o in offers}
    tickets = {t.id: t for t in await db.scalars(select(Ticket).where(Ticket.id.in_(closing_ids)))}
    by_ticket: dict[uuid.UUID, list[TicketOffer]] = {}
    for offer in offers:
        by_ticket.setdefault(offer.ticket_id, []).append(offer)
    for ticket_id, closing in by_ticket.items():
        cancel_offers(
            db,
            tickets[ticket_id],
            closing,
            actor,
            reason=OfferCancelReason.CENTRAL,
            now=now,
            note=note or OFFER_NO_ACCESS_NOTE,
        )
    await db.flush()
    return len(offers)


async def close_offers_on_status(
    db: AsyncSession, ticket: Ticket, actor: User | None, *, now: datetime
) -> None:
    """Depois da mudança de status: OS cancelada, resolvida ou fechada não recebe mais aceite."""
    note = _OFFER_CLOSING_STATUS.get(ticket.status)
    if note is not None:
        await close_pending_offers(
            db, ticket, actor, reason=OfferCancelReason.TICKET_CLOSED, now=now, note=note
        )


ASSIGNEE_INVALID = "Responsável inválido"
HELPER_INVALID = "Técnico auxiliar inválido"


def _ensure_access(user: User, invalid: str) -> None:
    """Quem entra na OS precisa do acesso ao app: o técnico sem ele, 422 "{nome} está sem acesso ao
    app: libere o acesso em Técnicos" (a frase das ofertas); outro usuário desativado, `invalid`."""
    if user.is_active:
        return
    if user.role == UserRole.TECHNICIAN:
        raise WorkflowError(technician_status.NO_ACCESS_TO_ENTER.format(name=user.name))
    raise WorkflowError(invalid)


def _ensure_enters(user: User, invalid: str) -> None:
    """Quem entra como responsável: o acesso ao app (_ensure_access) e a situação Ativo
    (technician_status.ensure_can_receive), nessa ordem (a de receive_block)."""
    _ensure_access(user, invalid)
    technician_status.ensure_can_receive(user)


async def _assign(
    db: AsyncSession,
    ticket: Ticket,
    assignee_id: uuid.UUID | None,
    team_id: uuid.UUID | None,
    actor: User,
    *,
    now: datetime,
    note: str | None = None,
    status_note: str | None = None,
    via: str | None = None,
) -> None:
    """`status_note`: a nota da mudança para "Atribuído" que a atribuição faz numa OS nova,
    em triagem ou reaberta (a do menu de situação, quando é ele que pede "Atribuído").

    `via`: como o técnico entrou na OS, gravado no evento (ex.: "offer", aceitou a oferta).
    Definir o técnico fecha as ofertas pendentes da OS (o aceite fecha as outras antes, como
    "outro técnico aceitou"). O técnico que entra precisa do acesso ao app e de estar Ativo na
    operação (_ensure_enters); salvar a OS com o mesmo responsável não confere de novo (a
    central cortou o acesso ao bloquear: a OS continua com ele), e a indisponibilidade não trava
    (a web avisa).

    OS resolvida ou fechada: trocar o técnico é corrigir quem atendeu, não entregar a OS. O novo
    responsável só precisa ser da equipe (técnico de qualquer situação e acesso, ou da gestão), o
    evento `assigned` leva `data.correction` e ninguém recebe push. A atividade concluída passa
    para ele (services/ticket_activities.py, R1)."""
    prev_id = ticket.assignee_id
    correction = ticket.status in ticket_activities.DONE_STATES
    assignee: User | None = None
    if assignee_id is not None:
        assignee = await db.get(User, assignee_id)
        if assignee is None or not assignee.is_staff:
            raise WorkflowError(ASSIGNEE_INVALID)
        if assignee_id != prev_id and not correction:
            _ensure_enters(assignee, ASSIGNEE_INVALID)

    team_changed = False
    if team_id is not None and team_id != ticket.team_id:
        if await db.get(Team, team_id) is None:
            raise WorkflowError("Grupo não encontrado")
        ticket.team_id = team_id
        team_changed = True
    elif assignee is not None and ticket.team_id is None and assignee.team_id is not None:
        ticket.team_id = assignee.team_id
        team_changed = True

    if prev_id == assignee_id and not team_changed:
        return

    prev_name = None
    if prev_id is not None:
        prev_user = await db.get(User, prev_id)
        prev_name = prev_user.name if prev_user else None

    ticket.assignee_id = assignee_id
    # Quem passa a responsável deixa de ser "outro técnico" da mesma visita.
    if assignee_id is not None and any(h.id == assignee_id for h in ticket.helpers):
        ticket.helpers = [h for h in ticket.helpers if h.id != assignee_id]
    if prev_id != assignee_id:
        await ticket_activities.on_assignee(db, ticket, prev_id, assignee_id, actor, now=now)
    data: dict[str, Any] = {
        "from_name": prev_name,
        "to_name": assignee.name if assignee else None,
        "team_id": _jsonable(ticket.team_id),
    }
    if via is not None:
        data["via"] = via
    if correction:
        # Corrigir quem atendeu (a OS já foi concluída): sem push de "Nova OS atribuída".
        data["correction"] = True
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.ASSIGNED,
        from_value=_jsonable(prev_id),
        to_value=_jsonable(assignee_id),
        note=note,
        data=data,
        now=now,
    )
    queue_event(db, "assigned", ticket, actor, data, previous_assignee_id=prev_id)
    if assignee_id is not None and prev_id != assignee_id:
        await close_pending_offers(db, ticket, actor, reason=OfferCancelReason.ASSIGNED, now=now)
    # Técnico parceiro recebe por chamado: o valor não pago acompanha o novo responsável (ou
    # entra o padrão do tipo de serviço).
    if prev_id != assignee_id:
        await payouts_svc.on_assignee_changed(db, ticket, prev_id, assignee_id, actor)

    if assignee_id is None:
        if ticket.status in FIELD_ACTIVE:
            await _change_status(db, ticket, S.NEW, actor, now=now, note="Responsável removido")
    elif ticket.status in (S.NEW, S.TRIAGE, S.REOPENED):
        await _change_status(db, ticket, S.ASSIGNED, actor, now=now, note=status_note)
    elif ticket.status in (S.EN_ROUTE, S.IN_PROGRESS) and prev_id not in (None, assignee_id):
        await _change_status(db, ticket, S.ASSIGNED, actor, now=now, note="Troca de responsável")


OWNER_INVALID = "Escolha um analista ou gestor"


async def _owner_user(db: AsyncSession, owner_id: uuid.UUID) -> User:
    owner = await db.get(User, owner_id)
    if owner is None or not owner.is_active or not owner.can_manage_tickets:
        raise WorkflowError(OWNER_INVALID)
    return owner


async def _set_owner(
    db: AsyncSession,
    ticket: Ticket,
    owner_id: uuid.UUID | None,
    actor: User,
    *,
    now: datetime,
    note: str | None = None,
) -> bool:
    """Troca o analista responsável (a fila em que a OS aparece). Não mexe no técnico."""
    if ticket.owner_id == owner_id:
        return False
    owner = await _owner_user(db, owner_id) if owner_id is not None else None
    prev_id = ticket.owner_id
    prev = await db.get(User, prev_id) if prev_id is not None else None
    ticket.owner_id = owner_id
    # Com os ids (a web compara por id, não por nome) e o responsável carregado: o evento de
    # tempo real decide se a OS ficou "sem analista" sem ir ao banco.
    ticket.owner = owner
    data = {
        "from_name": prev.name if prev else None,
        "to_name": owner.name if owner else None,
        "from_id": _jsonable(prev_id),
        "to_id": _jsonable(owner_id),
    }
    if note is None:
        if owner is not None and owner.id == actor.id:
            note = (
                f"{actor.name} puxou a OS de {prev.name}"
                if prev
                else f"{actor.name} puxou a OS para a própria fila"
            )
        elif owner is not None:
            note = f"OS passada para a fila de {owner.name}"
        else:
            note = "OS tirada da fila do analista"
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.OWNER_CHANGED,
        from_value=_jsonable(prev_id),
        to_value=_jsonable(owner_id),
        note=note,
        data=data,
        now=now,
    )
    queue_event(
        db,
        "updated",
        ticket,
        actor,
        {"fields": ["owner_id"], **data},
        internal=True,
        previous_owner_id=prev_id,
    )
    return True


def _clean_tags(tags: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Etiquetas da OS (ex.: "Adicional Noturno"): sem repetição nem vazias, até 20."""
    return tag_rules.merged([], tags or [])


async def _rebase_tags(
    db: AsyncSession, ticket: Ticket, wanted: list[dict[str, Any]], base: list[str]
) -> list[dict[str, Any]]:
    """A edição de etiquetas do editor como diferença sobre as etiquetas de agora.

    O editor manda a lista inteira e os nomes que carregou (`base`). O que o analista incluiu
    entra, o que ele tirou sai, e o que mudou nesse meio-tempo sem mexer na versão da OS (custo
    extra lançado, técnico pago, etiquetas em lote) fica: a que entrou continua e a que saiu não
    volta. A linha fica travada até gravar, como em `change_tags`.
    """
    row = await db.scalar(select(Ticket.tags).where(Ticket.id == ticket.id).with_for_update())
    current: list[dict[str, Any]] = list(row or [])
    # O histórico compara com as etiquetas de agora, não com as que a sessão carregou.
    set_committed_value(ticket, "tags", current)
    key = tag_rules.tag_key
    base_keys = {key(name) for name in base} - {""}
    current_keys = {key(tag.get("name")) for tag in current}
    wanted_keys = {key(tag.get("name")) for tag in wanted}
    removed = base_keys - wanted_keys
    kept = [
        tag
        for tag in wanted
        if key(tag.get("name")) not in base_keys or key(tag.get("name")) in current_keys
    ]
    others = [
        tag
        for tag in current
        if key(tag.get("name")) not in wanted_keys and key(tag.get("name")) not in removed
    ]
    return _clean_tags(kept + others)


def _clean_text(value: str | None, *, single_line: bool = False) -> str | None:
    """Texto livre opcional: sem espaços nas pontas; vazio vira null."""
    if value is None:
        return None
    text = " ".join(value.split()) if single_line else value.strip()
    return text or None


async def _helper_users(
    db: AsyncSession,
    ids: list[uuid.UUID],
    assignee_id: uuid.UUID | None,
    actor: User,
    *,
    kept: Collection[uuid.UUID] = (),
) -> list[User]:
    """Outros técnicos da visita: da equipe, sem repetir o responsável. Quem entra precisa do
    acesso ao app (_ensure_access); quem já está na visita (`kept`) fica mesmo sem ele (a central
    cortou o acesso ao bloquear: a OS continua com ele). A situação na operação quem chama confere,
    também só de quem entra."""
    wanted = [i for i in dict.fromkeys(ids) if i != assignee_id]
    if not wanted:
        return []
    if not actor.can_manage_tickets:
        raise PermissionDenied("Só a gestão escolhe os outros técnicos da OS")
    found = {u.id: u for u in await db.scalars(select(User).where(User.id.in_(wanted)))}
    for user_id in wanted:
        user = found.get(user_id)
        if user is None or not user.is_staff:
            raise WorkflowError(HELPER_INVALID)
        if user_id not in kept:
            _ensure_access(user, HELPER_INVALID)
    return [found[i] for i in wanted]


async def _check_assignee_not_added(
    db: AsyncSession, ticket: Ticket, added_ids: set[uuid.UUID]
) -> None:
    """Com a OS travada: quem entra na visita não pode ter virado o responsável depois que a OS
    foi lida (aceitou a oferta enquanto a central salvava). Mudar só os outros técnicos não muda
    a versão da OS, então nada mais pegaria: ele ficaria nos dois papéis. 409, como na versão.

    Compara com o responsável que esta sessão leu ou gravou por último, não com a mudança ainda
    não gravada do mesmo salvamento (trocar o responsável e pôr o antigo na visita vale)."""
    history = sa_inspect(ticket).attrs.assignee_id.history
    read = next(iter(history.deleted or history.unchanged or ()), None)
    now_id, version = (
        await db.execute(select(Ticket.assignee_id, Ticket.version).where(Ticket.id == ticket.id))
    ).one()
    if now_id is not None and now_id != read and now_id in added_ids:
        raise VersionConflict(version)


async def _set_helpers(
    db: AsyncSession, ticket: Ticket, ids: list[uuid.UUID], actor: User, *, allow: bool
) -> bool:
    before = {h.id: h for h in ticket.helpers}
    # A web manda a lista inteira: quem já estava na visita não é conferido de novo.
    users = await _helper_users(db, ids, ticket.assignee_id, actor, kept=before.keys())
    after = {u.id: u for u in users}
    added = [u for user_id, u in after.items() if user_id not in before]
    removed = [h for user_id, h in before.items() if user_id not in after]
    if not added and not removed:
        return False
    # Quem entra precisa estar Ativo na operação; quem já estava na visita fica.
    for user in added:
        technician_status.ensure_can_receive(user)
    if added:
        # Quem entra na visita precisa estar livre no horário (como o responsável).
        await schedule.check_slot(
            db,
            actor,
            assignee_id=None,
            start=ticket.scheduled_start,
            end=ticket.scheduled_end,
            estimated_minutes=ticket.estimated_minutes,
            status=ticket.status,
            exclude_id=ticket.id,
            allow=allow,
            helper_ids=[u.id for u in added],
        )
    ticket.helpers = users
    if removed:
        await payouts_svc.on_helpers_removed(db, ticket, [h.id for h in removed])
    now = utcnow()
    if added:
        # Quem entra na visita não responde mais a oferta desta OS (aceitar o tiraria da visita
        # para ser o responsável): fecha como "assigned", com a OS travada antes das ofertas.
        await close_pending_offers(
            db,
            ticket,
            actor,
            reason=OfferCancelReason.ASSIGNED,
            now=now,
            note=OFFER_HELPER_NOTE,
            technician_ids=[u.id for u in added],
        )
        await _check_assignee_not_added(db, ticket, {u.id for u in added})
    data = {"added": [u.name for u in added], "removed": [h.name for h in removed]}
    # Os ids ficam no histórico: o sync do app avisa quem saiu (revoked_ticket_ids).
    ids = {"added_ids": [str(u.id) for u in added], "removed_ids": [str(h.id) for h in removed]}
    record_event(db, ticket, actor, TicketEventType.HELPERS_CHANGED, data={**data, **ids}, now=now)
    await _touch(db, ticket, now)
    queue_event(
        db,
        "helpers_changed",
        ticket,
        actor,
        {**data, "added_ids": ids["added_ids"]},
        previous_helper_ids=[h.id for h in removed],
    )
    # Os auxiliares da atividade em aberto acompanham (R5).
    await ticket_activities.on_helpers(db, ticket, now=now)
    return True


# --------------------------------------------------------------------------- casos de uso


TITLE_TOO_SHORT = "O título precisa de pelo menos 3 caracteres"


async def create_ticket(db: AsyncSession, data: TicketCreate, actor: User) -> Ticket:
    now = utcnow()
    is_requester = actor.role == UserRole.REQUESTER
    # Só espaços (ou quase) passava no tamanho mínimo e a OS nascia sem título.
    title = data.title.strip()
    if len(title) < 3:
        raise WorkflowError(TITLE_TOO_SHORT)
    refs = await _resolve_refs(
        db,
        customer_id=data.customer_id,
        location_id=data.location_id,
        asset_id=data.asset_id,
        category_id=data.category_id,
        team_id=None if is_requester else data.team_id,
    )
    category: Category | None = refs["category"]
    customer_id = refs["customer_id"]
    service_type: ServiceType | None = None
    if data.service_type_id is not None and not is_requester:
        service_type = await _resolve_service_type(db, data.service_type_id, customer_id)
        customer_id = customer_id or service_type.customer_id
        if category is None:
            category = service_type.category
    estimated_minutes = data.estimated_minutes if not is_requester else None
    if estimated_minutes is None and service_type is not None:
        estimated_minutes = service_type.estimated_minutes

    team_id = refs["team_id"]
    if team_id is None and category is not None:
        team_id = category.default_team_id

    priority = (
        data.priority
        if data.priority is not None and not is_requester
        else compute_priority(data.impact, data.urgency)
    )

    requester_id = actor.id if is_requester else data.requester_id
    requester_name = data.requester_name
    if requester_id is not None:
        requester = await db.get(User, requester_id)
        if requester is None:
            raise WorkflowError("Solicitante não encontrado")
        requester_name = requester_name or requester.name

    # Analista responsável: quem abre pela gestão assume a OS (vai para a fila dele), salvo
    # escolha de outro analista ou null explícito (fica sem analista, para alguém assumir).
    owner_id: uuid.UUID | None = None
    if actor.can_manage_tickets:
        if "owner_id" not in data.model_fields_set:
            owner_id = actor.id
        elif data.owner_id is not None:
            owner_id = (await _owner_user(db, data.owner_id)).id

    scheduled_start = None if is_requester else data.scheduled_start
    scheduled_end = None if is_requester else data.scheduled_end
    scheduled_end = _default_end(scheduled_start, scheduled_end, estimated_minutes)
    _check_schedule(scheduled_start, scheduled_end)
    helpers = await _helper_users(
        db, [] if is_requester else data.helper_ids, data.assignee_id, actor
    )
    # Todos entram agora: com acesso ao app (os auxiliares já conferidos) e Ativos na operação; o
    # responsável também (_assign confere de novo), antes de a OS ganhar número.
    for helper in helpers:
        technician_status.ensure_can_receive(helper)
    if data.assignee_id is not None and not is_requester:
        chosen = await db.get(User, data.assignee_id)
        if chosen is None or not chosen.is_staff:
            raise WorkflowError(ASSIGNEE_INVALID)
        _ensure_enters(chosen, ASSIGNEE_INVALID)
    # Antes de gravar: uma OS barrada por conflito não pode consumir número.
    await schedule.check_slot(
        db,
        actor,
        assignee_id=None if is_requester else data.assignee_id,
        start=scheduled_start,
        end=scheduled_end,
        estimated_minutes=estimated_minutes,
        status=S.NEW,
        exclude_id=None,
        allow=data.allow_conflict,
        helper_ids=[h.id for h in helpers],
    )
    # Formulários: a lista da Nova OS (mesmo vazia), validada antes de a OS ganhar número, mais os
    # ligados que ela não trouxe nem desmarcou (forms_left_out); sem lista (portal, API), os
    # ligados ao tipo de OS e à categoria.
    from app.services import forms as forms_svc  # forms usa este módulo: import tardio

    chosen_forms = await forms_svc.resolve_create_list(db, None if is_requester else data.forms)
    unchecked_forms = None if is_requester else data.forms_left_out
    linked_forms = await forms_svc.linked_templates(
        db,
        service_type_id=service_type.id if service_type else None,
        category_id=category.id if category else None,
    )

    rules = await field_rules.rules(db)
    project_id = await _check_project(db, data.project_id, actor)
    # Etiquetas: a lista que o analista mandou (mesmo vazia) ou as automáticas da abertura.
    if data.tags is not None and not is_requester:
        tags = _clean_tags([tag.model_dump() for tag in data.tags])
    else:
        tags = _clean_tags(await tag_rules.opening_tags(db, project=project_id is not None))

    ticket = Ticket(
        title=title,
        description=data.description,
        type=data.type,
        status=S.NEW,
        impact=data.impact,
        urgency=data.urgency,
        priority=priority,
        source=data.source,
        category_id=category.id if category else None,
        customer_id=customer_id,
        location_id=refs["location_id"],
        asset_id=refs["asset_id"],
        requester_id=requester_id,
        requester_name=requester_name,
        requester_contact=data.requester_contact,
        service_address=(data.service_address or "").strip() or None,
        client_reference=_clean_text(data.client_reference, single_line=True),
        visit_note=None if is_requester else _clean_text(data.visit_note),
        helpers=helpers,
        created_by_id=actor.id,
        owner_id=owner_id,
        team_id=team_id,
        project_id=project_id,
        tags=tags,
        scheduled_start=scheduled_start,
        scheduled_end=scheduled_end,
        service_type_id=service_type.id if service_type else None,
        estimated_minutes=estimated_minutes,
        work_seconds=0,
        sla_paused_seconds=0,
        reopen_count=0,
        # Formulário obrigatório que pede assinatura: a OS já nasce exigindo (sem versão nova).
        signature_required=forms_svc.opening_asks_signature(
            chosen_forms, linked_forms, unchecked_forms
        ),
        # "Prazo" da OS (opcional).
        deadline_at=data.deadline_at,
        created_at=now,
        updated_at=now,
    )
    response_min, resolution_min = await sla.get_policy_minutes(db, priority)
    sla.set_due_dates(
        ticket, base=now, response_minutes=response_min, resolution_minutes=resolution_min
    )
    await field_rules.recompute_arrival_due(db, ticket, rules)
    db.add(ticket)
    # Toda OS nasce com o link do relatório para o cliente (como no Field Control).
    client_report.assign_link(ticket, now)
    await db.flush()  # gera id e número

    created_data: dict[str, Any] = {"priority": priority.value, "source": data.source.value}
    if helpers:
        created_data["helpers"] = [h.name for h in helpers]
    # Os ligados que a Nova OS deixou de fora: não entram sozinhos depois (troca de tipo ou de
    # categoria antes da visita).
    forms_left_out = forms_svc.opening_left_out(chosen_forms, linked_forms, unchecked_forms)
    if forms_left_out:
        created_data["forms_left_out"] = forms_left_out
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.CREATED,
        to_value=S.NEW.value,
        data=created_data,
        now=now,
    )
    queue_event(db, "created", ticket, actor, {"title": ticket.title})
    if helpers:
        # Avisa (push) quem vai junto na visita.
        queue_event(
            db,
            "helpers_changed",
            ticket,
            actor,
            {
                "added": [h.name for h in helpers],
                "removed": [],
                "added_ids": [str(h.id) for h in helpers],
            },
        )
    forms_svc.attach_on_create(db, ticket, chosen_forms, linked_forms, actor, now, unchecked_forms)

    if data.assignee_id is not None and not is_requester:
        if not actor.can_manage_tickets and data.assignee_id != actor.id:
            raise PermissionDenied("Técnicos só podem atribuir a OS a si mesmos")
        await _assign(db, ticket, data.assignee_id, None, actor, now=now)
        # A agenda da abertura vai para a atividade, mesmo no passado (com o carimbo de agora).
        if ticket.scheduled_start is not None or ticket.scheduled_end is not None:
            await ticket_activities.on_schedule(db, ticket, actor, now=now)
    return ticket


async def update_ticket(
    db: AsyncSession, ticket: Ticket, data: TicketUpdate, actor: User
) -> Ticket:
    if not can_edit(actor, ticket):
        raise PermissionDenied("Você não pode editar esta OS")
    check_version(ticket, data.expected_version)
    # As atividades antes de mexer em qualquer coisa (o `now` da operação inteira).
    now = utcnow()
    await ticket_activities.prepare(db, ticket, now)
    fields = data.model_dump(exclude_unset=True, exclude={"expected_version", "allow_conflict"})
    # Analista responsável: evento próprio (a fila muda), validado antes de qualquer alteração.
    owner_change = "owner_id" in fields
    new_owner_id = fields.pop("owner_id", None)
    if owner_change:
        if not actor.can_manage_tickets:
            raise PermissionDenied("Só a gestão troca o analista responsável")
        if new_owner_id is not None:
            await _owner_user(db, new_owner_id)
    # Técnico responsável no mesmo salvamento da agenda: uma versão nova só, e o conflito de
    # horário é conferido com o técnico e a agenda finais (null tira o técnico).
    assignee_change = "assignee_id" in fields
    new_assignee_id = fields.pop("assignee_id", None)
    if assignee_change and not can_assign(actor, ticket):
        raise PermissionDenied("Somente analistas e supervisores atribuem OS")
    # Outros técnicos da visita: lista completa, com evento próprio (null = não mexe).
    new_helper_ids = fields.pop("helper_ids", None)
    if new_helper_ids is not None and not actor.can_manage_tickets:
        raise PermissionDenied("Só a gestão escolhe os outros técnicos da OS")
    if "title" in fields:
        fields["title"] = fields["title"].strip()
        if len(fields["title"]) < 3:
            raise WorkflowError(TITLE_TOO_SHORT)
    for key in ("client_reference", "visit_note"):
        if key in fields:
            fields[key] = _clean_text(fields[key], single_line=key == "client_reference")
    if "resolution_notes" in fields:
        fields["resolution_notes"] = (fields["resolution_notes"] or "").strip() or None
    tags_base = fields.pop("tags_base", None)
    if "tags" in fields:
        fields["tags"] = _clean_tags(fields["tags"])
        if tags_base is not None:
            fields["tags"] = await _rebase_tags(db, ticket, fields["tags"], tags_base)
    if "project_id" in fields:
        await _check_project(db, fields["project_id"], actor)
    if "signature_required" in fields:
        if not actor.can_manage_tickets:
            raise PermissionDenied("Só a gestão decide se a OS exige assinatura")
        if fields["signature_required"] is None:
            fields.pop("signature_required")

    category_sent = "category_id" in fields
    ref_keys = {"customer_id", "location_id", "asset_id", "category_id", "team_id"}
    if ref_keys & fields.keys():
        refs = await _resolve_refs(
            db,
            customer_id=fields.get("customer_id", ticket.customer_id),
            location_id=fields.get("location_id", ticket.location_id),
            asset_id=fields.get("asset_id", ticket.asset_id),
            category_id=fields.get("category_id", ticket.category_id),
            team_id=fields.get("team_id", ticket.team_id),
        )
        fields.update(
            customer_id=refs["customer_id"],
            location_id=refs["location_id"],
            asset_id=refs["asset_id"],
            category_id=refs["category"].id if refs["category"] else None,
            team_id=refs["team_id"],
        )

    if fields.get("service_type_id") is not None:
        service_type = await _resolve_service_type(
            db, fields["service_type_id"], fields.get("customer_id", ticket.customer_id)
        )
        # Trocar o tipo traz a estimativa dele, a menos que outra tenha sido informada.
        if "estimated_minutes" not in fields:
            fields["estimated_minutes"] = service_type.estimated_minutes
        # A categoria acompanha o tipo: vazia, ou a padrão do tipo anterior, passa a ser a padrão
        # do novo (vazia se ele não tem). A escolhida à mão fica, e a informada no corpo vence.
        if service_type.id != ticket.service_type_id and not category_sent:
            previous = (
                await db.get(ServiceType, ticket.service_type_id)
                if ticket.service_type_id
                else None
            )
            current = fields.get("category_id", ticket.category_id)
            if current is None or (previous is not None and current == previous.category_id):
                fields["category_id"] = service_type.category_id

    if ("impact" in fields or "urgency" in fields) and "priority" not in fields:
        fields["priority"] = compute_priority(
            fields.get("impact", ticket.impact), fields.get("urgency", ticket.urgency)
        )
    # Novo início sem fim: o fim vem da estimativa (não sobra o fim de um agendamento antigo);
    # sem início, a visita também fica sem fim.
    if (
        "scheduled_start" in fields
        and "scheduled_end" not in fields
        and fields["scheduled_start"] != ticket.scheduled_start
    ):
        fields["scheduled_end"] = _default_end(
            fields["scheduled_start"],
            None,
            fields.get("estimated_minutes", ticket.estimated_minutes),
        )
    _check_schedule(
        fields.get("scheduled_start", ticket.scheduled_start),
        fields.get("scheduled_end", ticket.scheduled_end),
    )

    changes: dict[str, list[Any]] = {}
    for key, value in fields.items():
        old = getattr(ticket, key)
        if old != value:
            changes[key] = [_jsonable(old), _jsonable(value)]
            setattr(ticket, key, value)
    if owner_change:
        await _set_owner(db, ticket, new_owner_id, actor, now=now)
    previous_assignee = ticket.assignee_id
    if assignee_change:
        await _assign(db, ticket, new_assignee_id, None, actor, now=now)
    # A agenda depois do técnico e antes dos auxiliares (a ordem do histórico): quem sai fica com
    # a agenda dele, a atividade nova pega a já gravada e os auxiliares novos caem nela.
    if changes.keys() & {"scheduled_start", "scheduled_end"}:
        await ticket_activities.on_schedule(db, ticket, actor, now=now)
    if new_helper_ids is not None:
        await _set_helpers(db, ticket, new_helper_ids, actor, allow=data.allow_conflict)

    if "priority" in changes and ticket.resolved_at is None:
        response_min, resolution_min = await sla.get_policy_minutes(db, ticket.priority)
        sla.set_due_dates(
            ticket,
            base=ticket.created_at,
            response_minutes=response_min,
            resolution_minutes=resolution_min,
        )
    # Antes da chegada, o prazo segue a cidade (capital ou interior) e a visita combinada.
    if changes.keys() & {"location_id", "scheduled_start"} and ticket.arrived_at is None:
        await field_rules.recompute_arrival_due(db, ticket, await field_rules.rules(db))
    # "Agendado" sem data não existe: a agenda saiu, a OS volta para "Atribuído".
    if ticket.status == S.SCHEDULED and ticket.scheduled_start is None:
        await _change_status(db, ticket, S.ASSIGNED, actor, now=now, note="Agenda removida")
    # Antes da visita, trocar o tipo ou a categoria traz os formulários ligados ao novo e tira os
    # que entraram sozinhos e não casam mais (ninguém começou). Depois da chegada, nada muda.
    forms_changed = await _reconcile_forms(db, ticket, changes, fields, now=now)

    agenda = {"scheduled_start", "scheduled_end", "estimated_minutes"}
    if changes.keys() & agenda or ticket.assignee_id != previous_assignee:
        await schedule.ensure_no_conflict(db, ticket, actor, data.allow_conflict)
    if changes:
        record_event(db, ticket, actor, TicketEventType.UPDATED, data={"changes": changes}, now=now)
        updated = sorted(changes) + (["forms"] if forms_changed else [])
        queue_event(db, "updated", ticket, actor, {"fields": updated})
    return ticket


# Motivo no histórico do formulário que saiu sozinho na edição da OS.
FORMS_LEFT_WITH = {
    frozenset({"service_type_id"}): "Saiu com a troca do tipo de OS",
    frozenset({"category_id"}): "Saiu com a troca da categoria",
    frozenset({"service_type_id", "category_id"}): "Saiu com a troca do tipo de OS e da categoria",
}


async def _reconcile_forms(
    db: AsyncSession,
    ticket: Ticket,
    changes: dict[str, list[Any]],
    fields: dict[str, Any],
    *,
    now: datetime,
) -> bool:
    """Os formulários da OS depois de trocar o tipo ou a categoria (services/forms.py,
    `reconcile_ticket`). A exigência de assinatura que muda junto entra em `changes`; a informada
    no mesmo salvamento vence. Devolve se algum formulário entrou ou saiu."""
    changed = frozenset(changes.keys() & {"service_type_id", "category_id"})
    if not changed:
        return False
    from app.services import forms as forms_svc  # forms usa este módulo: import tardio

    signature_before = ticket.signature_required
    added, removed = await forms_svc.reconcile_ticket(
        db, ticket, why=FORMS_LEFT_WITH[changed], now=now
    )
    if "signature_required" in fields:
        ticket.signature_required = fields["signature_required"]
    if ticket.signature_required != signature_before:
        changes["signature_required"] = [signature_before, ticket.signature_required]
    return bool(added or removed)


async def assign_ticket(
    db: AsyncSession,
    ticket: Ticket,
    *,
    assignee_id: uuid.UUID | None,
    team_id: uuid.UUID | None,
    note: str | None,
    expected_version: int | None,
    actor: User,
    allow_conflict: bool = False,
) -> Ticket:
    if not can_assign(actor, ticket):
        raise PermissionDenied("Somente analistas e supervisores atribuem OS")
    check_version(ticket, expected_version)
    previous = ticket.assignee_id
    now = utcnow()
    await ticket_activities.prepare(db, ticket, now)
    await _assign(db, ticket, assignee_id, team_id, actor, now=now, note=note)
    if ticket.assignee_id != previous:
        await schedule.ensure_no_conflict(db, ticket, actor, allow_conflict)
    return ticket


async def take_ticket(db: AsyncSession, ticket: Ticket, actor: User) -> Ticket:
    if not can_take(actor, ticket):
        raise PermissionDenied("Esta OS não pode ser assumida por você")
    now = utcnow()
    await ticket_activities.prepare(db, ticket, now)
    await _assign(db, ticket, actor.id, None, actor, now=now, note="Assumida pelo próprio usuário")
    # Quem assume leva a OS para a própria fila (mesmo que estivesse na de outro analista).
    if ticket.owner_id != actor.id:
        await _set_owner(db, ticket, actor.id, actor, now=now)
    return ticket


async def claim_ticket(db: AsyncSession, ticket: Ticket, actor: User) -> Ticket:
    """Puxar para a minha fila: vira o analista responsável (o técnico continua o mesmo)."""
    if not actor.can_manage_tickets:
        raise PermissionDenied("Só analistas e gestores têm fila de OS")
    if ticket.owner_id == actor.id:
        raise WorkflowError("Esta OS já está na sua fila")
    if ticket.status not in OPEN_STATUSES:
        raise WorkflowError("Só uma OS em aberto pode ser puxada para a sua fila")
    await _set_owner(db, ticket, actor.id, actor, now=utcnow())
    return ticket


def _ensure_forms_and_signature(ticket: Ticket) -> None:
    """Concluir a OS exige os formulários obrigatórios concluídos e, se pedida, a assinatura."""
    pending = [f.name for f in ticket.forms if f.required and f.status != FormStatus.COMPLETED]
    if pending:
        raise WorkflowError("Conclua o formulário obrigatório antes: " + ", ".join(pending))
    if ticket.signature_required and ticket.signed_at is None:
        raise WorkflowError("Colete a assinatura do responsável no local antes de concluir a OS")


# --------------------------------------------------------------------------- horários reais

_CLOCK_SKEW = timedelta(minutes=1)


def _work_from_timeline(events: list[TicketEvent], resolved_at: datetime | None) -> int:
    """Segundos em "Em atendimento" pela linha do tempo de status: cada entrada conta até a
    mudança seguinte e a última, até o término. Tolera a ordem mexida por uma correção."""
    total = 0.0
    started: datetime | None = None
    for ev in sorted(events, key=lambda e: e.created_at):
        if ev.to_value == S.IN_PROGRESS.value:
            if started is None:
                started = ev.created_at
        elif started is not None:
            total += max(0.0, (ev.created_at - started).total_seconds())
            started = None
    if started is not None and resolved_at is not None:
        total += max(0.0, (resolved_at - started).total_seconds())
    return int(total)


def _status_moment(ev: TicketEvent, at: datetime) -> str:
    """ "Aguardando fornecedor/peça" (13/11 11:00): a mudança de status como a central lê."""
    try:
        label = STATUS_INFO[TicketStatus(ev.to_value)].label
    except ValueError:
        label = ev.to_value or "status"
    local = at.astimezone(ZoneInfo(settings.TIMEZONE)).strftime("%d/%m %H:%M")
    return f'"{label}" ({local})'


def _check_timeline_order(
    events: list[TicketEvent],
    *,
    moves: tuple[tuple[TicketEvent | None, datetime | None], ...],
    arrive_ev: TicketEvent | None,
    finish_ev: TicketEvent | None,
) -> None:
    """A correção não inverte a linha do tempo: o início do atendimento fica antes da mudança
    seguinte (pausa, nova visita, conclusão) e o término depois da anterior (o início da última
    visita). Invertida, a soma dos trechos em atendimento sairia errada. `events` está na ordem
    original; `moves` traz os horários corrigidos (a saída, o início e o término)."""
    corrected = {id(ev): at for ev, at in moves if ev is not None and at is not None}

    def moment(ev: TicketEvent) -> datetime:
        return corrected.get(id(ev), ev.created_at)

    if arrive_ev is not None:
        index = events.index(arrive_ev)
        after = events[index + 1] if index + 1 < len(events) else None
        if after is not None and moment(arrive_ev) > moment(after):
            raise WorkflowError(
                "O início do atendimento deve ser antes de " + _status_moment(after, moment(after))
            )
    if finish_ev is not None:
        index = events.index(finish_ev)
        before = events[index - 1] if index > 0 else None
        if before is not None and moment(finish_ev) < moment(before):
            raise WorkflowError(
                "O término deve ser depois de " + _status_moment(before, moment(before))
            )


async def correct_times(
    db: AsyncSession, ticket: Ticket, data: TicketTimesIn, actor: User
) -> Ticket:
    """A central corrige os horários reais (ex.: o técnico esqueceu de iniciar ou concluir no app).

    Ajusta a OS (início, término, tempo de atendimento e o limite na loja) e o histórico de status,
    para Atividades do dia, relatórios e o relatório do cliente mostrarem o mesmo horário. O motivo
    e os valores antigos ficam num evento próprio (só a gestão vê).
    """
    if not actor.can_manage_tickets:
        raise PermissionDenied(TECHNICIAN_TIME)
    check_version(ticket, data.expected_version)
    reason = " ".join(data.reason.split())
    if len(reason) < 3:
        raise WorkflowError("Explique o motivo da correção (pelo menos 3 letras)")
    now = utcnow()
    # As atividades antes de mover os eventos (a montagem pelo histórico lê os de antes).
    await ticket_activities.prepare(db, ticket, now)
    events = list(
        await db.scalars(
            select(TicketEvent)
            .where(
                TicketEvent.ticket_id == ticket.id,
                TicketEvent.event_type == TicketEventType.STATUS_CHANGED,
            )
            .order_by(TicketEvent.created_at)
        )
    )
    arrive_ev = next((e for e in events if e.to_value == S.IN_PROGRESS.value), None)
    finish_ev = next((e for e in reversed(events) if e.to_value == S.RESOLVED.value), None)
    before_arrival = [
        e
        for e in events
        if e.to_value == S.EN_ROUTE.value
        and (arrive_ev is None or e.created_at <= arrive_ev.created_at)
    ]
    en_route_ev = before_arrival[-1] if before_arrival else None

    if data.en_route_at is not None and en_route_ev is None:
        raise WorkflowError("A OS não teve deslocamento registrado")
    if data.arrived_at is not None and ticket.arrived_at is None:
        raise WorkflowError("O atendimento desta OS ainda não começou")
    if data.resolved_at is not None and ticket.resolved_at is None:
        raise WorkflowError("A OS ainda não foi concluída")
    running = ticket.work_started_at is not None
    if data.work_minutes is not None and (running or ticket.resolved_at is None):
        raise WorkflowError("O tempo de atendimento só é corrigido com a OS concluída")

    en_route_at = data.en_route_at or (en_route_ev.created_at if en_route_ev else None)
    arrived_at = data.arrived_at or ticket.arrived_at
    resolved_at = data.resolved_at or ticket.resolved_at
    moments = [m for m in (en_route_at, arrived_at, resolved_at) if m is not None]
    if any(m > now + _CLOCK_SKEW for m in moments):
        raise WorkflowError("O horário não pode ficar no futuro")
    if any(m < ticket.created_at - _CLOCK_SKEW for m in moments):
        raise WorkflowError("O horário não pode ser antes da abertura da OS")
    if en_route_at and arrived_at and en_route_at > arrived_at:
        raise WorkflowError("A saída para o local deve ser antes do início do atendimento")
    if arrived_at and resolved_at and arrived_at > resolved_at:
        raise WorkflowError("O início do atendimento deve ser antes do término")
    if resolved_at and ticket.closed_at and resolved_at > ticket.closed_at + _CLOCK_SKEW:
        raise WorkflowError("O término não pode ser depois do fechamento da OS")
    if (
        data.work_minutes is not None
        and arrived_at is not None
        and resolved_at is not None
        and data.work_minutes * 60 > (resolved_at - arrived_at).total_seconds() + 59
    ):
        raise WorkflowError("O tempo de atendimento passa do intervalo entre o início e o término")
    _check_timeline_order(
        events,
        moves=(
            (en_route_ev, data.en_route_at),
            (arrive_ev, data.arrived_at),
            (finish_ev, data.resolved_at),
        ),
        arrive_ev=arrive_ev if data.arrived_at is not None else None,
        finish_ev=finish_ev if data.resolved_at is not None else None,
    )

    changes: dict[str, list[Any]] = {}
    if (
        data.en_route_at is not None
        and en_route_ev is not None
        and en_route_ev.created_at != data.en_route_at
    ):
        changes["en_route_at"] = [_jsonable(en_route_ev.created_at), _jsonable(data.en_route_at)]
        en_route_ev.created_at = data.en_route_at
    if data.arrived_at is not None and data.arrived_at != ticket.arrived_at:
        changes["arrived_at"] = [_jsonable(ticket.arrived_at), _jsonable(data.arrived_at)]
        ticket.arrived_at = data.arrived_at
        if arrive_ev is not None:
            arrive_ev.created_at = data.arrived_at
        # Atendimento correndo desde a primeira chegada: o relógio passa a contar do novo início.
        if running and not ticket.work_seconds:
            ticket.work_started_at = data.arrived_at
    if data.resolved_at is not None and data.resolved_at != ticket.resolved_at:
        changes["resolved_at"] = [_jsonable(ticket.resolved_at), _jsonable(data.resolved_at)]
        ticket.resolved_at = data.resolved_at
        if finish_ev is not None:
            finish_ev.created_at = data.resolved_at
    moved = "arrived_at" in changes or "resolved_at" in changes
    if ticket.arrived_at is not None and (moved or data.work_minutes is not None):
        work = ticket.work_seconds
        if data.work_minutes is not None:
            work = data.work_minutes * 60
        elif arrive_ev is not None:
            # Soma os trechos em "Em atendimento" da linha do tempo corrigida: pausas e o tempo
            # entre visitas não contam. Vale também para a OS pausada entre visitas; com o
            # atendimento correndo, só os trechos já fechados (o atual corre em work_started_at).
            work = _work_from_timeline(events, None if running else ticket.resolved_at)
        elif ticket.resolved_at is not None and not running:
            # OS sem esse histórico (migrada): o intervalo todo.
            work = int((ticket.resolved_at - ticket.arrived_at).total_seconds())
        if work != ticket.work_seconds:
            changes["work_minutes"] = [ticket.work_seconds // 60, work // 60]
            ticket.work_seconds = work
    if not changes:
        return ticket

    # Limite de tempo na loja com os horários corrigidos (o que o chamado já usou conta).
    rules = await field_rules.rules(db)
    if running and ticket.work_started_at is not None:
        field_rules.start_onsite_clock(
            ticket, rules, ticket.work_started_at, used_s=ticket.work_seconds or 0
        )
    elif ticket.resolved_at is not None and ticket.arrived_at is not None:
        field_rules.start_onsite_clock(
            ticket, rules, ticket.resolved_at - timedelta(seconds=ticket.work_seconds or 0)
        )
    elif "arrived_at" in changes and ticket.arrived_at is not None:
        field_rules.start_onsite_clock(ticket, rules, ticket.arrived_at)

    ticket.updated_at = now  # muda a versão: quem estava com a OS aberta recarrega
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.TIMES_CORRECTED,
        note=reason,
        data={"changes": changes},
        now=now,
    )
    queue_event(db, "updated", ticket, actor, {"fields": ["times"]})
    # As atividades de cada campo corrigido (R6).
    await ticket_activities.on_times_corrected(db, ticket, changes, actor, now=now)
    return ticket


# --------------------------------------------------------------------------- reincidência

RECURRENCE_WINDOW = timedelta(days=30)


def _visible(user: User | None) -> tuple[ColumnElement[bool], ...]:
    """A cláusula de visibilidade como lista de condições (vazia quando a pessoa vê tudo)."""
    vis = visibility_clause(user) if user is not None else None
    return (vis,) if vis is not None else ()


async def recurrence_counts(
    db: AsyncSession,
    tickets: list[Ticket],
    now: datetime | None = None,
    user: User | None = None,
) -> dict[uuid.UUID, int]:
    """Outras OS no mesmo local nos últimos 30 dias, para uma página inteira (uma consulta).
    Cancelada (duplicada, aberta por engano) não é reincidência. Com `user`, só as OS que ele
    vê (fila)."""
    since = (now or utcnow()) - RECURRENCE_WINDOW
    location_ids = {t.location_id for t in tickets if t.location_id is not None}
    if not location_ids:
        return {}
    vis = _visible(user)
    rows = await db.execute(
        select(Ticket.location_id, func.count())
        .where(
            Ticket.location_id.in_(location_ids),
            Ticket.created_at >= since,
            Ticket.status != S.CANCELLED,
            *vis,
        )
        .group_by(Ticket.location_id)
    )
    per_location: dict[uuid.UUID, int] = {loc: n for loc, n in rows.all()}

    def counted(t: Ticket) -> int:
        return 1 if t.created_at >= since and t.status != S.CANCELLED else 0

    return {
        t.id: max(0, per_location.get(t.location_id, 0) - counted(t))
        for t in tickets
        if t.location_id is not None
    }


async def recurrence_for(
    db: AsyncSession, ticket: Ticket, user: User | None = None, now: datetime | None = None
) -> TicketRecurrence:
    """Outras OS do mesmo local nos últimos 30 dias (com `user`, só as que ele vê)."""
    since = (now or utcnow()) - RECURRENCE_WINDOW
    if ticket.location_id is None:
        return TicketRecurrence(count_30d=0, previous=[])
    same_place = (
        Ticket.location_id == ticket.location_id,
        Ticket.id != ticket.id,
        Ticket.created_at >= since,
        Ticket.status != S.CANCELLED,
        *_visible(user),
    )
    count = await db.scalar(select(func.count()).where(*same_place)) or 0
    rows = await db.execute(
        select(Ticket.id, Ticket.number, Ticket.title, Ticket.status, Ticket.created_at)
        .where(*same_place)
        .order_by(Ticket.created_at.desc())
        .limit(5)
    )
    return TicketRecurrence(
        count_30d=count, previous=[RecurrenceItem.model_validate(r) for r in rows.all()]
    )


# Envio que chega mais de 2 minutos depois do botão: a hora do aparelho fica como evidência.
DECLARED_MIN_DELAY = timedelta(minutes=2)


def _declared(declared_at: datetime | None, ticket: Ticket, now: datetime) -> dict[str, Any]:
    """Hora em que o técnico apertou o botão no aparelho (ação feita offline), para a central ver
    no histórico e usar no "Corrigir horários". O horário da OS continua sendo o do servidor.
    Relógio do aparelho no futuro ou antes da abertura da OS: ignorado."""
    if declared_at is None:
        return {}
    if declared_at > now + _CLOCK_SKEW or declared_at < ticket.created_at - _CLOCK_SKEW:
        return {}
    delay = now - declared_at
    if delay <= DECLARED_MIN_DELAY:
        return {}
    return {"declared_at": declared_at.isoformat(), "sync_delay_s": int(delay.total_seconds())}


def _distance_to_store(
    ticket: Ticket, latitude: float | None, longitude: float | None
) -> dict[str, Any]:
    """Distância (em metros) do ponto do técnico até a loja: responde "ele estava lá?"."""
    loc = ticket.location
    if latitude is None or longitude is None or loc is None:
        return {}
    if not geo.valid_coords(loc.latitude, loc.longitude):
        return {}
    km = km_between((latitude, longitude), (loc.latitude, loc.longitude))  # type: ignore[arg-type]
    return {"distance_m": round(km * 1000)}


async def transition_ticket(
    db: AsyncSession,
    ticket: Ticket,
    payload: TicketTransition,
    actor: User,
    *,
    declared_at: datetime | None = None,
) -> Ticket:
    now = utcnow()
    check_version(ticket, payload.expected_version)
    to = payload.to_status
    if not user_can_transition(
        role=actor.role,
        user_id=actor.id,
        user_team_id=actor.team_id,
        ticket_assignee_id=ticket.assignee_id,
        ticket_team_id=ticket.team_id,
        ticket_requester_id=ticket.requester_id,
        from_status=ticket.status,
        to_status=to,
    ):
        raise PermissionDenied("Você não pode mudar o status desta OS")
    if actor.role == UserRole.TECHNICIAN:
        # O técnico nunca mexe no horário: a agenda é da central e o relógio dele corre sozinho,
        # do início à conclusão da OS.
        if payload.scheduled_start is not None or payload.scheduled_end is not None:
            raise PermissionDenied(TECHNICIAN_TIME)
        # Prazo e motivo de SLA são da central (o técnico nem vê o SLA).
        if (
            payload.response_violation_reason_id is not None
            or payload.resolution_violation_reason_id is not None
            or (payload.violation_note or "").strip()
        ):
            raise PermissionDenied(VIOLATION_IS_OFFICE)
    rules = await field_rules.rules(db)
    from_status = ticket.status
    # As atividades antes da agenda do payload e de qualquer outra mudança.
    await ticket_activities.prepare(db, ticket, now)

    if payload.scheduled_start is not None:
        ticket.scheduled_start = payload.scheduled_start
        # Novo início sem fim: o fim vem da estimativa (e não sobra o fim de um agendamento antigo).
        ticket.scheduled_end = _default_end(
            payload.scheduled_start, payload.scheduled_end, ticket.estimated_minutes
        )
    elif payload.scheduled_end is not None:
        ticket.scheduled_end = payload.scheduled_end
    _check_schedule(ticket.scheduled_start, ticket.scheduled_end)

    auto_assign = (
        actor.role in SELF_ASSIGN_ROLES
        and ticket.assignee_id is None
        and STATUS_INFO[to].requires_assignee
    )
    validate_transition(
        from_status=from_status,
        to_status=to,
        has_assignee=ticket.assignee_id is not None or auto_assign,
        has_schedule=ticket.scheduled_start is not None,
        note=payload.note,
        resolution_notes=payload.resolution_notes,
    )
    if to in (S.RESOLVED, S.CLOSED) and from_status not in (S.RESOLVED, S.CLOSED):
        _ensure_forms_and_signature(ticket)
    # "Desmarcar" (Agendado -> Atribuído) sem nova data: a visita sai da agenda, de Atividades do
    # dia e da conferência de conflito do técnico.
    unscheduled = (
        from_status == S.SCHEDULED and to == S.ASSIGNED and payload.scheduled_start is None
    )
    if unscheduled:
        ticket.scheduled_start = None
        ticket.scheduled_end = None
    if auto_assign:
        # Pedindo "Atribuído", a própria atribuição já muda a situação: a nota vai nela.
        await _assign(
            db,
            ticket,
            actor.id,
            None,
            actor,
            now=now,
            note="Assumida ao mudar o status",
            status_note=payload.note if to == S.ASSIGNED else None,
        )
        if ticket.owner_id is None:
            await _set_owner(db, ticket, actor.id, actor, now=now)
    # A agenda da atividade (a do payload ou o "Desmarcar"), depois da atribuição automática e
    # antes da mudança de status: uma chamada só.
    if payload.scheduled_start is not None or payload.scheduled_end is not None or unscheduled:
        await ticket_activities.on_schedule(db, ticket, actor, now=now)

    # Motivo da violação informado junto (normalmente ao resolver uma OS que furou o prazo).
    await _apply_violation(
        db,
        ticket,
        response_reason_id=payload.response_violation_reason_id,
        resolution_reason_id=payload.resolution_violation_reason_id,
        note=payload.violation_note,
    )

    if to == S.RESOLVED and payload.resolution_notes:
        ticket.resolution_notes = payload.resolution_notes.strip()
    # Antes da chegada, o prazo segue a visita combinada (ou volta ao prazo da cidade).
    if (payload.scheduled_start is not None or unscheduled) and ticket.arrived_at is None:
        await field_rules.recompute_arrival_due(db, ticket, rules)

    data: dict[str, Any] = {}
    if payload.latitude is not None and payload.longitude is not None:
        data["latitude"] = payload.latitude
        data["longitude"] = payload.longitude
        data.update(_distance_to_store(ticket, payload.latitude, payload.longitude))
    if to == S.SCHEDULED and ticket.scheduled_start is not None:
        data["scheduled_start"] = ticket.scheduled_start.isoformat()
    data.update(_declared(declared_at, ticket, now))
    # Compara com a situação de agora: a atribuição automática já pode ter levado a OS ao destino
    # (Atribuído), e a mudança não se repete no histórico nem no tempo real.
    if ticket.status != to:
        await _change_status(db, ticket, to, actor, now=now, note=payload.note, data=data)
        if to == S.IN_PROGRESS:
            if ticket.arrived_at is None:
                field_rules.on_arrival(ticket, rules, now)  # 1ª chegada: conta o tempo na loja
            else:
                # Nova visita (ou retomada): o limite é o que sobrou das horas do chamado.
                field_rules.on_reentry(ticket, rules, now)
        # Cancelada, resolvida ou fechada: as ofertas pendentes da OS fecham.
        await close_offers_on_status(db, ticket, actor, now=now)
    if payload.scheduled_start or payload.scheduled_end or auto_assign:
        await schedule.ensure_no_conflict(db, ticket, actor, payload.allow_conflict)
    return ticket


async def add_comment(
    db: AsyncSession, ticket: Ticket, data: CommentCreate, actor: User
) -> TicketComment:
    if ticket.status in FINAL and not actor.can_manage_tickets:
        raise WorkflowError("OS encerrada não recebe novos acompanhamentos")
    body = data.body.strip()
    if not body:
        raise WorkflowError("Escreva o acompanhamento")
    now = utcnow()
    # As atividades antes do evento e da volta para "Atribuído" (retorno do solicitante).
    await ticket_activities.prepare(db, ticket, now)
    is_internal = data.is_internal and actor.is_staff
    comment = TicketComment(
        id=uuid.uuid4(),
        ticket_id=ticket.id,
        author_id=actor.id,
        body=body,
        is_internal=is_internal,
        created_at=now,
    )
    db.add(comment)
    if actor.is_staff and not is_internal and ticket.first_response_at is None:
        ticket.first_response_at = now
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.COMMENT_ADDED,
        data={"comment_id": str(comment.id), "internal": is_internal},
        now=now,
    )
    await _touch(db, ticket, now)
    queue_event(
        db,
        "comment_added",
        ticket,
        actor,
        {"comment_id": str(comment.id), "internal": is_internal, "preview": comment.body[:140]},
        internal=is_internal,
    )
    # Como no ServiceNow: resposta do solicitante tira a OS de "Aguardando cliente".
    if (
        actor.role == UserRole.REQUESTER
        and ticket.status == S.ON_HOLD_CUSTOMER
        and ticket.assignee_id is not None
    ):
        await _change_status(db, ticket, S.ASSIGNED, actor, now=now, note="Retorno do solicitante")
    await db.flush()
    return comment


async def add_worklog(
    db: AsyncSession, ticket: Ticket, data: WorklogCreate, actor: User
) -> TicketWorklog:
    # Horas só a gestão aponta. O tempo do técnico é o da OS: corre do início à conclusão.
    if actor.role == UserRole.TECHNICIAN:
        raise PermissionDenied(TECHNICIAN_TIME)
    if not can_edit(actor, ticket):
        raise PermissionDenied("Você não pode apontar horas nesta OS")
    description = data.description.strip()
    if not description:
        raise WorkflowError("Descreva o que foi feito")
    now = utcnow()
    minutes = data.minutes
    if minutes is None and data.ended_at is not None:
        minutes = max(1, math.ceil((data.ended_at - data.started_at).total_seconds() / 60))
    worklog = TicketWorklog(
        id=uuid.uuid4(),
        ticket_id=ticket.id,
        user_id=actor.id,
        description=description,
        started_at=data.started_at,
        ended_at=data.ended_at,
        minutes=minutes or 1,
        latitude=data.latitude,
        longitude=data.longitude,
        created_at=now,
    )
    db.add(worklog)
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.WORKLOG_ADDED,
        data={"worklog_id": str(worklog.id), "minutes": worklog.minutes},
        now=now,
    )
    await _touch(db, ticket, now)
    queue_event(db, "worklog_added", ticket, actor, {"minutes": worklog.minutes}, internal=True)
    await db.flush()
    return worklog


def _clean_description(description: str | None) -> str | None:
    text = (description or "").strip()
    if len(text) > 500:
        raise WorkflowError("A descrição do anexo tem no máximo 500 caracteres")
    return text or None


async def add_attachment(
    db: AsyncSession,
    ticket: Ticket,
    upload: UploadFile,
    kind: str,
    actor: User,
    description: str | None = None,
) -> TicketAttachment:
    if ticket.status in FINAL and not actor.can_manage_tickets:
        raise WorkflowError("OS encerrada não recebe anexos")
    if kind not in ("file", "photo", "signature"):
        raise WorkflowError("Tipo de anexo inválido")
    caption = _clean_description(description)
    content_type = upload.content_type or "application/octet-stream"
    if kind in ("photo", "signature"):
        # Foto e assinatura aparecem na tela e no relatório do cliente: só imagem de verdade
        # (pelo conteúdo, não pelo nome nem pelo tipo que o navegador declarou). PDF, SVG ou
        # HTML enviado como "foto" fica como arquivo comum.
        real_type = storage.sniff_image(await upload.read(16))
        await upload.seek(0)
        if real_type is not None:
            content_type = real_type
        elif kind == "signature":
            raise WorkflowError("A assinatura deve ser uma imagem PNG ou JPG")
        else:
            kind = "file"
    now = utcnow()
    try:
        key, size = await storage.save_upload(ticket.id, upload)
    except storage.UploadTooLarge as exc:
        raise WorkflowError(str(exc)) from exc
    attachment = TicketAttachment(
        id=uuid.uuid4(),
        ticket_id=ticket.id,
        uploaded_by_id=actor.id,
        filename=(upload.filename or "arquivo")[:255],
        content_type=content_type[:120],
        size_bytes=size,
        kind=kind,
        storage_key=key,
        description=caption,
        created_at=now,
    )
    db.add(attachment)
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.ATTACHMENT_ADDED,
        data={"attachment_id": str(attachment.id), "filename": attachment.filename, "kind": kind},
        now=now,
    )
    await _touch(db, ticket, now)
    queue_event(db, "attachment_added", ticket, actor, {"filename": attachment.filename})
    await db.flush()
    return attachment


async def update_attachment(
    db: AsyncSession,
    ticket: Ticket,
    attachment: TicketAttachment,
    description: str | None,
    actor: User,
) -> TicketAttachment:
    """Descrição (legenda) do anexo: a gestão em qualquer anexo, a qualquer momento; o técnico só
    nos que enviou e enquanto a OS não foi encerrada (a legenda sai no relatório do cliente)."""
    if not (actor.can_manage_tickets or attachment.uploaded_by_id == actor.id):
        raise PermissionDenied("Você não pode editar este anexo")
    if ticket.status in FINAL and not actor.can_manage_tickets:
        raise WorkflowError("OS encerrada: a legenda da foto não pode mais ser alterada")
    now = utcnow()
    attachment.description = _clean_description(description)
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.ATTACHMENT_UPDATED,
        data={"attachment_id": str(attachment.id), "filename": attachment.filename},
        now=now,
    )
    await _touch(db, ticket, now)
    queue_event(db, "attachment_updated", ticket, actor, {"filename": attachment.filename})
    await db.flush()
    return attachment


RECEIPT_OF_PAID = (
    "Comprovante de custo já reembolsado: volte o custo para Aprovado antes de excluir"
)


async def remove_attachment(
    db: AsyncSession, ticket: Ticket, attachment: TicketAttachment, actor: User
) -> str | None:
    """Exclui o anexo (só analistas e gestores). A assinatura do responsável (também a de um
    atendimento anterior) e o comprovante de custo já reembolsado ficam protegidos.

    Foto de formulário concluído: se o formulário deixa de ter o mínimo de fotos, volta para
    "em andamento" (o formulário obrigatório trava a conclusão da OS de novo).

    Devolve a chave do arquivo: quem chama apaga do disco só depois do commit (se o commit
    falhar, o anexo volta e o arquivo continua lá).
    """
    from app.services import forms as forms_svc  # forms usa este módulo: import tardio

    if not actor.can_manage_tickets:
        raise PermissionDenied("Só analistas e gestores excluem anexos")
    # Também a de um atendimento anterior (a reabertura tira a assinatura da OS, não o anexo).
    if ticket.signature_attachment_id == attachment.id or attachment.kind == "signature":
        raise WorkflowError("A assinatura do responsável não pode ser excluída")
    # Comprovante de custo extra: o custo reembolsado não troca de comprovante (volta para
    # Aprovado antes); nos outros, o custo fica sem comprovante em vez de apontar para o nada.
    receipt_of = list(
        await db.scalars(
            select(TicketExpense).where(
                TicketExpense.ticket_id == ticket.id,
                TicketExpense.receipt_attachment_id == attachment.id,
            )
        )
    )
    if any(e.status == ExpenseStatus.PAID for e in receipt_of):
        raise WorkflowError(RECEIPT_OF_PAID)
    for expense in receipt_of:
        expense.receipt_attachment_id = None
    if receipt_of:
        queue_event(db, "updated", ticket, actor, {"fields": ["expenses"]}, internal=True)
    now = utcnow()
    key = attachment.storage_key
    form_id = attachment.form_id
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.ATTACHMENT_REMOVED,
        data={"filename": attachment.filename, "kind": attachment.kind},
        now=now,
    )
    await db.delete(attachment)
    await db.flush()
    form = await db.get(TicketForm, form_id) if form_id is not None else None
    if (
        form is not None
        and form.status == FormStatus.COMPLETED
        and await forms_svc.missing_items(db, form)
    ):
        form.status = FormStatus.IN_PROGRESS
        form.completed_at = None
        form.completed_by_id = None
        queue_event(db, "updated", ticket, actor, {"fields": ["forms"]})
    await _touch(db, ticket, now)
    queue_event(db, "attachment_removed", ticket, actor, {"filename": attachment.filename})
    await db.flush()
    return key


async def set_violation(
    db: AsyncSession, ticket: Ticket, data: TicketViolationUpdate, actor: User
) -> Ticket:
    """Justifica a violação de SLA. Vale com a OS fechada (é quando o analista revisa). Só a
    central: o técnico nem vê os prazos de SLA."""
    if not actor.can_manage_tickets:
        raise PermissionDenied(VIOLATION_IS_OFFICE)
    changes = await _apply_violation(
        db,
        ticket,
        response_reason_id=data.response_violation_reason_id,
        resolution_reason_id=data.resolution_violation_reason_id,
        note=data.violation_note,
    )
    if changes:
        now = utcnow()
        record_event(db, ticket, actor, TicketEventType.UPDATED, data={"changes": changes}, now=now)
        queue_event(db, "updated", ticket, actor, {"fields": sorted(changes)})
    return ticket


async def auto_close_resolved(db: AsyncSession, now: datetime | None = None) -> int:
    """Fecha OS resolvidas há mais de AUTO_CLOSE_RESOLVED_DAYS (aceite tácito). Trava as OS em
    ordem de id e pula as travadas (a OS em edição fica para a rodada seguinte); a situação é
    conferida sob a trava, e cada OS passa pelo `prepare` das atividades antes de fechar."""
    now = now or utcnow()
    cutoff = now - timedelta(days=settings.AUTO_CLOSE_RESOLVED_DAYS)
    tickets = list(
        await db.scalars(
            select(Ticket)
            .where(Ticket.status == S.RESOLVED, Ticket.resolved_at < cutoff)
            .order_by(Ticket.id)
            .limit(200)
            .with_for_update(skip_locked=True, of=Ticket)
            .execution_options(populate_existing=True)
        )
    )
    closed = 0
    for ticket in tickets:
        if ticket.status != S.RESOLVED:
            continue
        await ticket_activities.prepare(db, ticket, now)
        await _change_status(
            db,
            ticket,
            S.CLOSED,
            None,
            now=now,
            note=f"Fechada automaticamente {settings.AUTO_CLOSE_RESOLVED_DAYS} dias após a solução",
        )
        closed += 1
    return closed


# --------------------------------------------------------------------------- etiquetas


def _tags_note(reason: str, added: list[str], removed: list[str]) -> str:
    """ "Custo extra lançado. Incluída: Custo Extra": o motivo e o que mudou, para o histórico."""
    parts: list[str] = []
    if added:
        parts.append(("Incluída: " if len(added) == 1 else "Incluídas: ") + ", ".join(added))
    if removed:
        parts.append(("Retirada: " if len(removed) == 1 else "Retiradas: ") + ", ".join(removed))
    return f"{reason}. {' · '.join(parts)}"


async def change_tags(
    db: AsyncSession,
    tickets: Sequence[Ticket],
    actor: User | None,
    *,
    reason: str,
    add: Iterable[Mapping[str, Any]] = (),
    remove: Iterable[str] = (),
) -> list[Ticket]:
    """Inclui e tira etiquetas das OS (regras automáticas e etiquetas em lote).

    Compara pelo nome, sem diferenciar maiúsculas; a grafia e a cor que a OS já tem ficam.
    Etiqueta é da gestão (o técnico nem vê): muda o "atualizado em" e não a versão da OS, então o
    app do técnico não entra em conflito por ela. Cada OS alterada ganha um evento no histórico e
    a gestão vê na hora. Devolve as OS que mudaram.
    """
    additions, removals = list(add), list(remove)
    by_id = {ticket.id: ticket for ticket in tickets}
    if not by_id or not (additions or removals):
        return []
    now = utcnow()
    # As etiquetas de agora, com as linhas travadas (na ordem do id) até gravar: duas mudanças
    # ao mesmo tempo (o lote e um custo extra, por exemplo) não se perdem.
    rows = await db.execute(
        select(Ticket.id, Ticket.tags)
        .where(Ticket.id.in_(list(by_id)))
        .order_by(Ticket.id)
        .with_for_update()
    )
    changed: list[Ticket] = []
    for ticket_id, current in rows.all():
        before: list[dict[str, Any]] = list(current or [])
        after = tag_rules.without(tag_rules.merged(before, additions), removals)
        if after == before:
            continue
        ticket = by_id[ticket_id]
        await db.execute(
            update(Ticket)
            .where(Ticket.id == ticket_id)
            .values(tags=after, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        set_committed_value(ticket, "tags", after)
        set_committed_value(ticket, "updated_at", now)
        keys_before = {tag_rules.tag_key(tag.get("name")) for tag in before}
        keys_after = {tag_rules.tag_key(tag.get("name")) for tag in after}
        added = [
            str(t.get("name") or "")
            for t in after
            if tag_rules.tag_key(t.get("name")) not in keys_before
        ]
        removed = [
            str(t.get("name") or "")
            for t in before
            if tag_rules.tag_key(t.get("name")) not in keys_after
        ]
        record_event(
            db,
            ticket,
            actor,
            TicketEventType.UPDATED,
            note=_tags_note(reason, added, removed),
            data={"changes": {"tags": [before, after]}, "added": added, "removed": removed},
            now=now,
        )
        queue_event(
            db, "updated", ticket, actor, {"fields": ["tags"]}, internal=True, managers_only=True
        )
        changed.append(ticket)
    return changed


async def bulk_tags(db: AsyncSession, data: TicketBulkTags, actor: User) -> int:
    """Etiquetas em lote (lista de atividades): só nas OS que a pessoa pode editar; as outras e os
    ids que não existem ficam de fora. Devolve quantas OS mudaram."""
    if not actor.can_manage_tickets:
        raise PermissionDenied("Só a gestão muda as etiquetas das OS")
    conds: list[ColumnElement[bool]] = [Ticket.id.in_(list(dict.fromkeys(data.ids)))]
    vis = visibility_clause(actor)
    if vis is not None:
        conds.append(vis)
    # Só as colunas: o lote chega a 500 OS e nenhuma relação é usada aqui.
    found = await db.scalars(select(Ticket).options(raiseload("*")).where(*conds))
    editable = [ticket for ticket in found if can_edit(actor, ticket)]
    changed = await change_tags(
        db,
        editable,
        actor,
        reason="Etiquetas alteradas em lote",
        add=[tag.model_dump() for tag in data.add],
        remove=data.remove,
    )
    return len(changed)


# --------------------------------------------------------------------------- listagem


def violation_pending_clause(now: datetime) -> ColumnElement[bool]:
    """Resolvida/fechada com prazo violado e sem o motivo correspondente. O relógio de solução
    para na conclusão ou antes, no prazo encerrado pelo Field Control (sla.resolution_end_col)."""
    response_late = or_(
        Ticket.first_response_at > Ticket.response_due_at,
        and_(Ticket.first_response_at.is_(None), Ticket.response_due_at < now),
    )
    return and_(
        Ticket.status.in_((S.RESOLVED, S.CLOSED)),
        or_(
            and_(response_late, Ticket.response_violation_reason_id.is_(None)),
            and_(
                sla.resolution_end_col() > Ticket.resolution_due_at,
                Ticket.resolution_violation_reason_id.is_(None),
            ),
        ),
    )


def breached_clause(now: datetime) -> ColumnElement[bool]:
    """Em aberto com prazo estourado. O relógio de solução já encerrado (resolution_sla_met_at, o
    veredito do Field Control na OS migrada) fica parado onde terminou: fora do prazo continua
    estourado, no prazo não estoura mais."""
    clock = func.coalesce(Ticket.sla_paused_at, literal(now, DateTime(timezone=True)))
    solution_end = func.coalesce(Ticket.resolution_sla_met_at, clock)
    return and_(
        Ticket.status.in_(OPEN_STATUSES),
        or_(
            and_(Ticket.resolution_due_at.is_not(None), solution_end > Ticket.resolution_due_at),
            and_(
                Ticket.first_response_at.is_(None),
                Ticket.response_due_at.is_not(None),
                clock > Ticket.response_due_at,
            ),
        ),
    )


PRIORITY_RANK = case(
    {
        TicketPriority.CRITICAL: 1,
        TicketPriority.HIGH: 2,
        TicketPriority.MEDIUM: 3,
        TicketPriority.LOW: 4,
    },
    value=Ticket.priority,
    else_=5,
)

ORDERABLE: dict[str, Any] = {
    "updated_at": Ticket.updated_at,
    "created_at": Ticket.created_at,
    "priority": PRIORITY_RANK,
    "resolution_due_at": Ticket.resolution_due_at,
    "number": Ticket.number,
    "scheduled_start": Ticket.scheduled_start,
    # Nome do cliente (OS sem cliente vão para o fim, nas duas direções).
    "customer": select(Customer.name)
    .where(Customer.id == Ticket.customer_id)
    .correlate(Ticket)
    .scalar_subquery(),
}


def _ordering(order_by: str) -> list[Any]:
    desc = order_by.startswith("-")
    key = ORDERABLE.get(order_by.lstrip("-"), Ticket.updated_at)
    primary = key.desc() if desc else key.asc()
    return [primary.nulls_last(), Ticket.number.desc()]


def _list_ordering(f: TicketFilters, order_by: str) -> list[Any]:
    ordering = _ordering(order_by)
    number = _parse_number(f.q) if f.q else None
    if number is not None:
        # Na busca pelo número, a própria OS vem primeiro (a paleta mostra só as primeiras).
        ordering.insert(0, case((Ticket.number == number, 0), else_=1))
    return ordering


# Nº da OS como a pessoa digita: "123", "OS-000123", "os 123", "OS123", "#123".
_NUMBER = re.compile(
    rf"(?P<prefix>{re.escape(settings.TICKET_PREFIX)}|#)?[\s#-]*0*(?P<n>\d+)", re.IGNORECASE
)
MAX_NUMBER = 2**31 - 1  # coluna integer: número maior que isto não é OS (e daria erro no banco)

# Listas (TicketListItem) não usam estes relacionamentos: não carregar poupa ~11 consultas a cada
# página (e toda mudança de OS recarrega as listas abertas).
_LIST_UNUSED = (
    "forms",
    "expenses",
    "part_requests",
    "payouts",
    "requester",
    "created_by",
    "authorized_by",
    "asset",
    "service_type",
    "response_violation_reason",
    "resolution_violation_reason",
)


def list_noload(*keep: str) -> tuple[Any, ...]:
    """Opções para carregar OS de lista sem o que a lista não mostra (`keep`: os que ela usa)."""
    return tuple(noload(getattr(Ticket, name)) for name in _LIST_UNUSED if name not in keep)


LIST_NOLOAD = list_noload()


def _parse_number(q: str) -> int | None:
    match = _NUMBER.fullmatch(q.strip())
    if match is None:
        return None
    number = int(match.group("n"))
    return number if number <= MAX_NUMBER else None


def word_clause(word: str) -> ColumnElement[bool]:
    """Uma palavra da busca (de search.words: sem acento, minúscula) em algum dado da OS: loja
    (nome, código, cidade), cliente, técnicos, título, solicitante, nº do chamado do cliente e
    descrição. Expressão regular com as variantes acentuadas de cada letra (search.has_word): o
    mesmo resultado de fold_words_sql(...) LIKE, sem traduzir letra a letra as descrições longas
    (a busca da lista levava quase 1 s). As comparações por id vêm antes dos textos."""
    stores = select(Location.id).where(
        or_(
            search.has_word(Location.name, word),
            search.has_word(Location.code, word),
            search.has_word(Location.city, word),
        )
    )
    customers = select(Customer.id).where(search.has_word(Customer.name, word))
    people = select(User.id).where(search.has_word(User.name, word))
    return or_(
        Ticket.location_id.in_(stores),
        Ticket.customer_id.in_(customers),
        Ticket.assignee_id.in_(people),
        Ticket.id.in_(
            select(ticket_helpers.c.ticket_id).where(ticket_helpers.c.user_id.in_(people))
        ),
        search.has_word(Ticket.title, word),
        search.has_word(Ticket.requester_name, word),
        search.has_word(Ticket.client_reference, word),
        search.has_word(Ticket.description, word),
    )


def search_clause(q: str) -> ColumnElement[bool]:
    """Busca das listas e da paleta: o nº da OS ou, palavra por palavra (sem acento, em qualquer
    ordem), título, solicitante, nº do chamado do cliente, loja (nome, código e cidade), cliente,
    técnicos e descrição. "OS-123" e "#123" procuram só o número."""
    options: list[ColumnElement[bool]] = []
    number = _parse_number(q)
    if number is not None:
        options.append(Ticket.number == number)
    match = _NUMBER.fullmatch(q.strip())
    terms = [] if match is not None and match.group("prefix") else search.words(q)
    if terms:
        options.append(and_(*(word_clause(term) for term in terms)))
    return or_(*options) if options else false()


def acted_by_clause(user_id: uuid.UUID) -> ColumnElement[bool]:
    """OS em que o técnico atuou: é o responsável agora, vai junto (ajudante) ou já foi responsável
    ou ajudante antes (histórico). Nas atribuições feitas aqui o evento guarda o id (to_value,
    from_value, added_ids). Nas importadas do Field Control, o id fica em data.technician_id (a
    importação grava quando acha o técnico; a migração e4b6d8f0a2c3 preencheu as antigas) e o
    nome em to_value: o nome vale só no evento sem o id, porque o técnico troca o nome (Meu
    cadastro, Técnicos) e há nomes repetidos."""
    uid = str(user_id)
    name = select(func.left(User.name, 64)).where(User.id == user_id).scalar_subquery()
    helping = select(ticket_helpers.c.ticket_id).where(ticket_helpers.c.user_id == user_id)
    imported_id = TicketEvent.data["technician_id"].astext
    assigned = select(TicketEvent.ticket_id).where(
        TicketEvent.event_type == TicketEventType.ASSIGNED,
        or_(
            TicketEvent.to_value == uid,
            TicketEvent.from_value == uid,
            imported_id == uid,
            and_(TicketEvent.to_value == name, imported_id.is_(None)),
        ),
    )
    helped = select(TicketEvent.ticket_id).where(
        TicketEvent.event_type == TicketEventType.HELPERS_CHANGED,
        TicketEvent.data["added_ids"].contains([uid]),
    )
    return or_(
        Ticket.assignee_id == user_id,
        Ticket.id.in_(helping),
        Ticket.id.in_(assigned),
        Ticket.id.in_(helped),
    )


def filter_conditions(user: User, f: TicketFilters, now: datetime) -> list[ColumnElement[bool]]:
    conds: list[ColumnElement[bool]] = []
    vis = visibility_clause(user)
    if vis is not None:
        conds.append(vis)
    if f.status:
        conds.append(Ticket.status.in_(f.status))
    if f.open_only:
        conds.append(Ticket.status.in_(OPEN_STATUSES))
    if f.priority:
        conds.append(Ticket.priority.in_(f.priority))
    if f.type:
        conds.append(Ticket.type == f.type)
    if f.source:
        conds.append(Ticket.source == f.source)
    if f.assignee_id:
        conds.append(Ticket.assignee_id == f.assignee_id)
    if f.technician_id:
        conds.append(acted_by_clause(f.technician_id))
    if f.team_id:
        conds.append(Ticket.team_id == f.team_id)
    if f.project_id:
        conds.append(Ticket.project_id == f.project_id)
    if f.customer_id:
        conds.append(Ticket.customer_id == f.customer_id)
    if f.location_id:
        conds.append(Ticket.location_id == f.location_id)
    if f.service_type_id:
        conds.append(Ticket.service_type_id == f.service_type_id)
    if f.asset_id:
        conds.append(Ticket.asset_id == f.asset_id)
    if f.category_id:
        subcats = select(Category.id).where(
            or_(Category.id == f.category_id, Category.parent_id == f.category_id)
        )
        conds.append(Ticket.category_id.in_(subcats))
    own_queue = user.can_manage_tickets and not permissions.of(user).all_queues
    if f.owner_id:
        conds.append(Ticket.owner_id == f.owner_id)
        if own_queue and f.owner_id != user.id:
            # Só a própria fila: a fila de outro analista volta vazia (mesmo a OS dele que a
            # pessoa executa aparece só na fila dela).
            conds.append(false())
    if f.no_owner:
        # Sem analista de verdade: sem responsável ou com um que saiu da gestão (desativado ou
        # mudou de papel). Essas OS não aparecem em fila nenhuma e precisam de alguém.
        conds.append(unowned_clause())
        if own_queue and not permissions.of(user).queue_unowned:
            conds.append(false())
    if f.mine:
        if user.can_manage_tickets:
            # Do analista: as que ele executa e as da fila dele (responsável).
            conds.append(or_(Ticket.assignee_id == user.id, Ticket.owner_id == user.id))
        elif user.is_staff:
            conds.append(schedule.works_on(user.id))
        else:
            conds.append(Ticket.requester_id == user.id)
    if f.unassigned:
        conds.append(Ticket.assignee_id.is_(None))
    if f.sla_breached:
        conds.append(breached_clause(now))
    if f.violation_pending:
        conds.append(violation_pending_clause(now))
    if f.q and f.q.strip():
        conds.append(search_clause(f.q))
    if f.number is not None:
        conds.append(Ticket.number == f.number)
    if f.created_from is not None:
        conds.append(Ticket.created_at >= _day_start(f.created_from))
    if f.created_to is not None:
        conds.append(Ticket.created_at < _day_start(f.created_to + timedelta(days=1)))
    if f.scheduled_from is not None:
        conds.append(Ticket.scheduled_start >= _day_start(f.scheduled_from))
    if f.scheduled_to is not None:
        conds.append(Ticket.scheduled_start < _day_start(f.scheduled_to + timedelta(days=1)))
    if f.resolved_from is not None or f.resolved_to is not None:
        # Resolvida nesses dias: houve a resolução no período, mesmo se a OS foi reaberta depois.
        # É a conta dos rankings dos relatórios (reports._technicians), e o atalho abre esta lista.
        when: list[ColumnElement[bool]] = []
        if f.resolved_from is not None:
            when.append(TicketEvent.created_at >= _day_start(f.resolved_from))
        if f.resolved_to is not None:
            when.append(TicketEvent.created_at < _day_start(f.resolved_to + timedelta(days=1)))
        conds.append(
            exists().where(
                TicketEvent.ticket_id == Ticket.id,
                TicketEvent.event_type == TicketEventType.STATUS_CHANGED,
                TicketEvent.to_value == TicketStatus.RESOLVED.value,
                *when,
            )
        )
    if f.tag:
        names = {tag_rules.tag_key(name) for name in f.tag} - {""}
        if names:
            conds.append(has_any_tag(names))
    if f.ids is not None:
        conds.append(Ticket.id.in_(f.ids))
    return conds


def _day_start(day: date) -> datetime:
    """Começo do dia no fuso da operação (a OS aberta às 23h do dia 9 é do dia 9)."""
    return datetime.combine(day, time.min, tzinfo=ZoneInfo(settings.TIMEZONE))


def has_any_tag(keys: set[str]) -> ColumnElement[bool]:
    """A OS tem alguma destas etiquetas (`keys` já na forma de tag_rules.tag_key). A lista e a
    tela inicial usam a mesma regra (o número da tela é o total da lista)."""
    tag = (
        func.jsonb_array_elements(Ticket.tags)
        .table_valued(column("value", JSONB), joins_implicitly=True)
        .alias("tag")
    )
    name = func.lower(func.regexp_replace(func.btrim(tag.c.value["name"].astext), r"\s+", " ", "g"))
    return exists(select(tag.c.value).where(name.in_(sorted(keys))))


_has_any_tag = has_any_tag  # nome antigo


def orphan_owner_ids() -> Select[tuple[uuid.UUID]]:
    """Analistas responsáveis que não são mais da gestão (desativados ou com outro papel)."""
    return select(User.id).where(
        or_(User.is_active.is_(False), User.role.not_in(TICKET_MANAGER_ROLES))
    )


async def list_tickets(
    db: AsyncSession,
    user: User,
    f: TicketFilters,
    *,
    page: int,
    page_size: int,
    order_by: str,
) -> tuple[list[Ticket], int]:
    conds = filter_conditions(user, f, utcnow())
    total = await db.scalar(select(func.count()).select_from(Ticket).where(*conds)) or 0
    stmt = (
        select(Ticket)
        .options(*list_noload("service_type"))  # coluna "Tipo de OS" da lista de atividades
        .where(*conds)
        .order_by(*_list_ordering(f, order_by))
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return list(await db.scalars(stmt)), total


# ------------------------------------------------------------------ exportação

EXPORT_LIMIT = 20_000
EXPORT_COLUMNS = (
    "Identificador",
    "Etiquetas",
    "Data do agendamento",
    "Cliente",
    "Localização",
    "Cidade",
    "Situação",
    "Técnico",
    "Tipo de OS",
    "Escopo",
    "Analista",
    "Criada em",
)
# Começo de célula que a planilha leria como fórmula (injeção de fórmula no CSV).
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# Marca de UTF-8 no início do arquivo: sem ela o Excel em português abre os acentos errados.
CSV_BOM = "﻿"


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(_FORMULA_START) else text


def _local_text(value: datetime | None) -> str:
    """dd/mm/aaaa HH:MM no fuso da operação."""
    if value is None:
        return ""
    return value.astimezone(ZoneInfo(settings.TIMEZONE)).strftime("%d/%m/%Y %H:%M")


async def export_csv(db: AsyncSession, user: User, f: TicketFilters, *, order_by: str) -> str:
    """A lista de atividades em CSV para a planilha (Excel em português): UTF-8 com BOM, separado
    por ";", com os filtros e a ordem da lista e até 20.000 linhas (as primeiras na ordem pedida).

    Só as colunas que a planilha mostra, numa consulta só. Cliente, loja, técnico, analista e tipo
    entram por apelido: os filtros da lista têm subconsultas nas mesmas tabelas.
    """
    customer, location = aliased(Customer), aliased(Location)
    assignee, owner = aliased(User), aliased(User)
    service_type = aliased(ServiceType)
    stmt = (
        select(
            Ticket.number,
            Ticket.tags,
            Ticket.scheduled_start,
            customer.name,
            location.name,
            location.city,
            location.state,
            Ticket.service_address,
            Ticket.status,
            assignee.name,
            service_type.name,
            Ticket.title,
            Ticket.description,
            owner.name,
            Ticket.created_at,
        )
        .select_from(Ticket)
        .outerjoin(customer, customer.id == Ticket.customer_id)
        .outerjoin(location, location.id == Ticket.location_id)
        .outerjoin(assignee, assignee.id == Ticket.assignee_id)
        .outerjoin(owner, owner.id == Ticket.owner_id)
        .outerjoin(service_type, service_type.id == Ticket.service_type_id)
        .where(*filter_conditions(user, f, utcnow()))
        .order_by(*_list_ordering(f, order_by))
        .limit(EXPORT_LIMIT)
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(EXPORT_COLUMNS)
    for (
        number,
        tags,
        scheduled_start,
        customer_name,
        location_name,
        city,
        state,
        service_address,
        status,
        technician,
        service_type_name,
        title,
        description,
        analyst,
        created_at,
    ) in (await db.execute(stmt)).all():
        tag_names = ", ".join(
            str(tag["name"]) for tag in tags or [] if isinstance(tag, dict) and tag.get("name")
        )
        place = f"{city}/{state}" if city and state else city
        values = (
            number,
            tag_names,
            _local_text(scheduled_start),
            customer_name,
            location_name or service_address,
            place,
            STATUS_INFO[status].label,
            technician,
            service_type_name,
            (description or "").strip() or title,
            analyst,
            _local_text(created_at),
        )
        writer.writerow([_cell(value) for value in values])
    return CSV_BOM + buffer.getvalue()


# ------------------------------------------------------------------ improdutiva

UNPRODUCTIVE_FROM = (S.ASSIGNED, S.SCHEDULED, S.EN_ROUTE, S.IN_PROGRESS)


async def _rescheduled_after(db: AsyncSession, ticket: Ticket, moment: datetime) -> bool:
    """A central mexeu na agenda da OS depois de `moment` (agendou ou trocou a data)."""
    events = await db.scalars(
        select(TicketEvent).where(
            TicketEvent.ticket_id == ticket.id,
            TicketEvent.created_at > moment,
            TicketEvent.event_type.in_((TicketEventType.STATUS_CHANGED, TicketEventType.UPDATED)),
        )
    )
    for ev in events:
        if ev.event_type == TicketEventType.STATUS_CHANGED and ev.to_value == S.SCHEDULED.value:
            return True
        if ev.event_type == TicketEventType.UPDATED and "scheduled_start" in (
            (ev.data or {}).get("changes") or {}
        ):
            return True
    return False


# A visita que deu errado começou (saída ou início do atendimento) há no máximo isto.
VISIT_WINDOW = timedelta(hours=12)
_FIELD_RUN = (S.EN_ROUTE.value, S.IN_PROGRESS.value)


def _pressed_at(ev: TicketEvent) -> datetime:
    """Quando apertaram o botão: a hora do aparelho (ação feita offline) ou a do servidor."""
    raw = (ev.data or {}).get("declared_at")
    if isinstance(raw, str):
        with contextlib.suppress(ValueError):
            return datetime.fromisoformat(raw)
    return ev.created_at


async def _visit_began(db: AsyncSession, ticket: Ticket, now: datetime) -> datetime | None:
    """Início da ida a campo mais recente (a sequência de "Em deslocamento"/"Em atendimento" das
    últimas 12 h), mesmo que a central já tenha tirado a OS de campo ao remarcar."""
    events = await db.scalars(
        select(TicketEvent)
        .where(
            TicketEvent.ticket_id == ticket.id,
            TicketEvent.event_type == TicketEventType.STATUS_CHANGED,
            TicketEvent.created_at >= now - VISIT_WINDOW,
        )
        .order_by(TicketEvent.created_at.desc())
    )
    began: datetime | None = None
    for ev in events:
        if ev.to_value in _FIELD_RUN:
            began = _pressed_at(ev)
        elif began is not None:
            break
    return began


def _local_day(value: datetime) -> date:
    return value.astimezone(ZoneInfo(settings.TIMEZONE)).date()


async def _keeps_new_schedule(
    db: AsyncSession, ticket: Ticket, now: datetime, pressed: datetime | None
) -> bool:
    """A agenda atual já é a nova (a central remarcou, avisada pelo grupo) e não a da visita que
    deu errado, então fica:
    - improdutiva feita offline (`pressed`, a hora do botão): a central mexeu na agenda depois;
    - na hora: com o técnico em campo, a central remarcou para outro dia.
    """
    start = ticket.scheduled_start
    if start is None or start <= now:
        return False
    if pressed is not None and await _rescheduled_after(db, ticket, pressed):
        return True
    if _local_day(start) <= _local_day(pressed or now):
        return False
    began = await _visit_began(db, ticket, now)
    return began is not None and await _rescheduled_after(db, ticket, began)


async def register_unproductive(
    db: AsyncSession,
    ticket: Ticket,
    payload: TicketUnproductive,
    actor: User,
    *,
    declared_at: datetime | None = None,
) -> Ticket:
    """O técnico foi e não atendeu (cliente ausente, sem acesso...). A OS volta para
    "Atribuído" sem agenda, para ser reagendada, e a ocorrência fica contada e no histórico.

    Se a central já remarcou (avisada pelo grupo) antes de a improdutiva chegar, offline ou com o
    técnico ainda em campo, a nova data fica e a OS segue "Agendado"; só a ocorrência é contada.
    """
    check_version(ticket, payload.expected_version)
    is_assignee = actor.role == UserRole.TECHNICIAN and ticket.assignee_id == actor.id
    if not (actor.can_manage_tickets or is_assignee):
        raise PermissionDenied("Só o técnico responsável ou a gestão registra a visita improdutiva")
    if ticket.status not in UNPRODUCTIVE_FROM:
        raise WorkflowError(
            "Só uma OS atribuída, agendada, em deslocamento ou em atendimento "
            "tem visita improdutiva"
        )
    reason = await db.get(UnproductiveReason, payload.reason_id)
    if reason is None or not reason.is_active:
        raise WorkflowError("Motivo de visita improdutiva inválido")
    now = utcnow()
    # As atividades antes do evento (a montagem pelo histórico lê os de antes).
    await ticket_activities.prepare(db, ticket, now)
    evidence = _declared(declared_at, ticket, now)
    keep_schedule = await _keeps_new_schedule(db, ticket, now, declared_at if evidence else None)
    # O momento da visita que deu errado (R4): a hora do aparelho aceita; sem ela, o início da
    # última ida a campo quando a agenda nova ficou; senão, agora.
    visit_at = now
    if evidence and declared_at is not None:
        visit_at = declared_at
    elif keep_schedule:
        visit_at = await _visit_began(db, ticket, now) or now
    data: dict[str, Any] = {
        "reason_id": str(reason.id),
        "reason": reason.name,
        "responsibility": reason.responsibility.value,
        "from_status": ticket.status.value,
    }
    if ticket.assignee_id:
        # Quem perdeu a visita (o elo dele conta com motivo de responsabilidade do técnico),
        # também quando a central registra por ele.
        data["technician_id"] = str(ticket.assignee_id)
    if ticket.scheduled_start is not None and not keep_schedule:
        data["previous_schedule"] = ticket.scheduled_start.isoformat()  # a agenda que saiu
    if payload.latitude is not None and payload.longitude is not None:
        data.update(latitude=payload.latitude, longitude=payload.longitude)
        data.update(_distance_to_store(ticket, payload.latitude, payload.longitude))
    data.update(evidence)
    record_event(
        db,
        ticket,
        actor,
        TicketEventType.UNPRODUCTIVE_VISIT,
        from_value=ticket.status.value,
        to_value=reason.name[:64],
        note=payload.note,
        data=data,
        now=now,
    )
    ticket.unproductive_count = (ticket.unproductive_count or 0) + 1
    ticket.last_unproductive_at = now
    if not keep_schedule:
        ticket.scheduled_start = None
        ticket.scheduled_end = None
    if ticket.arrived_at is None:
        await field_rules.recompute_arrival_due(db, ticket, await field_rules.rules(db))
    # A atividade com a agenda já decidida e antes da mudança de status (R4).
    await ticket_activities.on_unproductive(
        db, ticket, actor, now=now, data=data, visit_at=visit_at
    )
    target = S.SCHEDULED if keep_schedule else S.ASSIGNED
    if ticket.status != target:
        await _change_status(
            db,
            ticket,
            target,
            actor,
            now=now,
            note=f"Visita improdutiva: {reason.name}",
            data={"unproductive": True},
        )
    else:
        queue_event(db, "updated", ticket, actor, {"fields": ["unproductive"]})
    return ticket


async def _check_project(
    db: AsyncSession, project_id: uuid.UUID | None, actor: User
) -> uuid.UUID | None:
    """Marcar a OS como de projeto é decisão da gestão (muda valores e equipe)."""
    if project_id is None:
        return None
    if not actor.can_manage_tickets:
        raise PermissionDenied("Só a gestão vincula a OS a um projeto")
    if await db.get(Project, project_id) is None:
        raise WorkflowError("Projeto não encontrado")
    return project_id
