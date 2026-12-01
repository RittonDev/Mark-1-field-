"""Rótulos pt-BR dos enums, servidos em /meta para web e mobile."""

from enum import StrEnum

from app.core.enums import (
    ActivityResult,
    ArrivalSource,
    AssetType,
    Impact,
    LevelEntryKind,
    LevelTier,
    OpeningDecision,
    OpeningExceptionKind,
    OpeningRecordStatus,
    Responsibility,
    TicketSource,
    TicketType,
    Urgency,
    UserRole,
    ViolationScope,
)

ROLE_LABELS = {
    UserRole.ADMIN: "Administrador",
    UserRole.SUPERVISOR: "Supervisor",
    UserRole.ANALYST: "Analista",
    UserRole.TECHNICIAN: "Técnico de campo",
    UserRole.REQUESTER: "Solicitante",
}

TYPE_LABELS = {
    TicketType.INCIDENT: "Incidente (corretiva)",
    TicketType.SERVICE_REQUEST: "Requisição de serviço",
    TicketType.PREVENTIVE: "Manutenção preventiva",
    TicketType.INSTALLATION: "Instalação",
}

SOURCE_LABELS = {
    TicketSource.WEB: "Portal web",
    TicketSource.MOBILE: "App mobile",
    TicketSource.EMAIL: "E-mail",
    TicketSource.PHONE: "Telefone",
    TicketSource.WHATSAPP: "WhatsApp",
    TicketSource.MONITORING: "Monitoramento",
    TicketSource.PORTAL: "Portal do cliente",
    TicketSource.INTEGRATION: "Integração",
}

ASSET_TYPE_LABELS = {
    AssetType.PRINTER: "Impressora",
    AssetType.DESKTOP: "Computador",
    AssetType.NOTEBOOK: "Notebook",
    AssetType.SERVER: "Servidor",
    AssetType.SWITCH: "Switch",
    AssetType.ROUTER: "Roteador",
    AssetType.ACCESS_POINT: "Access point",
    AssetType.FIREWALL: "Firewall",
    AssetType.CAMERA: "Câmera (CFTV)",
    AssetType.DVR_NVR: "DVR / NVR",
    AssetType.PHONE: "Telefone / ramal",
    AssetType.OTHER: "Outro",
}

RESPONSIBILITY_LABELS = {
    Responsibility.INTERNAL: "Interna",
    Responsibility.CUSTOMER: "Cliente",
    Responsibility.THIRD_PARTY: "Terceiro / fornecedor",
    Responsibility.TECHNICIAN: "Técnico",
}

# Elo do técnico (os textos que o servidor monta em services/technician_levels.py).
LEVEL_TIER_LABELS = {
    LevelTier.BRONZE: "Bronze",
    LevelTier.SILVER: "Prata",
    LevelTier.GOLD: "Ouro",
    LevelTier.DIAMOND: "Diamante",
}

# Tipo do lançamento no livro de pontos do elo (= LEVEL_ENTRY_KIND em lib/constants.ts). Só a
# central: fora do /meta, que o app também lê.
LEVEL_ENTRY_KIND_LABELS = {
    LevelEntryKind.OPENING: "Abertura",
    LevelEntryKind.COMPLETION: "Atendimento concluído",
    LevelEntryKind.ON_TIME: "Chegada dentro do SLA",
    LevelEntryKind.LATE: "Chegada fora do SLA",
    LevelEntryKind.ABANDONMENT: "Abandono confirmado",
    LevelEntryKind.REWORK_FAILURE: "Retorno com falha confirmada",
    LevelEntryKind.ADJUSTMENT: "Ajuste excepcional",
    LevelEntryKind.REVERSAL: "Estorno",
    LevelEntryKind.RECATEGORIZATION: "Recategorização",
}

# Elo por pontos, Etapa 2 (= ACTIVITY_RESULT, ARRIVAL_SOURCE, OPENING_EXCEPTION, OPENING_DECISION e
# OPENING_RECORD_STATUS em lib/constants.ts, letra por letra). Só a central: fora do /meta.
ACTIVITY_RESULT_LABELS = {
    ActivityResult.OPEN: "Em aberto",
    ActivityResult.COMPLETED: "Concluída",
    ActivityResult.UNPRODUCTIVE: "Improdutiva",
    ActivityResult.RESCHEDULED: "Remarcada",
    ActivityResult.REASSIGNED: "Técnico trocado",
    ActivityResult.CANCELLED: "Cancelada",
    ActivityResult.UNFINISHED: "Sem desfecho",
}

ARRIVAL_SOURCE_LABELS = {
    ArrivalSource.APP: "Pelo app",
    ArrivalSource.APP_OFFLINE: "Pelo app sem internet",
    ArrivalSource.CENTRAL: "Pela central",
    ArrivalSource.FIELDCONTROL: "Field Control",
}

OPENING_EXCEPTION_LABELS = {
    OpeningExceptionKind.NO_TECHNICIAN: "Sem técnico identificável",
    OpeningExceptionKind.NOT_TECHNICIAN: "Responsável não é técnico",
    OpeningExceptionKind.CANCELLED_TICKET: "OS cancelada",
    OpeningExceptionKind.NO_ARRIVAL: "Concluída sem chegada",
    OpeningExceptionKind.DUPLICATE: "Mesmo técnico de novo na OS",
}

OPENING_DECISION_LABELS = {
    OpeningDecision.COUNT: "Contar",
    OpeningDecision.EXCLUDE: "Não contar",
}

OPENING_RECORD_STATUS_LABELS = {
    OpeningRecordStatus.COUNTED: "Conta",
    OpeningRecordStatus.INCLUDED: "Contada na revisão",
    OpeningRecordStatus.EXCLUDED: "Não conta",
    OpeningRecordStatus.PENDING: "A revisar",
}

VIOLATION_SCOPE_LABELS = {
    ViolationScope.RESPONSE: "1ª resposta",
    ViolationScope.RESOLUTION: "Solução",
    ViolationScope.BOTH: "Resposta e solução",
}

LEVEL_LABELS = {"high": "Alta", "medium": "Média", "low": "Baixa"}


def as_options(labels: dict[StrEnum, str]) -> list[dict[str, str]]:
    return [{"value": k.value, "label": v} for k, v in labels.items()]


def enum_options() -> dict[str, list[dict[str, str]]]:
    return {
        "ticket_types": as_options(TYPE_LABELS),  # type: ignore[arg-type]
        "sources": as_options(SOURCE_LABELS),  # type: ignore[arg-type]
        "asset_types": as_options(ASSET_TYPE_LABELS),  # type: ignore[arg-type]
        "roles": as_options(ROLE_LABELS),  # type: ignore[arg-type]
        "responsibilities": as_options(RESPONSIBILITY_LABELS),  # type: ignore[arg-type]
        "violation_scopes": as_options(VIOLATION_SCOPE_LABELS),  # type: ignore[arg-type]
        "impacts": [{"value": i.value, "label": LEVEL_LABELS[i.value]} for i in Impact],
        "urgencies": [{"value": u.value, "label": LEVEL_LABELS[u.value]} for u in Urgency],
    }
