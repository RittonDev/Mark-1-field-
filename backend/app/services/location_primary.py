"""Local principal do cliente (locations.is_primary): um por cliente.

Marcar um local como principal desmarca o anterior do mesmo cliente na mesma transação: as rotas
de Locais chamam `clear` antes de gravar o novo. A linha do cliente fica travada até o fim da
transação (duas marcações juntas no mesmo cliente esperam uma pela outra); o índice único parcial
uq_locations_primary fica de reserva.
"""

import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, Location


async def clear(
    db: AsyncSession, customer_id: uuid.UUID, *, keep: uuid.UUID | None = None
) -> None:
    """Tira a marca de principal dos locais do cliente (menos `keep`, o que vai ser marcado)."""
    await db.execute(select(Customer.id).where(Customer.id == customer_id).with_for_update())
    stmt = update(Location).where(
        Location.customer_id == customer_id, Location.is_primary.is_(True)
    )
    if keep is not None:
        stmt = stmt.where(Location.id != keep)
    await db.execute(stmt.values(is_primary=False))


async def primary_or_only(db: AsyncSession, customer_id: uuid.UUID) -> Location | None:
    """O local da OS que vem sem local: o principal ativo do cliente; sem ele, o único local
    ativo; senão, nenhum."""
    primary = await db.scalar(
        select(Location).where(
            Location.customer_id == customer_id,
            Location.is_active.is_(True),
            Location.is_primary.is_(True),
        )
    )
    if primary is not None:
        return primary
    active = list(
        await db.scalars(
            select(Location)
            .where(Location.customer_id == customer_id, Location.is_active.is_(True))
            .limit(2)
        )
    )
    return active[0] if len(active) == 1 else None
