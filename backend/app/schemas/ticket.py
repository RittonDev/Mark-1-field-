import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, BaseModel, Field, computed_field, model_validator

from app.core.config import settings
from app.core.enums import (
    AssetType,
    Impact,
    Responsibility,
    SlaStatus,
    TicketEventType,
    TicketPriority,
    TicketSource,
    TicketStatus,
    TicketType,
    Urgency,
)
from app.db.base import utcnow
from app.schemas.common import ORMModel, Ref, TagOut
from app.schemas.expense import ExpenseOut
from app.schemas.forms import TicketFormAdd, TicketFormOut
from app.schemas.part_request import PartRequestOut
from app.schemas.payout import MyPayout, PayoutOut
from app.schemas.user import UserRef
from app.services import field as field_rules
from app.services.durations import actual_seconds
from app.services.sla import compute_sla_status
from app.services.sla import resolution_breached as sla_resolution_breached
from app.services.sla import response_breached as sla_response_breached


def format_ticket_code(number: int) -> str:
    return f"{settings.TICKET_PREFIX}-{number:06d}"


def assume_local(value: datetime) -> datetime:
    """Data e hora sem fuso (integração, planilha, script) é a hora da operação (Brasília), não
    UTC: sem isso o horário ficava 3 h deslocado ou a comparação com o banco dava erro 500.
    Tudo sai em UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo(settings.TIMEZONE))
    return value.astimezone(UTC)


# Data e hora recebida pela API (a web e o app mandam com fuso; sem fuso, vale Brasília).
LocalDatetime = Annotated[datetime, AfterValidator(assume_local)]

# Escopo nas listas (coluna da lista de atividades e exportação de até 500 por página): só o
# começo. A OS completa (TicketDetail) traz o texto inteiro.
SCOPE_PREVIEW = 300


def scope_preview(text: str) -> str:
    text = text.strip()
    return text if len(text) <= SCOPE_PREVIEW else text[: SCOPE_PREVIEW - 1].rstrip() + "…"


class ViolationReasonRef(ORMModel):
    id: uuid.UUID
    name: str
    responsibility: Responsibility


class ServiceTypeRef(ORMModel):
    id: uuid.UUID
    name: str
    estimated_minutes: int


class CategoryRef(ORMModel):
    id: uuid.UUID
    name: str
    full_name: str


class ProjectRef(ORMModel):
    id: uuid.UUID
    number: int
    name: str

    @computed_field  # type: ignore[prop-decorator]
    @property
    def code(self) -> str:
        return f"PRJ-{self.number:04d}"


class LocationRef(ORMModel):
    id: uuid.UUID
    name: str
    code: str | None
    document: str | None
    address_line: str | None
    city: str | None
    state: str | None
    latitude: float | None
    longitude: float | None
    contact_name: str | None
    contact_phone: str | None


class AssetRef(ORMModel):
    id: uuid.UUID
    name: str
    asset_type: AssetType
    brand: str | None
    model: str | None
    serial_number: str | None
    asset_tag: str | None
    ip_address: str | None


ArrivalStatus = Literal["met", "late", "at_risk", "pending"]
OnsiteStatus = Literal["ok", "warning", "over"]


class TicketListItem(ORMModel):
    id: uuid.UUID
    number: int
    title: str
    status: TicketStatus
    priority: TicketPriority
    type: TicketType
    source: TicketSource
    category: CategoryRef | None
    customer: Ref | None
    location: LocationRef | None
    assignee: UserRef | None
    # Analista responsável (a fila dele), separado de quem executa (assignee).
    owner: UserRef | None = None
    # Outros técnicos da visita, além do responsável.
    helpers: list[UserRef] = []
    # Nº do chamado no sistema do cliente.
    client_reference: str | None = None
    team: Ref | None
    project: ProjectRef | None = None
    requester_name: str | None
    scheduled_start: datetime | None
    scheduled_end: datetime | None
    response_due_at: datetime | None
    resolution_due_at: datetime | None
    first_response_at: datetime | None
    resolved_at: datetime | None
    sla_paused_at: datetime | None
    # Prazo de solução encerrado antes da conclusão (na OS migrada, a visita com que o Field
    # Control deu o prazo como cumprido, no prazo ou fora dele): o relógio de solução para aí.
    resolution_sla_met_at: datetime | None = None
    # Visitas improdutivas: a OS voltou para reagendar (contador para relatórios e a lista).
    unproductive_count: int = 0
    last_unproductive_at: datetime | None = None
    sla_paused_seconds: int
    created_at: datetime
    updated_at: datetime
    version: int
    # Regras de campo: prazo de chegada (4h nas capitais) e tempo de técnico na loja (4h).
    arrival_due_at: datetime | None = None
    arrived_at: datetime | None = None
    # Fim do trecho atual na loja (a cada entrada em atendimento, o que sobrou das horas).
    onsite_due_at: datetime | None = None
    onsite_warning_at: datetime | None = Field(default=None, exclude=True)
    # Base do tempo na loja já usado (a OS completa traz os dois na resposta). O início da visita
    # em curso vai também nas listas: o tempo na loja conta da entrada atual, não da 1ª chegada.
    work_seconds: int = Field(default=0, exclude=True)
    work_started_at: datetime | None = None
    # Outras OS no mesmo local nos últimos 30 dias (preenchido nas listagens e na fila).
    recurrence_30d: int = 0
    # Etiquetas (ex.: "Avulso", "Faturamento Matriz").
    tags: list[TagOut] = []
    # Tipo de OS e escopo (colunas opcionais da lista de atividades). Nas listas o escopo vem
    # cortado; a OS completa redefine os dois campos (texto inteiro).
    service_type: ServiceTypeRef | None = None
    description: Annotated[str, AfterValidator(scope_preview)] = ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def code(self) -> str:
        return format_ticket_code(self.number)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def onsite_used_minutes(self) -> int | None:
        """Tempo de técnico na loja já usado no chamado, somando as visitas (em minutos)."""
        if self.arrived_at is None:
            return None
        return actual_seconds(self.work_seconds, self.work_started_at, utcnow()) // 60

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sla_status(self) -> SlaStatus:
        return compute_sla_status(self)  # type: ignore[arg-type]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def arrival_status(self) -> ArrivalStatus | None:
        return field_rules.arrival_status(self, utcnow())  # type: ignore[return-value]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def onsite_status(self) -> OnsiteStatus | None:
        return field_rules.onsite_status(self, utcnow())  # type: ignore[return-value]


class RecurrenceItem(ORMModel):
    id: uuid.UUID
    number: int
    title: str
    status: TicketStatus
    created_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def code(self) -> str:
        return format_ticket_code(self.number)


class TicketRecurrence(BaseModel):
    """Reincidência: outras OS no mesmo local nos últimos 30 dias."""

    count_30d: int
    previous: list[RecurrenceItem]


class AcceptedOffer(BaseModel):
    """A oferta aceita pelo responsável atual da OS (só a gestão; sem o valor, que é de
    Pagamentos): quando ele aceitou e quando abriu o escopo no app (null: app antigo)."""

    accepted_at: datetime
    scope_read_at: datetime | None


class LinkedRequestRef(ORMModel):
    """A solicitação do portal vinculada à OS pela integração: `{id, code}`."""

    id: uuid.UUID
    number: int = Field(exclude=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def code(self) -> str:
        return format_ticket_code(self.number)


class ReportLinkOut(BaseModel):
    """Link público do relatório da OS concluída (para o cliente)."""

    token: str
    path: str
    url: str
    created_at: datetime | None
    views: int
    last_viewed_at: datetime | None


class TicketDetail(TicketListItem):
    description: str
    impact: Impact
    urgency: Urgency
    asset: AssetRef | None
    requester: UserRef | None
    requester_contact: str | None
    service_address: str | None
    # Recado para o técnico: com quem falar, acesso, o que levar.
    visit_note: str | None = None
    created_by: UserRef | None
    closed_at: datetime | None
    cancelled_at: datetime | None
    reopen_count: int
    resolution_notes: str | None
    service_type: ServiceTypeRef | None
    # Estimada: copiada do tipo na abertura (ou informada). Real: tempo em "Em atendimento".
    estimated_minutes: int | None
    work_seconds: int
    work_started_at: datetime | None

    # Motivo de violação, um por relógio de SLA.
    response_violation_reason: ViolationReasonRef | None
    resolution_violation_reason: ViolationReasonRef | None
    violation_note: str | None

    # Formulários anexados pela gestão e assinatura do responsável no local.
    forms: list[TicketFormOut] = []
    signature_required: bool = False
    signer_name: str | None = None
    signer_role: str | None = None
    signed_at: datetime | None = None
    signature_attachment_id: uuid.UUID | None = None
    # Custos extras: a gestão lança; o técnico só vê; o solicitante não recebe.
    expenses: list[ExpenseOut] = []
    # Pedidos de peça do técnico (peça só entra com orçamento aprovado).
    part_requests: list[PartRequestOut] = []
    # Valor de cada técnico na OS: a gestão vê todos; o técnico, só o dele (my_payout).
    payouts: list[PayoutOut] = []
    my_payout: MyPayout | None = None
    # Ofertas da OS esperando o técnico responder (pendentes no prazo): toda a gestão vê o número;
    # a lista com os valores (GET /tickets/{id}/offers) é de Pagamentos. O técnico recebe 0.
    open_offers: int = 0
    # O prazo mais próximo entre essas ofertas (null se nenhuma tem prazo): sem rotina de
    # vencimento, a web relê a OS nesse horário. O técnico recebe null.
    next_offer_expires_at: datetime | None = None
    # A oferta aceita pelo responsável atual (toda a gestão vê; sem valor): a OS com técnico não
    # mostra mais as ofertas, e "Escopo lido às HH:MM" fica aqui. Null sem ela; o técnico recebe
    # null.
    accepted_offer: AcceptedOffer | None = None
    # Só na tela da OS: outras OS no mesmo local nos últimos 30 dias.
    recurrence: TicketRecurrence | None = None
    # OS migrada (Field Control): valores, itens, solicitação original e arquivos. Só a equipe.
    legacy: dict[str, Any] | None = None
    # Integração no formato do Field Control (2026-12-01): o "Prazo" (data), o id externo, as
    # coordenadas que vieram na OS, o acordo de atendimento, o tipo de atividade e a solicitação do
    # portal vinculada. O técnico recebe null no prazo, no id externo, no acordo e na solicitação.
    deadline_at: date | None = None
    external_id: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    service_agreement: Ref | None = None
    task_type: Ref | None = None
    request_ticket: LinkedRequestRef | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def response_breached(self) -> bool:
        return sla_response_breached(self)  # type: ignore[arg-type]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def resolution_breached(self) -> bool:
        return sla_resolution_breached(self)  # type: ignore[arg-type]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def violation_reason_pending(self) -> bool:
        """Resolvida com prazo violado e sem motivo informado: falta justificar."""
        if self.status not in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
            return False
        return (self.response_breached and self.response_violation_reason is None) or (
            self.resolution_breached and self.resolution_violation_reason is None
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def actual_minutes(self) -> int:
        """Duração real em minutos (inclui o atendimento em andamento)."""
        return actual_seconds(self.work_seconds, self.work_started_at, utcnow()) // 60

    # Preenchido pela API conforme o papel do usuário logado.
    allowed_transitions: list[TicketStatus] = []
    can_edit: bool = False
    can_assign: bool = False
    # Só para a gestão: link do relatório para o cliente (existe com a OS concluída).
    report_link: ReportLinkOut | None = None


class TicketCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=20000)
    type: TicketType = TicketType.INCIDENT
    impact: Impact = Impact.MEDIUM
    urgency: Urgency = Urgency.MEDIUM
    # Se omitida, calculada pela matriz impacto x urgência.
    priority: TicketPriority | None = None
    source: TicketSource = TicketSource.WEB
    category_id: uuid.UUID | None = None
    customer_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    asset_id: uuid.UUID | None = None
    requester_id: uuid.UUID | None = None
    requester_name: str | None = Field(default=None, max_length=160)
    requester_contact: str | None = Field(default=None, max_length=160)
    service_address: str | None = Field(default=None, max_length=255)
    # Nº do chamado do cliente e o recado da visita para o técnico.
    client_reference: str | None = Field(default=None, max_length=80)
    visit_note: str | None = Field(default=None, max_length=5000)
    service_type_id: uuid.UUID | None = None
    estimated_minutes: int | None = Field(default=None, gt=0, le=60 * 24 * 7)
    team_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    assignee_id: uuid.UUID | None = None
    # Outros técnicos da visita (só a gestão escolhe).
    helper_ids: list[uuid.UUID] = Field(default_factory=list, max_length=6)
    # Analista responsável (só a gestão escolhe). Sem informar: quem abre assume (vai para a
    # fila dele). null explícito: fica sem analista, para alguém assumir depois.
    owner_id: uuid.UUID | None = None
    scheduled_start: LocalDatetime | None = None
    scheduled_end: LocalDatetime | None = None
    # Agendar mesmo com o técnico ocupado no horário (a API recusa com 409 sem isso).
    allow_conflict: bool = False
    # Etiquetas da OS. Sem informar (ou null): as automáticas da abertura (as da OS de projeto,
    # com `project_id`). Uma lista, mesmo vazia, vale como está (a web manda a que o analista vê).
    tags: list[TagOut] | None = Field(default=None, max_length=20)
    # Formulários, gravados junto com a OS e na ordem da lista. Sem informar (ou null): os ligados
    # ao tipo de OS e à categoria. Uma lista, mesmo vazia, vale como está (a Nova OS manda a que o
    # analista vê). O portal não usa.
    forms: list[TicketFormAdd] | None = Field(default=None, max_length=20)
    # Só com `forms`: os modelos ligados ao tipo de OS ou à categoria que o analista desmarcou.
    # Ficam de fora (created.data.forms_left_out) e não entram sozinhos depois; os ligados que não
    # vieram em nenhuma das duas listas (a tela não conhecia o vínculo) entram como automáticos.
    # Sem informar (ou null), com `forms`: todos os ligados fora da lista ficam de fora (a Nova OS
    # anterior a este campo).
    forms_left_out: list[uuid.UUID] | None = Field(default=None, max_length=20)
    # "Prazo" da OS (uma data, separada dos prazos de resposta e solução do SLA). Opcional.
    deadline_at: date | None = None


# Campos que a OS sempre tem: null na edição é recusado com uma mensagem clara.
_REQUIRED_ON_UPDATE = {
    "title": "O título não pode ficar vazio",
    "type": "O tipo não pode ficar vazio",
    "impact": "O impacto não pode ficar vazio",
    "urgency": "A urgência não pode ficar vazia",
    "priority": "A prioridade não pode ficar vazia",
}


class TicketUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=20000)
    type: TicketType | None = None
    impact: Impact | None = None
    urgency: Urgency | None = None
    priority: TicketPriority | None = None
    category_id: uuid.UUID | None = None
    customer_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    asset_id: uuid.UUID | None = None
    requester_name: str | None = Field(default=None, max_length=160)
    requester_contact: str | None = Field(default=None, max_length=160)
    service_address: str | None = Field(default=None, max_length=255)
    client_reference: str | None = Field(default=None, max_length=80)
    visit_note: str | None = Field(default=None, max_length=5000)
    service_type_id: uuid.UUID | None = None
    estimated_minutes: int | None = Field(default=None, gt=0, le=60 * 24 * 7)
    team_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    # Só a gestão: troca os outros técnicos da visita (lista completa; [] tira todos).
    helper_ids: list[uuid.UUID] | None = Field(default=None, max_length=6)
    # Só a gestão: transfere a OS para a fila de outro analista (null tira da fila).
    owner_id: uuid.UUID | None = None
    # Só a gestão: troca o técnico no mesmo salvamento da agenda (null tira o técnico). O
    # conflito de horário é conferido uma vez, com o técnico e a agenda finais.
    assignee_id: uuid.UUID | None = None
    # Novo início sem fim: o fim vem da estimativa da OS.
    scheduled_start: LocalDatetime | None = None
    scheduled_end: LocalDatetime | None = None
    # Só a gestão: exigir (ou dispensar) a assinatura do responsável no local.
    signature_required: bool | None = None
    # Só a gestão: o que foi feito (descrição da conclusão) e as etiquetas, a qualquer momento.
    resolution_notes: str | None = Field(default=None, max_length=20000)
    tags: list[TagOut] | None = Field(default=None, max_length=20)
    # Os nomes das etiquetas que o editor carregou. Com eles, `tags` vale como diferença (o que
    # entrou e o que saiu) sobre as etiquetas de agora: não se perde o que a automação ou o lote
    # mudou nesse meio-tempo (essas mudanças não mexem na versão da OS). Sem eles, `tags`
    # substitui a lista inteira.
    tags_base: list[Annotated[str, Field(max_length=100)]] | None = Field(
        default=None, max_length=40
    )
    expected_version: int | None = None
    allow_conflict: bool = False
    # "Prazo" da OS: omitido mantém, null apaga.
    deadline_at: date | None = None

    @model_validator(mode="after")
    def _required_stay_filled(self) -> "TicketUpdate":
        """null em campo que a OS sempre tem é recusado (antes virava erro 500 ou um 409 que não
        dizia o que houve); descrição null vira texto vazio."""
        for name, text in _REQUIRED_ON_UPDATE.items():
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(text)
        if "description" in self.model_fields_set and self.description is None:
            self.description = ""
        return self


class TicketAssign(BaseModel):
    """`assignee_id = null` remove o analista (a OS volta para a fila)."""

    assignee_id: uuid.UUID | None
    team_id: uuid.UUID | None = None
    note: str | None = Field(default=None, max_length=2000)
    expected_version: int | None = None
    allow_conflict: bool = False


class TicketTransition(BaseModel):
    to_status: TicketStatus
    note: str | None = Field(default=None, max_length=5000)
    resolution_notes: str | None = Field(default=None, max_length=20000)
    scheduled_start: LocalDatetime | None = None
    scheduled_end: LocalDatetime | None = None
    # Geolocalização do técnico no momento da mudança (check-in de campo).
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    expected_version: int | None = None
    # Ao resolver uma OS com prazo violado, o motivo de cada relógio (só a central informa).
    response_violation_reason_id: uuid.UUID | None = None
    resolution_violation_reason_id: uuid.UUID | None = None
    violation_note: str | None = Field(default=None, max_length=2000)
    allow_conflict: bool = False


class TicketTimesIn(BaseModel):
    """Correção dos horários reais pela central (o técnico nunca mexe no horário).

    Só os campos informados mudam. `work_minutes` é o tempo de atendimento; sem ele, ao mexer no
    início ou no término, vale a soma dos trechos em "Em atendimento" (pausas e o tempo entre
    visitas ficam de fora). O motivo fica no histórico.
    """

    en_route_at: LocalDatetime | None = None  # saída para o local
    arrived_at: LocalDatetime | None = None  # início do atendimento (chegada)
    resolved_at: LocalDatetime | None = None  # término (conclusão)
    work_minutes: int | None = Field(default=None, ge=0, le=60 * 24 * 14)
    reason: str = Field(min_length=3, max_length=500)
    expected_version: int | None = None


class CommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=10000)
    is_internal: bool = False


class CommentOut(ORMModel):
    id: uuid.UUID
    ticket_id: uuid.UUID
    author: UserRef | None
    body: str
    is_internal: bool
    created_at: datetime


class EventOut(ORMModel):
    id: uuid.UUID
    ticket_id: uuid.UUID
    actor: UserRef | None
    event_type: TicketEventType
    from_value: str | None
    to_value: str | None
    note: str | None
    data: dict[str, Any] | None
    created_at: datetime


class WorklogCreate(BaseModel):
    description: str = Field(min_length=1, max_length=5000)
    started_at: LocalDatetime
    ended_at: LocalDatetime | None = None
    minutes: int | None = Field(default=None, gt=0, le=24 * 60)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def _duration(self) -> "WorklogCreate":
        if self.ended_at is None and self.minutes is None:
            raise ValueError("Informe o fim ou a duração")
        if self.ended_at is not None and self.ended_at <= self.started_at:
            raise ValueError("O fim deve ser depois do início")
        return self


class WorklogOut(ORMModel):
    id: uuid.UUID
    ticket_id: uuid.UUID
    user: UserRef | None
    description: str
    started_at: datetime
    ended_at: datetime | None
    minutes: int
    latitude: float | None
    longitude: float | None
    created_at: datetime


class AttachmentOut(ORMModel):
    id: uuid.UUID
    ticket_id: uuid.UUID
    filename: str
    content_type: str
    size_bytes: int
    kind: str
    description: str | None = None
    # Arquivo migrado ainda no armazenamento de origem (Field Control): sem tamanho conhecido.
    external: bool = False
    form_id: uuid.UUID | None = None
    field_id: str | None = None
    uploaded_by: UserRef | None
    created_at: datetime
    download_url: str | None = None


class AttachmentUpdate(BaseModel):
    """Legenda do anexo (vazio apaga)."""

    description: str | None = Field(default=None, max_length=500)


class TicketViolationUpdate(BaseModel):
    """Justificar (ou corrigir) a violação de SLA, inclusive com a OS já fechada."""

    response_violation_reason_id: uuid.UUID | None = None
    resolution_violation_reason_id: uuid.UUID | None = None
    violation_note: str | None = Field(default=None, max_length=2000)


class TicketFilters(BaseModel):
    status: list[TicketStatus] | None = None
    priority: list[TicketPriority] | None = None
    type: TicketType | None = None
    source: TicketSource | None = None
    assignee_id: uuid.UUID | None = None
    # Técnico que atuou: o atual, quem foi junto ou quem já foi o responsável (OS antigas).
    technician_id: uuid.UUID | None = None
    team_id: uuid.UUID | None = None
    customer_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    service_type_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    asset_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    owner_id: uuid.UUID | None = None
    no_owner: bool = False
    q: str | None = None
    mine: bool = False
    unassigned: bool = False
    open_only: bool = False
    sla_breached: bool = False
    violation_pending: bool = False
    # Lista de atividades (como no Field Control): o nº exato, a abertura e o agendamento por dia
    # (no fuso da operação, dias inclusive) e as etiquetas (qualquer uma delas).
    number: int | None = None
    created_from: date | None = None
    created_to: date | None = None
    scheduled_from: date | None = None
    scheduled_to: date | None = None
    # Resolvida nesses dias (o evento da resolução), como os rankings dos relatórios contam.
    resolved_from: date | None = None
    resolved_to: date | None = None
    tag: list[str] | None = None
    # Exportação: só as OS escolhidas.
    ids: list[uuid.UUID] | None = None


class TicketBulkTags(BaseModel):
    """Etiquetas em lote (lista de atividades): inclui `add` e tira `remove` nas OS escolhidas."""

    ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    add: list[TagOut] = Field(default_factory=list, max_length=20)
    remove: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _something_to_change(self) -> "TicketBulkTags":
        def key(name: str) -> str:
            return " ".join(name.split()).lower()

        added = [key(t.name) for t in self.add]
        removed = [key(n) for n in self.remove]
        if "" in added or "" in removed:
            raise ValueError("Informe o nome de cada etiqueta")
        if any(len(name) > 60 for name in added):
            raise ValueError("Nome da etiqueta com no máximo 60 caracteres")
        if not added and not removed:
            raise ValueError("Escolha as etiquetas para incluir ou tirar")
        if set(added) & set(removed):
            raise ValueError("A mesma etiqueta não pode ser incluída e tirada de uma vez")
        return self


class BulkTagsResult(BaseModel):
    """Quantas OS mudaram (as que já estavam assim ficam de fora)."""

    updated: int


class TicketUnproductive(BaseModel):
    """Visita improdutiva: o técnico foi e não conseguiu atender. A OS volta para reagendar."""

    reason_id: uuid.UUID
    note: str | None = Field(default=None, max_length=2000)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    expected_version: int | None = None
