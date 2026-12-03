"""Elo por pontos (Etapa 2): a atividade (a visita) da OS e as marcas do histórico.

ticket_activities (`TicketActivity`): uma linha por visita, na ordem da OS (`seq`, "Atividade 2").
O fluxo da OS mantém as linhas (services/ticket_activities.py: a montagem antes de cada escrita e os
ganchos nos pontos únicos de escrita); o histórico (FC e nativas) é montado em lotes
(services/ticket_activities_history.py). Invariante: OS aberta com técnico tem exatamente uma
atividade em aberto, dele (uq_ticket_activities_open garante a "uma"). Ninguém muda `ticket_id` nem
`seq`, e nenhuma atividade é apagada (só pelo CASCADE da OS). As FKs de usuário são SET NULL, como o
responsável da OS; a do livro de pontos para cá é RESTRICT (models/level_points.py).

ticket_activity_backfill (`TicketActivityBackfill`): a OS que ainda vai montar as atividades pelo
histórico. A migração marca toda OS que já existe e o importador do Field Control marca as que
cria; a OS criada pela API nasce com atividades e nunca é marcada. A montagem reivindica a marca
(DELETE ... RETURNING) num SAVEPOINT; a que falha volta com `failed_at` e `error` (só o tipo do
erro e o nome da restrição, sem dado).

A migração e2a4c6e8f0b1 tem cópias dos checks e do predicado do índice parcial
(tests/test_activities_migration.py confere).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import ActivityResult, ActivitySource, ArrivalSource
from app.db.base import Base, Timestamps, UUIDPrimaryKey, created_at_column
from app.models._types import str_enum

# Uma atividade em aberto por OS (índice único parcial).
OPEN_INDEX = "uq_ticket_activities_open"
OPEN_WHERE = "result = 'open'"

# Os checks (ck_ticket_activities_{nome}); a migração tem a mesma cópia.
CHECKS: dict[str, str] = {
    # Em aberto ⇔ sem fim.
    "finished": "(result = 'open') = (finished_at IS NULL)",
    "seq": "seq >= 1",
    # Chegada sempre com quem a marcou.
    "arrival": "(arrived_at IS NULL) = (arrival_source IS NULL)",
    # O combinado sempre com quando foi gravado.
    "schedule_set": "(scheduled_start IS NULL) = (scheduled_set_at IS NULL)",
}

EXTERNAL_REF_MAX = 80
TECHNICIAN_NAME_MAX = 160
REASON_MAX = 160
ERROR_MAX = 200


class TicketActivity(UUIDPrimaryKey, Timestamps, Base):
    """Atividade (visita) da OS. Os ganchos gravam por SQL direto (sem subir a versão da OS)."""

    __tablename__ = "ticket_activities"
    __table_args__ = (
        UniqueConstraint("ticket_id", "seq", name="uq_ticket_activities_ticket_seq"),
        Index(OPEN_INDEX, "ticket_id", unique=True, postgresql_where=text(OPEN_WHERE)),
        *(CheckConstraint(sql, name=name) for name, sql in CHECKS.items()),
    )

    ticket_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"))
    # 1, 2, 3... por OS ("Atividade 2").
    seq: Mapped[int] = mapped_column(SmallInteger)
    source: Mapped[ActivitySource] = mapped_column(str_enum(ActivitySource))
    # O id da atividade no Field Control (assigned.data.task).
    external_ref: Mapped[str | None] = mapped_column(String(EXTERNAL_REF_MAX))
    # O responsável da atividade.
    technician_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # Só no Field Control sem técnico achado: o nome do assigned.
    technician_name: Mapped[str | None] = mapped_column(String(TECHNICIAN_NAME_MAX))
    # Os auxiliares durante a atividade (sem o responsável).
    helper_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid), default=list, server_default=text("'{}'")
    )
    # O horário combinado (no Field Control, sempre nulo) e quando ele foi gravado.
    scheduled_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A 1ª saída e a 1ª chegada desta atividade: a hora do servidor e a do aparelho.
    en_route_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    en_route_declared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    arrived_declared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    arrival_source: Mapped[ArrivalSource | None] = mapped_column(str_enum(ArrivalSource))
    # A distância até a loja na chegada, em metros.
    arrival_distance_m: Mapped[int | None] = mapped_column(Integer)
    # O fim (conclusão, improdutiva, troca, remarcação, cancelamento).
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_declared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[ActivityResult] = mapped_column(str_enum(ActivityResult))
    # O motivo da improdutiva (nativa).
    reason_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("unproductive_reasons.id", ondelete="SET NULL")
    )
    reason: Mapped[str | None] = mapped_column(String(REASON_MAX))
    # Quando a atividade começou a existir.
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # A última correção do técnico de uma OS concluída.
    corrected_from_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    corrected_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # "Corrigir horários": {"en_route" | "arrival" | "finished": [antigo, novo]} (ISO; numa 2ª
    # correção do mesmo campo, o antigo continua o original).
    # none_as_null: sem correção grava NULL de verdade (não o JSON `null`), para `IS NULL` valer.
    times_corrected: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    times_corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    times_corrected_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class TicketActivityBackfill(Base):
    """A OS que ainda monta as atividades pelo histórico (a marca). Com `failed_at`, a montagem
    falhou: o lote pula, a operação segue sem mexer nas atividades e `retry_failed` limpa."""

    __tablename__ = "ticket_activity_backfill"

    ticket_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = created_at_column()
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(ERROR_MAX))
