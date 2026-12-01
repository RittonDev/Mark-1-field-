"""Elo por pontos (Etapa 2): as atividades montadas pelo histórico da OS (as marcas e os lotes).

Toda OS que existia na migração e2a4c6e8f0b1 (e toda que o importador do Field Control cria) ganha a
marca em ticket_activity_backfill; a OS criada pela API nasce com atividades e nunca é marcada. A
montagem de uma OS (`build_marked`) reivindica a marca num SAVEPOINT (DELETE ... RETURNING: duas
montagens da mesma OS nunca rodam juntas), monta e grava; a que falha volta ao SAVEPOINT (a marca
volta), ganha `failed_at` e `error` (só o tipo do erro e o nome da restrição, sem dado), vai para o
log e não segura nada: o `prepare` da operação não tenta de novo, o lote pula e os ganchos não mexem
nas atividades dela até `retry_failed`. A montagem nunca lança pontos.

Quem monta: o `prepare` de cada escrita na OS e o GET das atividades (services/ticket_activities.py,
com a linha da OS travada), os blocos de `prepare_block` e o job "Atividades do histórico" (por
último em app.main._JOBS). A montagem em si (`build_activities`: FC, nativas e mistas) usa a mesma
máquina dos ganchos (`ticket_activities.Row`, `Facts`, as regras e `save_rows`), sem despachar os
efeitos.
"""

import logging
import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.errors import constraint_name, retryable
from app.models import Ticket, TicketActivityBackfill
from app.models.ticket_activity import ERROR_MAX

log = logging.getLogger(__name__)

MarkState = Literal["none", "pending", "failed"]

# A marca sem falha, reivindicada por quem vai montar (some de quem chegar depois).
CLAIM = text(
    "DELETE FROM ticket_activity_backfill WHERE ticket_id = :id AND failed_at IS NULL"
    " RETURNING ticket_id"
)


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
    (40P01, 40001) sobe: a operação inteira é repetida, e a marca fica como estava."""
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


async def build_activities(db: AsyncSession, ticket: Ticket, now: datetime) -> None:
    """Monta e grava as atividades da OS pelo histórico (eventos de `created_at < now`; "a OS" é a
    de antes da operação): o Field Control, as nativas e as mistas (contrato da Etapa 2, §2.4)."""
    raise NotImplementedError("montagem pelo histórico: B1b")


async def prepare_block(db: AsyncSession, *, size: int = 100) -> int:
    """Um bloco de até `size` OS marcadas (sem falha), travadas com SKIP LOCKED, montadas e
    gravadas; devolve quantas montou."""
    return 0


async def run_job(db: AsyncSession) -> int:
    """O job "Atividades do histórico": blocos em sessões próprias, até o limite ou o tempo;
    devolve quantas OS montou."""
    return 0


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
