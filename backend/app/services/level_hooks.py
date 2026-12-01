"""Elo por pontos (Etapa 2): os efeitos das atividades no livro de pontos.

Os ganchos das atividades (services/ticket_activities.py) despacham os efeitos da máquina para cá,
cada um no seu SAVEPOINT, depois de gravar as linhas: `on_completed` (efeito "concluída", R2) e
`on_corrected` (efeito "corrigida", R1). `level_rules.approve` chama `recategorize` (faixas de pontos
aprovadas com o elo ativo) e o ganho e a correção chamam `ensure_opening` (abertura de quem chega
depois da ativação).

Nesta entrega só as assinaturas, sem efeito: o corpo vem na abertura e ativação do elo (o livro só
lança com o elo ativo, e ninguém ativa antes dela). Os efeitos nunca rodam numa montagem pelo
histórico.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Ticket, TicketActivity, User


async def on_completed(
    db: AsyncSession, ticket: Ticket, activity: TicketActivity, now: datetime
) -> None:
    """Atendimento concluído: o ganho do técnico da atividade (com o elo ativo)."""
    return None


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
    do antigo e o lançamento para o novo (com o elo ativo)."""
    return None


async def recategorize(
    db: AsyncSession, doc: dict[str, Any], version: int, actor: User | None
) -> None:
    """Faixas de pontos aprovadas com o elo ativo: a categoria de quem mudou de faixa."""
    return None


async def ensure_opening(db: AsyncSession, technician: User) -> None:
    """Abertura de quem chega depois da ativação (com as travas já pegas por quem chama)."""
    return None
