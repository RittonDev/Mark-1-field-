"""Elo por pontos (Etapa 2): a abertura pelo histórico de atendimentos (services/level_opening.py).

A página "Abertura do elo" (Configurações › Elo) lê a simulação (`LevelOpeningOut`), os atendimentos
recebidos com a situação de cada um (`LevelOpeningRecordsPage`), revisa as exceções
(`LevelOpeningReviewIn`) e ativa (`LevelOpeningActivateIn`, com a impressão que a tela mostrou).
Depois da ativação, tudo vem do registro congelado. Só a central lê (Configurações e Técnicos):
técnico e cliente nunca recebem pontos.
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.enums import (
    ActivityResult,
    ActivitySource,
    LevelTier,
    OpeningDecision,
    OpeningExceptionKind,
    OpeningRecordStatus,
    OperationalStatus,
)
from app.schemas.common import Page, Ref
from app.schemas.level_rules import LevelCountBands, LevelPointsBands, LevelRulesMissing

# Até quantos atendimentos uma revisão leva de uma vez.
REVIEW_MAX = 1000
# A página dos atendimentos (a planilha busca de 5.000 em 5.000).
PAGE_SIZE_MAX = 5000
FINGERPRINT_LENGTH = 16

RecordFilter = Literal["pending", "reviewed", "counted", "included", "excluded", "all"]
ReviewDecision = Literal["count", "exclude", "clear"]


class LevelOpeningTicketRef(BaseModel):
    """A OS do atendimento. `hidden`: OS de outra fila (quem pede vê só a própria fila), sem id e
    sem código."""

    id: uuid.UUID | None = None
    code: str | None = None
    hidden: bool = False


class LevelOpeningFailedTicket(BaseModel):
    ticket: LevelOpeningTicketRef


class LevelOpeningPreparation(BaseModel):
    """O histórico das atividades: OS por montar (`pending`), OS na base (`total`) e as que
    falharam (`failed`, as primeiras por id em `failed_tickets`)."""

    pending: int
    total: int
    failed: int
    failed_tickets: list[LevelOpeningFailedTicket]


class LevelOpeningRules(BaseModel):
    """As regras da abertura. Com as 13 aprovadas (`approved`), os valores que valem; senão, os de
    agora, e `missing` como em GET /level-rules."""

    approved: bool
    missing: LevelRulesMissing
    count_bands: LevelCountBands
    points_bands: LevelPointsBands
    opening_bonus: int


class LevelOpeningTierTotal(BaseModel):
    tier: LevelTier
    technicians: int
    opening_points: int


class LevelOpeningTotals(BaseModel):
    technicians: int
    tiers: list[LevelOpeningTierTotal]


class LevelOpeningCounted(BaseModel):
    """Os considerados: `by_default` (contam sozinhos) + `by_review` (contados na revisão)."""

    total: int
    by_default: int
    by_review: int


class LevelOpeningKindCount(BaseModel):
    kind: OpeningExceptionKind
    count: int


class LevelOpeningReconciliation(BaseModel):
    """Recebidos = considerados + revisados para não contar + a revisar (por motivo)."""

    received: int
    counted: LevelOpeningCounted
    excluded: int
    pending: list[LevelOpeningKindCount]


class LevelOpeningContext(BaseModel):
    """A base: OS, OS com atendimento concluído e as atividades por resultado."""

    tickets: int
    tickets_with_completed: int
    activities: int
    results: dict[ActivityResult, int]


class LevelOpeningTechnician(BaseModel):
    """Um técnico (todos com papel técnico, de qualquer situação e acesso): os considerados
    (creditados a ele), os a revisar (exceções da atividade dele), como auxiliar e a contagem de
    hoje (`file_count`, o atendimento das Estatísticas até o corte), a categoria e a abertura."""

    technician: Ref
    email: str
    operational_status: OperationalStatus
    counted: int
    pending: int
    helper: int
    file_count: int
    tier: LevelTier
    opening_points: int


class LevelOpeningRepeatedTechnician(BaseModel):
    technician: Ref
    counted: int


class LevelOpeningRepeatedName(BaseModel):
    """Cadastros de técnico com o mesmo nome (sem acento nem maiúsculas)."""

    name: str
    technicians: list[LevelOpeningRepeatedTechnician]


class LevelOpeningOut(BaseModel):
    """GET /level-opening (e a resposta da ativação). Inativo: a simulação, com o corte = agora;
    com OS por montar (`preparation.pending` > 0), sem técnicos, totais, conciliação, contexto nem
    impressão. Ativo: o registro da ativação."""

    active: bool
    activated_at: datetime | None
    activated_by: Ref | None
    activation_enabled: bool
    can_edit: bool
    cutoff: datetime
    rules: LevelOpeningRules
    preparation: LevelOpeningPreparation
    fingerprint: str | None
    totals: LevelOpeningTotals | None
    reconciliation: LevelOpeningReconciliation | None
    context: LevelOpeningContext | None
    technicians: list[LevelOpeningTechnician]
    repeated_names: list[LevelOpeningRepeatedName]


class LevelOpeningReviewOut(BaseModel):
    """A revisão do atendimento. Na OS de outra fila, sem o motivo. `stale`: a situação do
    atendimento mudou depois dela (não vale; vale a situação de agora)."""

    decision: OpeningDecision
    reason: str | None
    technician: Ref | None
    by: Ref
    at: datetime
    stale: bool


class LevelOpeningRecordOut(BaseModel):
    """Um atendimento concluído recebido na abertura: a situação (`status`), o motivo da exceção
    (`kind`, null quando conta por padrão) e quem recebe o atendimento (`credited`)."""

    activity_id: uuid.UUID
    ticket: LevelOpeningTicketRef
    seq: int
    technician: Ref | None
    technician_name: str | None
    credited: Ref | None
    finished_at: datetime
    source: ActivitySource
    kind: OpeningExceptionKind | None
    status: OpeningRecordStatus
    review: LevelOpeningReviewOut | None


class LevelOpeningRecordsPage(Page[LevelOpeningRecordOut]):
    """Uma página dos atendimentos, com a contagem por motivo (com a situação e o técnico do
    filtro, sem o filtro de motivo) para os chips."""

    kinds: list[LevelOpeningKindCount]


class LevelOpeningPrepareIn(BaseModel):
    """POST /level-opening/prepare: `retry_failed` devolve as OS que falharam à fila antes do
    bloco."""

    retry_failed: bool = False


class LevelOpeningPrepareOut(BaseModel):
    pending: int
    total: int
    failed: int


class LevelOpeningReviewIn(BaseModel):
    """POST /level-opening/reviews (tudo ou nada): "Contar", "Não contar" ou "Voltar ao padrão"
    (`clear`, sem motivo) nos atendimentos. `technician_id`: o técnico escolhido no "Contar" (sem
    técnico identificável, responsável que não é técnico ou nome repetido). `duplicate`: confirma
    contar para quem já tem atendimento considerado na OS. `seen`: a revisão que a tela mostrou de
    cada um (`decided_at` ou null)."""

    activity_ids: list[uuid.UUID] = Field(min_length=1, max_length=REVIEW_MAX)
    decision: ReviewDecision
    technician_id: uuid.UUID | None = None
    reason: str | None = None
    duplicate: bool = False
    seen: dict[uuid.UUID, datetime | None] = Field(default_factory=dict)

    @field_validator("activity_ids")
    @classmethod
    def _no_repeats(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("Atendimento repetido no pedido")
        return value


class LevelOpeningReviewResult(BaseModel):
    updated: int


class LevelOpeningActivateIn(BaseModel):
    """POST /level-opening/activate: a impressão da simulação que a tela mostrou."""

    fingerprint: str = Field(min_length=1, max_length=64)
