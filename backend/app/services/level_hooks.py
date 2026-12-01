"""Elo por pontos (Etapa 2): os efeitos das atividades no livro de pontos.

Os ganchos das atividades (services/ticket_activities.py) despacham os efeitos da máquina para
cá, cada um no seu SAVEPOINT, depois de gravar as linhas: `on_completed` (efeito "concluída", R2)
e `on_corrected` (efeito "corrigida", R1). Erro de regra do livro (CodedError) ou do banco desfaz
só o efeito e vai para o log; impasse e falha de serialização sobem (a operação é repetida).
`level_rules.approve` chama `recategorize` (faixas de pontos aprovadas com o elo ativo) e o ganho e
a correção chamam `ensure_opening` (abertura de quem chega depois da ativação).

Travas, nesta ordem: a linha da OS (o `prepare` da operação), a compartilhada das regras e os
técnicos (`level-points:{id}`, em ordem de id). Todo efeito pega a compartilhada ANTES de ler se o
elo está ativo, também com o elo inativo: inativo, só pega a trava, lê o documento e sai. Assim a
ativação (que pega a exclusiva) espera as conclusões em curso, e a conclusão que esperou a ativação
lê o elo já ativo: toda conclusão ou entra na contagem da abertura ou ganha depois, nunca as duas e
nunca nenhuma.

Os efeitos nunca rodam numa montagem pelo histórico.
"""

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import LevelEntryKind, OpeningRecordStatus, UserRole
from app.models import LevelOpeningRecord, Ticket, TicketActivity, User
from app.schemas.ticket import format_ticket_code
from app.services import level_ledger, level_rules
from app.services.errors import CodedError

log = logging.getLogger(__name__)

K = LevelEntryKind

COMPLETION_REASON = "Atendimento concluído: {code} · atividade {seq}"
CORRECTION_REASON = "Correção do técnico da atividade {seq} da {code}"
RECATEGORIZATION_REASON = "Faixas de pontos aprovadas: {text}"
# Os atendimentos do registro da abertura que contam para o técnico creditado.
CONSIDERED = (OpeningRecordStatus.COUNTED, OpeningRecordStatus.INCLUDED)


def completion_occurrence(activity_id: uuid.UUID, technician_id: uuid.UUID | None) -> str:
    """A ocorrência do ganho: uma por atividade e técnico (corrigida para outro técnico, a dele é
    outra; de volta, a geração seguinte da primeira)."""
    return f"completion:{activity_id}:{technician_id}"


async def _active_rules(db: AsyncSession) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """A trava compartilhada das regras e, depois dela, o documento: (documento, valores que
    valem) com o elo ativo; None inativo (o efeito sai sem mais nada)."""
    await level_rules.lock_shared(db)
    doc = await level_rules.load(db)
    if not level_rules.is_active(doc):
        return None
    return doc, level_rules.effective(doc)


async def _technician(db: AsyncSession, user_id: uuid.UUID | None) -> User | None:
    """O usuário com papel técnico (de qualquer situação e acesso); None para quem não é."""
    if user_id is None:
        return None
    user = await db.get(User, user_id)
    if user is None or user.role != UserRole.TECHNICIAN:
        return None
    return user


def _completion_reason(ticket: Ticket, activity: TicketActivity) -> str:
    return COMPLETION_REASON.format(code=format_ticket_code(ticket.number), seq=activity.seq)


async def on_completed(
    db: AsyncSession, ticket: Ticket, activity: TicketActivity, now: datetime
) -> None:
    """Atendimento concluído: o ganho do técnico da atividade (com o elo ativo). Trava
    compartilhada → ativo → técnico da atividade com papel técnico → atividade com chegada (sem
    chegada não ganha: fica para a fila da Etapa 3) → ganho aprovado maior que 0 → trava do técnico
    → abertura de quem ainda não tem → o lançamento ("completion:{atividade}:{técnico}", Sistema,
    com a OS e a atividade). O mesmo lançamento repetido é ignorado."""
    rules = await _active_rules(db)
    if rules is None:
        return
    technician = await _technician(db, activity.technician_id)
    if technician is None or activity.arrived_at is None:
        return
    gain = rules[1].get("completion_gain")
    if isinstance(gain, bool) or not isinstance(gain, int) or gain <= 0:
        return
    await level_ledger.lock(db, technician.id)
    await ensure_opening(db, technician)
    try:
        await level_ledger.post(
            db,
            technician,
            kind=K.COMPLETION,
            points=gain,
            reason=_completion_reason(ticket, activity),
            occurrence=completion_occurrence(activity.id, technician.id),
            actor=None,
            ticket_id=ticket.id,
            activity_id=activity.id,
        )
    except CodedError as exc:
        if exc.code != "LEVEL_DUPLICATE":
            raise


async def on_corrected(
    db: AsyncSession,
    ticket: Ticket,
    activity: TicketActivity,
    old_id: uuid.UUID | None,
    new_id: uuid.UUID | None,
    actor: User | None,
    now: datetime,
) -> None:
    """O técnico de uma atividade concluída mudou de `old_id` para `new_id`: o estorno do ganho
    do antigo e o lançamento para o novo (com o elo ativo). Trava compartilhada → ativo → os dois
    técnicos em ordem de id → o ganho que vale do antigo (sem ele, concluída antes da ativação ou
    ganho 0: nada) → o estorno ("Correção do técnico da atividade 2 da OS-000123", quem corrigiu;
    vale mesmo que o antigo não seja mais técnico) → o novo com papel técnico: a abertura dele, se
    falta, e o ganho com os pontos da regra do original. O novo sem papel técnico (da gestão) ou
    sem ninguém: só o estorno. De volta ao antigo, o ganho dele entra na geração seguinte."""
    if await _active_rules(db) is None:
        return
    for technician_id in sorted({i for i in (old_id, new_id) if i is not None}):
        await level_ledger.lock(db, technician_id)
    if old_id is None:
        return
    entry = await level_ledger.valid_entry(db, completion_occurrence(activity.id, old_id))
    if entry is None:
        return
    if actor is None:
        # O estorno pede autor (quem corrigiu); a correção sempre vem de alguém.
        log.warning("Elo: a correção da atividade %s chegou sem autor", activity.id)
        return
    code = format_ticket_code(ticket.number)
    await level_ledger.reverse(
        db, entry.id, reason=CORRECTION_REASON.format(seq=activity.seq, code=code), actor=actor
    )
    technician = await _technician(db, new_id)
    if technician is None:
        return
    await ensure_opening(db, technician)
    points = entry.rule_points if entry.rule_points is not None else entry.points
    await level_ledger.post(
        db,
        technician,
        kind=K.COMPLETION,
        points=points,
        reason=_completion_reason(ticket, activity),
        occurrence=completion_occurrence(activity.id, technician.id),
        actor=actor,
        ticket_id=ticket.id,
        activity_id=activity.id,
    )


async def recategorize(
    db: AsyncSession, doc: dict[str, Any], version: int, actor: User | None
) -> None:
    """Faixas de pontos aprovadas com o elo ativo: a categoria de quem mudou de faixa. Cada usuário
    com papel técnico e saldo cuja categoria pelas faixas novas é outra ganha a recategorização (0
    pontos, "recategorization:{versão}:{técnico}", "Faixas de pontos aprovadas: {texto}", quem
    aprovou), em ordem de id, com as regras novas. Quem não tem mais papel técnico fica como está.
    Roda dentro de `level_rules.approve`, com a trava exclusiva das regras e o documento já gravado
    (flush)."""
    if not level_rules.is_active(doc):
        return
    effective = level_rules.effective(doc)
    bands = effective.get("points_bands")
    if not isinstance(bands, Mapping):
        return
    ids = list(
        await db.scalars(select(User.id).where(User.role == UserRole.TECHNICIAN).order_by(User.id))
    )
    found = await level_ledger.balances(db, ids)
    text = level_rules.value_text("points_bands", {"points_bands": bands}) or ""
    for technician_id in sorted(found):
        balance = found[technician_id]
        if level_rules.tier_for_balance(bands, balance.points) == balance.tier:
            continue
        technician = await db.get(User, technician_id)
        if technician is None:
            continue
        await level_ledger.post(
            db,
            technician,
            kind=K.RECATEGORIZATION,
            points=0,
            reason=RECATEGORIZATION_REASON.format(text=text),
            occurrence=f"recategorization:{version}:{technician_id}",
            actor=actor,
            rules=(doc, effective),
        )


async def opening_count(db: AsyncSession, technician_id: uuid.UUID) -> int:
    """Os atendimentos do registro da abertura (congelado na ativação) creditados ao técnico e
    considerados (contam ou contados na revisão); sem registro, 0."""
    found = await db.scalar(
        select(func.count())
        .select_from(LevelOpeningRecord)
        .where(
            LevelOpeningRecord.credited_id == technician_id,
            LevelOpeningRecord.status.in_(CONSIDERED),
        )
    )
    return int(found or 0)


async def ensure_opening(db: AsyncSession, technician: User) -> None:
    """Abertura de quem chega depois da ativação (com as travas já pegas por quem chama: a
    compartilhada das regras e a do técnico). Lê o saldo depois da trava; sem lançamento, abre
    com a contagem do registro congelado (`opening_count`; sem registro, 0 = Bronze), sem recontar
    o histórico de agora (o técnico, o papel e a situação da OS de agora não entram; corrigir a
    abertura é da Etapa 5)."""
    if await level_ledger.current(db, technician.id) is not None:
        return
    count = await opening_count(db, technician.id)
    await level_ledger.open_balance(db, technician, count, None)
