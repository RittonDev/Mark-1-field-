"""Atividades da OS (a visita), na aba "Atividades" do editor (GET /tickets/{id}/activities).

Outra coisa que "Atividades do dia" (schemas/activities.py): aquela é derivada na hora, uma linha
por OS; esta é gravada, uma linha por visita (services/ticket_activities.py).
"""

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.core.enums import ActivityResult, ActivitySource, ArrivalSource, UserRole
from app.schemas.common import Ref


class TicketActivityOut(BaseModel):
    """Uma atividade da OS, na ordem (`seq`). `technician`: o responsável dela (com cadastro);
    `technician_name`: só no Field Control sem técnico achado. `times_corrected`: {"en_route" |
    "arrival" | "finished": [antigo, novo]} (ISO) dos campos que a central corrigiu.
    `technician_role`: o papel de agora do cadastro de `technician` (nulo sem cadastro): a gestão
    também atende (o analista que assume a OS, o autor de escritório do Field Control), e a aba só
    leva à ficha de técnico com "technician"."""

    id: uuid.UUID
    seq: int
    source: ActivitySource
    external_ref: str | None
    technician: Ref | None
    technician_name: str | None
    helpers: list[Ref]
    scheduled_start: datetime | None
    scheduled_end: datetime | None
    en_route_at: datetime | None
    en_route_declared_at: datetime | None
    arrived_at: datetime | None
    arrived_declared_at: datetime | None
    arrival_source: ArrivalSource | None
    arrival_distance_m: int | None
    finished_at: datetime | None
    finished_declared_at: datetime | None
    result: ActivityResult
    reason: str | None
    opened_at: datetime
    corrected_from: Ref | None
    corrected_at: datetime | None
    corrected_by: Ref | None
    times_corrected: dict[str, list[str]] | None
    times_corrected_at: datetime | None
    technician_role: UserRole | None
