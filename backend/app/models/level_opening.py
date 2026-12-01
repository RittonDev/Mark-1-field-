"""Elo por pontos (Etapa 2): a abertura pelo histórico de atendimentos (só os modelos).

level_opening_reviews (`LevelOpeningReview`): a revisão de um atendimento concluído (uma por
atividade; a nova substitui, "Voltar ao padrão" apaga). Guarda o motivo da exceção e o técnico da
atividade na hora da revisão: se mudarem, a revisão fica desatualizada. Congeladas depois da
ativação.

level_openings (`LevelOpening`): o registro da ativação (uma linha só): o corte, a impressão, as
regras usadas, os totais e a lista de técnicos da simulação.

level_opening_records (`LevelOpeningRecord`): um por atendimento recebido na ativação, com a
situação e o técnico creditado. Só INSERT. `ticket_id` é cópia sem FK (filtro e máscara de fila):
uma FK pegaria a linha da OS na ativação.

A migração e2a4c6e8f0b1 tem cópias dos checks (tests/test_activities_migration.py confere).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import OpeningDecision, OpeningExceptionKind, OpeningRecordStatus
from app.db.base import Base, UUIDPrimaryKey, created_at_column
from app.models._types import str_enum

# Os checks (ck_{tabela}_{nome}); a migração tem a mesma cópia.
REVIEW_CHECKS: dict[str, str] = {
    # Só o "Contar" escolhe o técnico.
    "technician": "decision = 'count' OR technician_id IS NULL",
    "reason": "length(btrim(reason)) > 0",
}
OPENING_CHECKS: dict[str, str] = {
    "singleton": "singleton",
}
FINGERPRINT_MAX = 32


class LevelOpeningReview(Base):
    """Revisão de um atendimento da abertura: "Contar" (para o técnico dela ou o escolhido) ou
    "Não contar", com o motivo e quem decidiu."""

    __tablename__ = "level_opening_reviews"
    __table_args__ = tuple(CheckConstraint(sql, name=name) for name, sql in REVIEW_CHECKS.items())

    activity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ticket_activities.id", ondelete="CASCADE"), primary_key=True
    )
    decision: Mapped[OpeningDecision] = mapped_column(str_enum(OpeningDecision))
    # Só no "Contar" com o técnico escolhido.
    technician_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    # O motivo da exceção na hora da revisão (null = contava por padrão).
    kind: Mapped[OpeningExceptionKind | None] = mapped_column(str_enum(OpeningExceptionKind))
    # O técnico da atividade na hora da revisão (sem FK).
    activity_technician_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    reason: Mapped[str] = mapped_column(Text)
    decided_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LevelOpening(UUIDPrimaryKey, Base):
    """O registro da ativação do elo por pontos (uma linha só)."""

    __tablename__ = "level_openings"
    __table_args__ = (
        UniqueConstraint("singleton", name="uq_level_openings_singleton"),
        *(CheckConstraint(sql, name=name) for name, sql in OPENING_CHECKS.items()),
    )

    singleton: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    activated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    activated_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    cutoff_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fingerprint: Mapped[str] = mapped_column(String(FINGERPRINT_MAX))
    # As três regras da abertura e o texto delas.
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # totals, reconciliation e context da simulação.
    totals: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # [{technician_id, counted, pending, helper, file_count, tier, opening_points}]
    technicians: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = created_at_column()


class LevelOpeningRecord(Base):
    """Um atendimento recebido na ativação, como entrou (só INSERT)."""

    __tablename__ = "level_opening_records"

    activity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ticket_activities.id", ondelete="RESTRICT"), primary_key=True
    )
    # Cópia sem FK (filtro e máscara de fila).
    ticket_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    technician_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    credited_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[OpeningRecordStatus] = mapped_column(str_enum(OpeningRecordStatus))
    kind: Mapped[OpeningExceptionKind | None] = mapped_column(str_enum(OpeningExceptionKind))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
