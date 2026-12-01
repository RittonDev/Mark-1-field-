"""Elo dos técnicos: Bronze, Prata, Ouro e Diamante pela quantidade e pela qualidade dos
atendimentos dos últimos 12 meses (na interface, o "elo" com o brasão; no código e na API,
"level").

O que conta (janela rolando de 365 dias até agora):
- Atendimento: OS resolvida ou fechada, concluída na janela, com visita (chegada registrada ou OS
  migrada do Field Control), em que o técnico foi o responsável ou outro técnico da visita. 1 por
  OS.
- Atendimento medido: o mesmo, só como responsável e só OS deste sistema. A qualidade é medida
  nele: nas OS migradas a agenda sem hora virou 08:00 e o Field Control não trouxe reaberturas nem
  os motivos das improdutivas.
- Chegada no horário combinado: medidos com agenda e chegada. Atraso é chegar mais de 30 min
  depois do horário agendado (field.SCHEDULE_TOLERANCE, a regra do "Atrasada"). OS sem agenda não
  entram (atraso de despacho é da central).
- Retorno: OS deste sistema concluída e reaberta (de resolvida ou fechada) em até 30 dias da
  conclusão. Reabrir a cancelada não conta. A OS migrada não conta nem se for concluída aqui: ela
  não entra na base da taxa (os atendimentos medidos).
- Visita perdida: visita improdutiva em OS deste sistema com motivo de responsabilidade "Técnico",
  pela classificação atual do catálogo. A base (visitas) são os medidos mais as perdidas: as duas
  pontas só com OS deste sistema.
- A central pode desconsiderar uma ocorrência, com motivo: o atraso vira chegada no horário, o
  retorno e a visita perdida deixam de contar.

Taxas só com 5 casos ou mais (abaixo disso, "ainda sem dados suficientes" e o critério conta como
cumprido). A faixa calculada é a mais alta com todos os critérios cumpridos (TIERS). Sobe na hora;
abaixo da faixa em vigor, fica 30 dias em risco e depois desce direto para a calculada.

Na central vale a fila de quem pede ("Somente a própria fila"): a ocorrência de OS de outra fila
vem sem a OS (id, código e título), sem a nota da reabertura e sem a da desconsideração, e não pode
ser desconsiderada nem voltar a contar (403 QUEUE_FORBIDDEN). Contagens, faixa e critérios
continuam com todas.

O elo é só o selo: não muda a pontuação nem a ordem das sugestões. Este módulo não importa
technicians, suggestions nem tickets no topo (eles importam este); a fila vem de tickets com import
dentro da função.

Estatísticas do técnico (stats; GET /me/stats e a ficha da central), só leitura: o atendimento sem
a janela (attended_clause: responsável ou junto hoje, schedule.works_on) dá o total desde sempre e
os 12 meses de calendário no fuso da operação; os 12 meses corridos do elo vêm de collect(), sem
gravar a conta. O Histórico de atendimentos (services/my_history.py) usa o mesmo predicado: a
lista e o total batem. A busca "técnico que atuou" da central continua com
tickets.acted_by_clause (inclui quem foi trocado antes de ir).

Arquivado na ativação do elo por pontos (services/level_opening.py): com o elo ativo, a categoria
vem do livro de pontos (services/level_ledger.py). O selo (summaries) tem a categoria do livro, o
"desde" da última troca de categoria e nunca está em risco (sem lançamento, Bronze). Meu elo e o
detalhe da central mantêm os campos, com a categoria do livro, as métricas dos 12 meses só lidas e
critérios, risco, faixas e ocorrências vazios (o detalhe ganha `archived` e `points`). Nada mais
grava a conta: refresh_if_stale, ensure_computed, mark_stale e refresh_one não gravam, refresh_all
e as desconsiderações dão 409 LEVEL_ARCHIVED (a rotina continua na lista e devolve 0).
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, String, and_, cast, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import settings
from app.core.enums import (
    LevelOccurrenceKind,
    LevelTier,
    Responsibility,
    TicketEventType,
    TicketStatus,
    UserRole,
)
from app.core.labels import LEVEL_TIER_LABELS
from app.db.base import utcnow
from app.models import Ticket, TicketEvent, UnproductiveReason, User
from app.models.technician_level import TechnicianLevel, TechnicianLevelWaiver
from app.models.ticket import ticket_helpers
from app.schemas.common import Ref
from app.schemas.technician_level import (
    CentralLevelOccurrence,
    CentralLevelTicketRef,
    LevelCriterion,
    LevelMetrics,
    LevelNext,
    LevelOccurrence,
    LevelPointsSummary,
    LevelRisk,
    LevelSummary,
    LevelTicketRef,
    LevelTierRule,
    LevelWaiverCreate,
    LevelWaiverOut,
    MyLevel,
    MyStats,
    StatsLifetime,
    StatsMonth,
    TechnicianLevelDetail,
)
from app.schemas.ticket import format_ticket_code
from app.services import field as field_rules
from app.services import level_ledger, level_rules
from app.services.errors import AccessDenied, CodedError, NotFound, WorkflowError
from app.services.schedule import HIDDEN_TITLE, works_on

log = logging.getLogger(__name__)

WINDOW = timedelta(days=365)
REWORK_WINDOW = timedelta(days=30)
LATE_TOLERANCE = field_rules.SCHEDULE_TOLERANCE
MIN_SAMPLE = 5
GRACE = timedelta(days=30)
STALE_AFTER = timedelta(hours=6)
APP_OCCURRENCES = 30
CENTRAL_OCCURRENCES = 200
UPSERT_CHUNK = 500
# Meses de calendário das Estatísticas (do mais antigo ao atual).
STATS_MONTHS = 12
# Trecho da nota da reabertura no detalhe da central.
REWORK_NOTE_MAX = 200
# Trava do Postgres (até o fim da transação) do cálculo de todos antes da lista e das sugestões.
ENSURE_LOCK = "technician-levels:ensure"
# Com o elo por pontos ativo (o elo de 12 meses arquivado).
ARCHIVED = "O elo de 12 meses foi arquivado: a categoria vem dos pontos"
ARCHIVED_RULES: tuple[str, ...] = ("A categoria muda conforme os atendimentos.",)

_RANK = {tier: index for index, tier in enumerate(LevelTier)}
_CONCLUDED = (TicketStatus.RESOLVED, TicketStatus.CLOSED)
# O mesmo predicado do índice parcial ix_ticket_events_reopened (models/ticket.py), escrito por
# extenso: o asyncpg prepara a consulta com parâmetros e o plano genérico só usa o índice parcial
# com o predicado literal.
_REOPENED = text(
    "ticket_events.event_type = 'status_changed' AND ticket_events.to_value = 'reopened'"
)

LABELS: dict[str, str] = {
    "services": "Atendimentos nos últimos 12 meses",
    "measured": "Atendimentos medidos",
    "on_time": "Chegada no horário combinado",
    "rework": "Retorno (OS reaberta em até 30 dias)",
    "lost": "Visitas perdidas por motivo do técnico",
}

_TOLERANCE_MIN = int(LATE_TOLERANCE.total_seconds() // 60)
RULES: tuple[str, ...] = (
    "Conta o que foi feito nos últimos 12 meses.",
    "Atendimento: OS concluída em que o técnico esteve, como responsável ou junto.",
    "Atendimento medido: OS concluída como responsável no Maxx Field. A qualidade é medida nele; "
    "as OS do sistema antigo contam só na quantidade.",
    f"Chegada no horário combinado: até {_TOLERANCE_MIN} min depois do horário agendado. OS sem "
    "horário agendado não entram.",
    f"Retorno: OS concluída que foi reaberta em até {REWORK_WINDOW.days} dias.",
    "Visita perdida: visita improdutiva com motivo de responsabilidade do técnico.",
    f"Com menos de {MIN_SAMPLE} casos, a taxa ainda não conta.",
    f"Ao deixar de cumprir um critério, o elo fica por mais {GRACE.days} dias. Se não voltar a "
    "cumprir, desce.",
    "Ofertas recusadas, cancelamentos e tempo na loja não contam.",
)


# ------------------------------------------------------------------ regras (sem banco)


@dataclass
class Counts:
    """Os números de um técnico na janela (depois das desconsiderações da central)."""

    services: int = 0
    measured: int = 0
    arrivals: int = 0
    late: int = 0
    reworks: int = 0
    lost: int = 0
    as_assignee: int = 0
    as_helper: int = 0
    waived: int = 0

    @property
    def on_time(self) -> int:
        return self.arrivals - self.late

    @property
    def visits(self) -> int:
        return self.measured + self.lost


@dataclass(frozen=True)
class TierRule:
    tier: LevelTier
    services: int = 0
    measured: int = 0
    on_time_pct: int | None = None  # chegada no horário: meta (mínimo, %)
    rework_pct: int | None = None  # retorno: limite (máximo, %)
    lost_pct: int | None = None  # visitas perdidas: limite (máximo, %)


# As metas ficam aqui (não em Configurações): a mesma régua para todos e mudança deliberada. A API
# devolve os números (tiers) e as telas não os repetem.
TIERS: tuple[TierRule, ...] = (
    TierRule(LevelTier.BRONZE),
    TierRule(LevelTier.SILVER, services=15, on_time_pct=80, rework_pct=10, lost_pct=8),
    TierRule(LevelTier.GOLD, services=50, measured=15, on_time_pct=90, rework_pct=5, lost_pct=4),
    TierRule(
        LevelTier.DIAMOND, services=120, measured=30, on_time_pct=95, rework_pct=3, lost_pct=2
    ),
)
RULE_BY_TIER: dict[LevelTier, TierRule] = {rule.tier: rule for rule in TIERS}


class Standing(NamedTuple):
    """A faixa em vigor: desde quando e desde quando está abaixo do critério."""

    tier: LevelTier
    since: datetime
    at_risk_since: datetime | None


def rank(tier: LevelTier) -> int:
    return _RANK[tier]


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def _on_time_ok(rule: TierRule, c: Counts) -> bool:
    if rule.on_time_pct is None or c.arrivals < MIN_SAMPLE:
        return True
    return 100 * c.on_time >= rule.on_time_pct * c.arrivals


def _rework_ok(rule: TierRule, c: Counts) -> bool:
    if rule.rework_pct is None or c.measured < MIN_SAMPLE:
        return True
    return 100 * c.reworks <= rule.rework_pct * c.measured


def _lost_ok(rule: TierRule, c: Counts) -> bool:
    if rule.lost_pct is None or c.visits < MIN_SAMPLE:
        return True
    return 100 * c.lost <= rule.lost_pct * c.visits


def meets(rule: TierRule, counts: Counts) -> bool:
    """Todos os critérios da faixa cumpridos (comparação em inteiros, sem arredondamento)."""
    return (
        counts.services >= rule.services
        and counts.measured >= rule.measured
        and _on_time_ok(rule, counts)
        and _rework_ok(rule, counts)
        and _lost_ok(rule, counts)
    )


def computed_tier(counts: Counts) -> LevelTier:
    """A faixa mais alta com todos os critérios cumpridos (o Bronze não pede nada)."""
    for rule in reversed(TIERS):
        if meets(rule, counts):
            return rule.tier
    return LevelTier.BRONZE


def apply_grace(prev: Standing | None, computed: LevelTier, now: datetime) -> Standing:
    """Carência: sobe na hora; abaixo da faixa em vigor, mantém a faixa e marca o risco; com 30
    dias seguidos abaixo, desce direto para a calculada; voltando a cumprir, o risco sai. No
    primeiro cálculo, vale a calculada (sem carência)."""
    if prev is None or rank(computed) > rank(prev.tier):
        return Standing(computed, now, None)
    if computed == prev.tier:
        return Standing(prev.tier, prev.since, None)
    if prev.at_risk_since is None:
        return Standing(prev.tier, prev.since, now)
    if now - prev.at_risk_since >= GRACE:
        return Standing(computed, now, None)
    return Standing(prev.tier, prev.since, prev.at_risk_since)


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def _count_criterion(key: str, value: int, target: int, one: str, many: str) -> LevelCriterion:
    missing = None
    if value < target:
        gap = target - value
        missing = f"Falta 1 {one}" if gap == 1 else f"Faltam {gap} {many}"
    return LevelCriterion(
        key=key,  # type: ignore[arg-type]
        label=LABELS[key],
        met=value >= target,
        enough_data=True,
        value=value,
        base=None,
        target=target,
        text=f"{value} de {target}",
        missing=missing,
    )


def _not_enough(key: str, value: int, base: int, target: int, unit: str) -> LevelCriterion:
    return LevelCriterion(
        key=key,  # type: ignore[arg-type]
        label=LABELS[key],
        met=True,
        enough_data=False,
        value=value,
        base=base,
        target=target,
        text=f"Ainda sem dados suficientes ({base} de {MIN_SAMPLE} {unit})",
        missing=None,
    )


def _on_time_criterion(c: Counts, goal: int) -> LevelCriterion:
    if c.arrivals < MIN_SAMPLE:
        return _not_enough("on_time", c.on_time, c.arrivals, goal, "chegadas")
    met = 100 * c.on_time >= goal * c.arrivals
    missing = None
    if not met:
        # x chegadas no horário seguidas: 100 * (on_time + x) >= meta * (chegadas + x).
        x = _ceil_div(goal * c.arrivals - 100 * c.on_time, max(100 - goal, 1))
        missing = (
            "Falta 1 chegada no horário" if x == 1 else f"Faltam {x} chegadas no horário seguidas"
        )
    # Para baixo: o número mostrado nunca passa da meta sem cumprir.
    pct = 100 * c.on_time // c.arrivals
    return LevelCriterion(
        key="on_time",
        label=LABELS["on_time"],
        met=met,
        enough_data=True,
        value=c.on_time,
        base=c.arrivals,
        target=goal,
        text=f"{pct}% ({c.on_time} de {c.arrivals}) · meta {goal}% ou mais",
        missing=missing,
    )


def _limit_criterion(
    key: str, value: int, base: int, limit: int, unit: str, without: str
) -> LevelCriterion:
    if base < MIN_SAMPLE:
        return _not_enough(key, value, base, limit, unit)
    met = 100 * value <= limit * base
    missing = None
    if not met:
        # y atendimentos a mais sem ocorrência: 100 * casos <= limite * (base + y).
        y = _ceil_div(100 * value - limit * base, max(limit, 1))
        noun = _plural(y, "atendimento", "atendimentos")
        missing = f"Com mais {y} {noun} sem {without}, volta ao limite"
    return LevelCriterion(
        key=key,  # type: ignore[arg-type]
        label=LABELS[key],
        met=met,
        enough_data=True,
        value=value,
        base=base,
        target=limit,
        # Para cima: o número mostrado nunca fica dentro do limite sem cumprir.
        text=f"{_ceil_div(100 * value, base)}% ({value} em {base}) · limite {limit}%",
        missing=missing,
    )


def criteria(rule: TierRule, counts: Counts) -> list[LevelCriterion]:
    """Os critérios da faixa, com o texto e o que falta (vazio no Bronze)."""
    out: list[LevelCriterion] = []
    if rule.services:
        out.append(
            _count_criterion(
                "services", counts.services, rule.services, "atendimento", "atendimentos"
            )
        )
    if rule.measured:
        out.append(
            _count_criterion(
                "measured",
                counts.measured,
                rule.measured,
                "atendimento medido",
                "atendimentos medidos",
            )
        )
    if rule.on_time_pct is not None:
        out.append(_on_time_criterion(counts, rule.on_time_pct))
    if rule.rework_pct is not None:
        out.append(
            _limit_criterion(
                "rework",
                counts.reworks,
                counts.measured,
                rule.rework_pct,
                "atendimentos medidos",
                "retorno",
            )
        )
    if rule.lost_pct is not None:
        out.append(
            _limit_criterion(
                "lost", counts.lost, counts.visits, rule.lost_pct, "visitas", "visita perdida"
            )
        )
    return out


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.TIMEZONE)


def _day(value: datetime) -> str:
    return value.astimezone(_tz()).strftime("%d/%m")


def _join(parts: list[str]) -> str:
    """ "a", "a e b", "a, b e c"."""
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " e " + parts[-1]


def risk(
    tier: LevelTier, computed: LevelTier, at_risk_since: datetime | None, counts: Counts
) -> LevelRisk | None:
    """O aviso do risco: o que deixou de cumprir e quando desce (datas no fuso da operação)."""
    if at_risk_since is None:
        return None
    failing = [c.label for c in criteria(RULE_BY_TIER[tier], counts) if not c.met]
    until = at_risk_since + GRACE
    what = _join([label[:1].lower() + label[1:] for label in failing])
    head = f"Abaixo do critério desde {_day(at_risk_since)}" + (f": {what}" if what else "")
    text_ = (
        f"{head}. Se não voltar a cumprir até {_day(until)}, passa para "
        f"{LEVEL_TIER_LABELS[computed]}."
    )
    return LevelRisk(
        since=at_risk_since, until=until, falls_to=computed, failing=failing, text=text_
    )


def tier_summary(rule: TierRule) -> str:
    if rule.on_time_pct is None:
        return "Todo técnico começa aqui."
    amount = f"{rule.services} atendimentos"
    if rule.measured:
        amount += f", {rule.measured} medidos"
    return " · ".join(
        (
            amount,
            f"chegada no horário em {rule.on_time_pct}% ou mais",
            f"retorno até {rule.rework_pct}%",
            f"visitas perdidas até {rule.lost_pct}%",
        )
    )


def tier_rules() -> list[LevelTierRule]:
    return [
        LevelTierRule(
            tier=rule.tier,
            services=rule.services,
            measured=rule.measured,
            on_time_pct=rule.on_time_pct,
            rework_pct=rule.rework_pct,
            lost_pct=rule.lost_pct,
            summary=tier_summary(rule),
        )
        for rule in TIERS
    ]


def next_rule(tier: LevelTier) -> TierRule | None:
    position = rank(tier) + 1
    return TIERS[position] if position < len(TIERS) else None


def _duration_text(minutes: int) -> str:
    """Duração: "52 min", "1h", "2h10" (o mesmo formato de home.duration_text)."""
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours}h{rest:02d}" if rest else f"{hours}h"


def late_detail(scheduled_start: datetime, arrived_at: datetime) -> str:
    seconds = (arrived_at - scheduled_start).total_seconds()
    # Atraso é passar da tolerância: nunca aparece como "30 min" por arredondamento.
    minutes = max(round(seconds / 60), _TOLERANCE_MIN + 1)
    local = scheduled_start.astimezone(_tz())
    return (
        f"Chegou {_duration_text(minutes)} depois do horário combinado "
        f"({local:%H:%M} de {local:%d/%m})"
    )


def rework_detail(concluded_at: datetime, reopened_at: datetime) -> str:
    """Dias no calendário da operação entre a conclusão e a reabertura."""
    tz = _tz()
    days = (reopened_at.astimezone(tz).date() - concluded_at.astimezone(tz).date()).days
    if days <= 0:
        return "Reaberta no mesmo dia da conclusão"
    return f"Reaberta {days} {_plural(days, 'dia', 'dias')} depois da conclusão"


def _short_note(note: str | None) -> str | None:
    note = " ".join((note or "").split())
    if not note:
        return None
    return note if len(note) <= REWORK_NOTE_MAX else note[: REWORK_NOTE_MAX - 1] + "…"


def _pct_floor(value: int, base: int) -> int | None:
    return 100 * value // base if base >= MIN_SAMPLE else None


def _pct_ceil(value: int, base: int) -> int | None:
    return _ceil_div(100 * value, base) if base >= MIN_SAMPLE else None


# ------------------------------------------------------------------ contas no banco


@dataclass
class Occurrence:
    """Uma ocorrência que pesa (ou pesaria, se desconsiderada) no elo de um técnico."""

    kind: LevelOccurrenceKind
    ref_id: uuid.UUID
    technician_id: uuid.UUID
    ticket_id: uuid.UUID
    number: int
    title: str
    at: datetime
    detail: str
    # Nota da reabertura (só a central vê).
    note: str | None = None
    waiver: TechnicianLevelWaiver | None = None


@dataclass
class Collected:
    window_start: datetime
    window_end: datetime
    counts: dict[uuid.UUID, Counts]
    # Por técnico, as mais recentes primeiro (inclusive as desconsideradas).
    occurrences: dict[uuid.UUID, list[Occurrence]]


def _as_uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def attended_clause(user_id: uuid.UUID) -> ColumnElement[bool]:
    """Atendimento do técnico, sem a janela do elo: OS resolvida ou fechada, com conclusão e com
    visita (chegada registrada ou OS migrada do Field Control), em que ele é hoje o responsável ou
    outro técnico da visita (schedule.works_on, a mesma regra de quem vê a OS no app e os dois
    primeiros ramos de tickets.acted_by_clause). O total da vida toda (Perfil e Estatísticas) e o
    Histórico de atendimentos usam este predicado: a lista e o número sempre batem. O `done` de
    collect() é este com a janela."""
    return and_(
        Ticket.status.in_(_CONCLUDED),
        Ticket.resolved_at.is_not(None),
        or_(Ticket.arrived_at.is_not(None), Ticket.legacy.is_not(None)),
        works_on(user_id),
    )


def month_key(column: Any) -> ColumnElement[str]:
    """ "AAAA-MM" no fuso da operação (às 23h30 do último dia do mês, em UTC, já é o mês
    seguinte). Use o mesmo objeto no SELECT e no GROUP BY: os parâmetros saem iguais."""
    return func.to_char(func.timezone(settings.TIMEZONE, column), "YYYY-MM")


def local_month(at: datetime) -> str:
    """O "AAAA-MM" de um instante no fuso da operação (o mesmo de month_key)."""
    return at.astimezone(_tz()).strftime("%Y-%m")


def last_months(now: datetime, count: int = STATS_MONTHS) -> list[str]:
    """Os `count` meses de calendário até o de `now` (no fuso da operação), do mais antigo ao
    atual."""
    local = now.astimezone(_tz())
    last = local.year * 12 + local.month - 1
    return [f"{i // 12:04d}-{i % 12 + 1:02d}" for i in range(last - count + 1, last + 1)]


async def collect(db: AsyncSession, now: datetime, user_id: uuid.UUID | None = None) -> Collected:
    """Os números e as ocorrências da janela: de todos os técnicos ou só de `user_id`.

    Seis consultas: responsável (contagens), junto (contagens), atrasos (lista), reaberturas (e as
    conclusões delas), visitas perdidas e desconsiderações. As de OS filtram pelo técnico quando
    há `user_id` (índices de assignee e de ticket_helpers); reaberturas e visitas perdidas são
    poucas e ficam com o técnico depois da atribuição, aqui no Python.
    """
    start = now - WINDOW
    counts: dict[uuid.UUID, Counts] = defaultdict(Counts)
    found: dict[uuid.UUID, list[Occurrence]] = defaultdict(list)

    done = (
        Ticket.status.in_(_CONCLUDED),
        Ticket.resolved_at >= start,
        Ticket.resolved_at <= now,
        or_(Ticket.arrived_at.is_not(None), Ticket.legacy.is_not(None)),
    )
    native = Ticket.legacy.is_(None)
    timed = and_(native, Ticket.scheduled_start.is_not(None), Ticket.arrived_at.is_not(None))
    is_late = and_(timed, Ticket.arrived_at > Ticket.scheduled_start + LATE_TOLERANCE)

    # 1) Como responsável: atendimentos, medidos (deste sistema) e chegadas com agenda.
    own = (
        select(
            Ticket.assignee_id,
            func.count(),
            func.count().filter(native),
            func.count().filter(timed),
        )
        .where(Ticket.assignee_id.is_not(None), *done)
        .group_by(Ticket.assignee_id)
    )
    if user_id is not None:
        own = own.where(Ticket.assignee_id == user_id)
    for tech_id, total, measured, arrivals in (await db.execute(own)).all():
        c = counts[tech_id]
        c.as_assignee, c.measured, c.arrivals = total, measured, arrivals

    # 2) Junto (outros técnicos da visita), sem contar duas vezes quem também é o responsável.
    helper = ticket_helpers.c.user_id
    joined = (
        select(helper, func.count(func.distinct(Ticket.id)))
        .join(Ticket, Ticket.id == ticket_helpers.c.ticket_id)
        .where(*done, or_(Ticket.assignee_id.is_(None), Ticket.assignee_id != helper))
        .group_by(helper)
    )
    if user_id is not None:
        joined = joined.where(helper == user_id)
    for tech_id, total in (await db.execute(joined)).all():
        counts[tech_id].as_helper = total

    # 3) Chegadas fora do horário (a lista: a central pode desconsiderar cada uma).
    late = select(
        Ticket.id,
        Ticket.number,
        Ticket.title,
        Ticket.scheduled_start,
        Ticket.arrived_at,
        Ticket.assignee_id,
    ).where(Ticket.assignee_id.is_not(None), *done, is_late)
    if user_id is not None:
        late = late.where(Ticket.assignee_id == user_id)
    for row in (await db.execute(late)).all():
        found[row.assignee_id].append(
            Occurrence(
                kind=LevelOccurrenceKind.LATE,
                ref_id=row.id,
                technician_id=row.assignee_id,
                ticket_id=row.id,
                number=row.number,
                title=row.title,
                at=row.arrived_at,
                detail=late_detail(row.scheduled_start, row.arrived_at),
            )
        )

    # 4) Retornos: reaberturas de OS deste sistema concluída, até 30 dias depois da conclusão.
    for occ in await _reworks(db, start, now):
        if user_id is None or occ.technician_id == user_id:
            found[occ.technician_id].append(occ)

    # 5) Visitas perdidas: improdutivas em OS deste sistema com motivo de responsabilidade do
    # técnico.
    for occ in await _lost_visits(db, start, now):
        if user_id is None or occ.technician_id == user_id:
            found[occ.technician_id].append(occ)

    # 6) O que a central desconsiderou.
    waivers_stmt = select(TechnicianLevelWaiver)
    if user_id is not None:
        waivers_stmt = waivers_stmt.where(TechnicianLevelWaiver.technician_id == user_id)
    waivers = {(w.technician_id, w.kind, w.ref_id): w for w in await db.scalars(waivers_stmt)}

    for tech_id, items in found.items():
        c = counts[tech_id]
        for occ in items:
            occ.waiver = waivers.get((tech_id, occ.kind, occ.ref_id))
            if occ.waiver is not None:
                c.waived += 1
            elif occ.kind == LevelOccurrenceKind.LATE:
                c.late += 1
            elif occ.kind == LevelOccurrenceKind.REWORK:
                c.reworks += 1
            else:
                c.lost += 1
        items.sort(key=lambda o: (o.at, str(o.ref_id)), reverse=True)
    for c in counts.values():
        c.services = c.as_assignee + c.as_helper
    return Collected(start, now, dict(counts), dict(found))


async def _reworks(db: AsyncSession, start: datetime, now: datetime) -> list[Occurrence]:
    """Reaberturas na janela de OS deste sistema resolvida ou fechada, ligadas à conclusão que
    reabriram (a última "resolvida" antes delas) e atribuídas: ao técnico gravado no evento (daqui
    em diante), senão ao autor da conclusão se for técnico, senão ao responsável atual.

    A OS migrada do Field Control fica fora, também a concluída aqui: a base da taxa (os
    atendimentos medidos) só tem OS deste sistema, e o retorno não pode contar sem a OS na base."""
    # Também alimenta a subconsulta das conclusões, que não junta tickets: o filtro de OS deste
    # sistema vai só na consulta principal (aqui, ele poria tickets no FROM da subconsulta).
    reopened = (
        _REOPENED,
        TicketEvent.from_value.in_([s.value for s in _CONCLUDED]),
        TicketEvent.created_at >= start,
        TicketEvent.created_at <= now,
    )
    rows = (
        await db.execute(
            select(
                TicketEvent.id,
                TicketEvent.ticket_id,
                TicketEvent.created_at,
                TicketEvent.note,
                TicketEvent.data["technician_id"].astext.label("technician"),
                Ticket.assignee_id,
                Ticket.number,
                Ticket.title,
            )
            .join(Ticket, Ticket.id == TicketEvent.ticket_id)
            .where(*reopened, Ticket.legacy.is_(None))
        )
    ).all()
    if not rows:
        return []
    # As conclusões das OS reabertas (a consulta de dentro usa a tabela sem apelido, como o
    # predicado literal do índice).
    concluded = aliased(TicketEvent, name="concluded")
    conclusions: dict[uuid.UUID, list[tuple[datetime, uuid.UUID | None, UserRole | None]]] = (
        defaultdict(list)
    )
    for ticket_id, at, actor_id, role in (
        await db.execute(
            select(concluded.ticket_id, concluded.created_at, concluded.actor_id, User.role)
            .outerjoin(User, User.id == concluded.actor_id)
            .where(
                concluded.ticket_id.in_(select(TicketEvent.ticket_id).where(*reopened)),
                concluded.event_type == TicketEventType.STATUS_CHANGED,
                concluded.to_value == TicketStatus.RESOLVED.value,
                concluded.created_at >= start - REWORK_WINDOW,
                concluded.created_at <= now,
            )
            .order_by(concluded.created_at)
        )
    ).all():
        conclusions[ticket_id].append((at, actor_id, role))

    out: list[Occurrence] = []
    for row in rows:
        before = [c for c in conclusions.get(row.ticket_id, ()) if c[0] < row.created_at]
        if not before:
            continue
        concluded_at, author_id, author_role = before[-1]
        if row.created_at - concluded_at > REWORK_WINDOW:
            continue
        tech_id = (
            _as_uuid(row.technician)
            or (author_id if author_role == UserRole.TECHNICIAN else None)
            or row.assignee_id
        )
        if tech_id is None:
            continue
        out.append(
            Occurrence(
                kind=LevelOccurrenceKind.REWORK,
                ref_id=row.id,
                technician_id=tech_id,
                ticket_id=row.ticket_id,
                number=row.number,
                title=row.title,
                at=row.created_at,
                detail=rework_detail(concluded_at, row.created_at),
                note=row.note,
            )
        )
    return out


async def _lost_visits(db: AsyncSession, start: datetime, now: datetime) -> list[Occurrence]:
    """Improdutivas na janela, em OS deste sistema, cujo motivo está hoje com responsabilidade
    "Técnico", atribuídas ao técnico gravado no evento, senão ao autor se for técnico, senão ao
    responsável atual. O motivo é comparado como texto: um reason_id fora do formato não derruba a
    conta. A OS migrada fica fora, como na base da taxa (visitas = medidos + perdidas)."""
    rows = (
        await db.execute(
            select(
                TicketEvent.id,
                TicketEvent.ticket_id,
                TicketEvent.created_at,
                TicketEvent.actor_id,
                User.role.label("actor_role"),
                TicketEvent.data["technician_id"].astext.label("technician"),
                Ticket.assignee_id,
                Ticket.number,
                Ticket.title,
                UnproductiveReason.name.label("reason"),
            )
            .join(Ticket, Ticket.id == TicketEvent.ticket_id)
            .join(
                UnproductiveReason,
                and_(
                    cast(UnproductiveReason.id, String) == TicketEvent.data["reason_id"].astext,
                    UnproductiveReason.responsibility == Responsibility.TECHNICIAN,
                ),
            )
            .outerjoin(User, User.id == TicketEvent.actor_id)
            .where(
                TicketEvent.event_type == TicketEventType.UNPRODUCTIVE_VISIT,
                TicketEvent.created_at >= start,
                TicketEvent.created_at <= now,
                Ticket.legacy.is_(None),
            )
        )
    ).all()
    out: list[Occurrence] = []
    for row in rows:
        tech_id = (
            _as_uuid(row.technician)
            or (row.actor_id if row.actor_role == UserRole.TECHNICIAN else None)
            or row.assignee_id
        )
        if tech_id is None:
            continue
        out.append(
            Occurrence(
                kind=LevelOccurrenceKind.UNPRODUCTIVE,
                ref_id=row.id,
                technician_id=tech_id,
                ticket_id=row.ticket_id,
                number=row.number,
                title=row.title,
                at=row.created_at,
                detail=f"Visita improdutiva: {row.reason}",
            )
        )
    return out


# ------------------------------------------------------------------ gravação (technician_levels)


@dataclass
class Snapshot:
    """O elo de um técnico recém-calculado: a faixa em vigor, os números e as ocorrências."""

    user_id: uuid.UUID
    standing: Standing
    computed: LevelTier
    computed_at: datetime
    window_start: datetime
    counts: Counts
    occurrences: list[Occurrence]


def _metrics_json(counts: Counts, start: datetime, end: datetime) -> dict[str, Any]:
    return {
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "services": counts.services,
        "as_assignee": counts.as_assignee,
        "as_helper": counts.as_helper,
        "measured": counts.measured,
        "arrivals": counts.arrivals,
        "late": counts.late,
        "reworks": counts.reworks,
        "lost": counts.lost,
        "waived": counts.waived,
    }


def _row(
    user_id: uuid.UUID,
    standing: Standing,
    computed: LevelTier,
    counts: Counts,
    start: datetime,
    now: datetime,
) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "tier": standing.tier,
        "computed_tier": computed,
        "tier_since": standing.since,
        "at_risk_since": standing.at_risk_since,
        "metrics": _metrics_json(counts, start, now),
        "computed_at": now,
        "created_at": now,
        "updated_at": now,
    }


async def _upsert(db: AsyncSession, rows: list[dict[str, Any]]) -> None:
    for i in range(0, len(rows), UPSERT_CHUNK):
        stmt = pg_insert(TechnicianLevel).values(rows[i : i + UPSERT_CHUNK])
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=[TechnicianLevel.user_id],
                set_={
                    key: stmt.excluded[key]
                    for key in (
                        "tier",
                        "computed_tier",
                        "tier_since",
                        "at_risk_since",
                        "metrics",
                        "computed_at",
                        "updated_at",
                    )
                },
            )
        )


async def points_doc(db: AsyncSession) -> dict[str, Any] | None:
    """O documento das regras do elo por pontos quando ele está ativo (o elo de 12 meses fica
    arquivado); None antes da ativação."""
    doc = await level_rules.load(db)
    return doc if level_rules.is_active(doc) else None


def _refuse_archived() -> CodedError:
    return CodedError(ARCHIVED, "LEVEL_ARCHIVED", 409)


async def refresh_all(db: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Recalcula o elo de todos os técnicos (também os sem acesso ao app) e devolve quantos ficaram
    em cada faixa. As linhas ficam travadas até o fim da transação (um recálculo de um técnico no
    meio espera). Com o elo por pontos ativo: 409 LEVEL_ARCHIVED (nada é gravado)."""
    if await points_doc(db) is not None:
        raise _refuse_archived()
    now = now or utcnow()
    # Sempre na ordem do id (a trava e a gravação): dois recálculos ao mesmo tempo esperam um pelo
    # outro em vez de travar em cruz.
    tech_ids = list(
        await db.scalars(select(User.id).where(User.role == UserRole.TECHNICIAN).order_by(User.id))
    )
    previous = {
        row.user_id: Standing(row.tier, row.tier_since, row.at_risk_since)
        for row in (
            await db.execute(
                select(
                    TechnicianLevel.user_id,
                    TechnicianLevel.tier,
                    TechnicianLevel.tier_since,
                    TechnicianLevel.at_risk_since,
                )
                .order_by(TechnicianLevel.user_id)
                .with_for_update()
            )
        ).all()
    }
    collected = await collect(db, now)
    tally: Counter[str] = Counter()
    rows = []
    for user_id in tech_ids:
        counts = collected.counts.get(user_id) or Counts()
        computed = computed_tier(counts)
        standing = apply_grace(previous.get(user_id), computed, now)
        rows.append(_row(user_id, standing, computed, counts, collected.window_start, now))
        tally[standing.tier.value] += 1
        if standing.at_risk_since is not None:
            tally["at_risk"] += 1
    await _upsert(db, rows)
    result = {
        "technicians": len(tech_ids),
        **{tier.value: tally[tier.value] for tier in LevelTier},
        "at_risk": tally["at_risk"],
    }
    log.info(
        "Elos dos técnicos: %d técnicos (bronze %d, prata %d, ouro %d, diamante %d; em risco %d)",
        result["technicians"],
        result["bronze"],
        result["silver"],
        result["gold"],
        result["diamond"],
        result["at_risk"],
    )
    return result


_WINDOW_KEYS = frozenset({"window_start", "window_end"})


def _numbers(metrics: dict[str, Any] | None) -> dict[str, Any]:
    """Os números guardados, sem a janela (que anda a cada cálculo)."""
    return {k: v for k, v in (metrics or {}).items() if k not in _WINDOW_KEYS}


def _unchanged(row: TechnicianLevel, values: dict[str, Any]) -> bool:
    """A conta guardada já diz o mesmo: faixa, calculada, desde quando, risco e números."""
    return (
        row.tier == values["tier"]
        and row.computed_tier == values["computed_tier"]
        and row.tier_since == values["tier_since"]
        and row.at_risk_since == values["at_risk_since"]
        and _numbers(row.metrics) == _numbers(values["metrics"])
    )


async def refresh_one(
    db: AsyncSession, user_id: uuid.UUID, now: datetime | None = None
) -> Snapshot:
    """Recalcula um técnico agora (app, cadastro na central, desconsiderar), com a linha dele
    travada até o fim da transação. Só grava se algo mudou: abrir o cadastro ou a rodada do app
    sem novidade não regravam a linha (computed_at fica o da última gravação, e a rotina de 6 h
    continua contando pela conta mais antiga). Com o elo por pontos ativo, só calcula: nem trava
    nem grava (o elo de 12 meses está arquivado)."""
    now = now or utcnow()
    archived = await points_doc(db) is not None
    stmt = (
        select(TechnicianLevel)
        .where(TechnicianLevel.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    row = await db.scalar(stmt if archived else stmt.with_for_update())
    collected = await collect(db, now, user_id)
    counts = collected.counts.get(user_id) or Counts()
    computed = computed_tier(counts)
    prev = Standing(row.tier, row.tier_since, row.at_risk_since) if row is not None else None
    standing = apply_grace(prev, computed, now)
    values = _row(user_id, standing, computed, counts, collected.window_start, now)
    if not archived and (row is None or not _unchanged(row, values)):
        await _upsert(db, [values])
    return Snapshot(
        user_id=user_id,
        standing=standing,
        computed=computed,
        computed_at=now,
        window_start=collected.window_start,
        counts=counts,
        occurrences=collected.occurrences.get(user_id, []),
    )


async def refresh_if_stale(db: AsyncSession, now: datetime | None = None) -> bool:
    """A rotina periódica (app.main): recalcula todos se algum técnico ainda não tem a conta ou se
    a conta mais antiga tem 6 h ou mais. Vale a mais antiga: o app recalcula um técnico por vez o
    tempo todo, e a mais nova estaria sempre em dia. Com o elo por pontos ativo, nada (a rotina
    devolve 0)."""
    if await points_doc(db) is not None:
        return False
    now = now or utcnow()
    total, missing, oldest = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(TechnicianLevel.user_id.is_(None)),
                func.min(TechnicianLevel.computed_at),
            )
            .select_from(User)
            .outerjoin(TechnicianLevel, TechnicianLevel.user_id == User.id)
            .where(User.role == UserRole.TECHNICIAN)
        )
    ).one()
    if not total:
        return False
    if not missing and oldest is not None and now - oldest < STALE_AFTER:
        return False
    await refresh_all(db, now)
    return True


async def _missing(db: AsyncSession) -> bool:
    """Algum técnico (também os sem acesso ao app) sem a conta: o teste de refresh_if_stale."""
    return (
        await db.scalar(
            select(User.id)
            .outerjoin(TechnicianLevel, TechnicianLevel.user_id == User.id)
            .where(User.role == UserRole.TECHNICIAN, TechnicianLevel.user_id.is_(None))
            .limit(1)
        )
        is not None
    )


async def ensure_computed(db: AsyncSession) -> bool:
    """Antes da lista de Técnicos e das sugestões: se falta a conta de algum técnico (primeiro uso,
    técnico novo, ou o app já gravou só a do técnico dele), calcula todos. Um cálculo por vez
    (ENSURE_LOCK, sem esperar): quem chega junto lê o que já está guardado. No resto, a rotina
    periódica mantém em dia (a requisição só lê). Com o elo por pontos ativo, nada (o selo vem do
    livro)."""
    if await points_doc(db) is not None:
        return False
    if not await _missing(db):
        return False
    locked = await db.scalar(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": ENSURE_LOCK}
    )
    # Com a trava, confere de novo: quem a soltou agora pode ter acabado de calcular todos.
    if not locked or not await _missing(db):
        return False
    await refresh_all(db)
    return True


async def mark_stale(db: AsyncSession, now: datetime | None = None) -> None:
    """Pede o recálculo de todos na próxima rodada da rotina (ex.: a responsabilidade de um motivo
    de improdutiva mudou e as visitas antigas passam a contar ou não). Com o elo por pontos ativo,
    nada."""
    if await points_doc(db) is not None:
        return
    now = now or utcnow()
    await db.execute(
        update(TechnicianLevel)
        .values(computed_at=func.least(TechnicianLevel.computed_at, now - STALE_AFTER))
        .execution_options(synchronize_session=False)
    )


async def summaries(db: AsyncSession, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, LevelSummary]:
    """O selo de cada técnico pela conta guardada (uma consulta). Sem linha: fica de fora (use
    summary_of, que devolve Bronze). Com o elo por pontos ativo: a categoria do livro, desde a
    última troca de categoria (duas consultas para a lista toda), nunca em risco; sem lançamento,
    fica de fora (Bronze)."""
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    if await points_doc(db) is not None:
        found = await level_ledger.balances(db, wanted)
        since = await level_ledger.tier_since(db, found)
        return {
            user_id: LevelSummary(tier=balance.tier, since=since.get(user_id), at_risk=False)
            for user_id, balance in found.items()
        }
    rows = await db.execute(
        select(
            TechnicianLevel.user_id,
            TechnicianLevel.tier,
            TechnicianLevel.tier_since,
            TechnicianLevel.at_risk_since,
        ).where(TechnicianLevel.user_id.in_(wanted))
    )
    return {
        user_id: LevelSummary(tier=tier, since=since, at_risk=at_risk is not None)
        for user_id, tier, since, at_risk in rows.all()
    }


def summary_of(levels: dict[uuid.UUID, LevelSummary], user_id: uuid.UUID) -> LevelSummary:
    return levels.get(user_id) or LevelSummary()


# ------------------------------------------------------------------ respostas


def metrics_of(counts: Counts, start: datetime, end: datetime) -> LevelMetrics:
    """Os números da janela com as taxas (null com menos de 5 casos): o `metrics` de Meu elo, do
    detalhe da central e das Estatísticas."""
    c = counts
    return LevelMetrics(
        window_start=start,
        window_end=end,
        services=c.services,
        as_assignee=c.as_assignee,
        as_helper=c.as_helper,
        measured=c.measured,
        arrivals=c.arrivals,
        on_time=c.on_time,
        late=c.late,
        reworks=c.reworks,
        lost=c.lost,
        visits=c.visits,
        on_time_pct=_pct_floor(c.on_time, c.arrivals),
        rework_pct=_pct_ceil(c.reworks, c.measured),
        lost_pct=_pct_ceil(c.lost, c.visits),
    )


def _metrics(snapshot: Snapshot) -> LevelMetrics:
    return metrics_of(snapshot.counts, snapshot.window_start, snapshot.computed_at)


def _common(snapshot: Snapshot) -> dict[str, Any]:
    """Os campos de MyLevel menos as ocorrências."""
    tier = snapshot.standing.tier
    following = next_rule(tier)
    return {
        "tier": tier,
        "since": snapshot.standing.since,
        "at_risk": risk(tier, snapshot.computed, snapshot.standing.at_risk_since, snapshot.counts),
        "computed_at": snapshot.computed_at,
        "metrics": _metrics(snapshot),
        "criteria": criteria(RULE_BY_TIER[tier], snapshot.counts),
        "next": (
            LevelNext(tier=following.tier, criteria=criteria(following, snapshot.counts))
            if following is not None
            else None
        ),
        "tiers": tier_rules(),
        "rules": list(RULES),
    }


def _ticket_ref(occ: Occurrence) -> LevelTicketRef:
    return LevelTicketRef(id=occ.ticket_id, code=format_ticket_code(occ.number), title=occ.title)


def _occurrence(occ: Occurrence) -> LevelOccurrence:
    """Para o técnico: sem a nota da central e sem desconsideração."""
    return LevelOccurrence(
        kind=occ.kind, ref_id=occ.ref_id, ticket=_ticket_ref(occ), at=occ.at, detail=occ.detail
    )


def _central_ticket_ref(occ: Occurrence, hidden: bool) -> CentralLevelTicketRef:
    if hidden:
        # Como no calendário (schedule.conflict_item): sem id, código nem título.
        return CentralLevelTicketRef(id=None, code=None, title=HIDDEN_TITLE, hidden=True)
    return CentralLevelTicketRef(
        id=occ.ticket_id, code=format_ticket_code(occ.number), title=occ.title
    )


def _central_occurrence(occ: Occurrence, *, hidden: bool = False) -> CentralLevelOccurrence:
    """Na central, com a nota da reabertura e a desconsideração. OS de outra fila (`hidden`): o
    tipo, a data e o detalhe, sem a OS, sem a nota da reabertura e sem a nota da desconsideração
    (fica a marca: quem desconsiderou e quando)."""
    detail = occ.detail
    note = _short_note(occ.note) if occ.kind == LevelOccurrenceKind.REWORK and not hidden else None
    if note:
        detail = f"{detail} · Motivo: {note}"
    waiver = occ.waiver
    return CentralLevelOccurrence(
        kind=occ.kind,
        ref_id=occ.ref_id,
        ticket=_central_ticket_ref(occ, hidden),
        at=occ.at,
        detail=detail,
        waiver=(
            LevelWaiverOut(
                id=waiver.id,
                note=None if hidden else waiver.note,
                created_by=(
                    Ref(id=waiver.created_by.id, name=waiver.created_by.name)
                    if waiver.created_by is not None
                    else None
                ),
                created_at=waiver.created_at,
            )
            if waiver is not None
            else None
        ),
    )


async def _archived_fields(
    db: AsyncSession, technician_id: uuid.UUID, doc: dict[str, Any], now: datetime | None
) -> tuple[dict[str, Any], level_ledger.Balance | None]:
    """Os campos de MyLevel com o elo por pontos ativo (menos as ocorrências) e o saldo: a
    categoria do livro (Bronze sem abertura), desde a última troca de categoria (sem lançamento,
    a ativação), sem risco, as métricas dos 12 meses só lidas (collect, sem gravar: o app de hoje
    pede o campo) e critérios, próxima faixa e faixas vazios, com a regra nova. Sem números de
    pontos: o técnico nunca recebe pontos."""
    now = now or utcnow()
    balance = await level_ledger.current(db, technician_id)
    since = (await level_ledger.tier_since(db, [technician_id])).get(technician_id)
    collected = await collect(db, now, technician_id)
    counts = collected.counts.get(technician_id) or Counts()
    fields = {
        "tier": balance.tier if balance is not None else LevelTier.BRONZE,
        "since": since or level_rules.activated_at_of(doc) or now,
        "at_risk": None,
        "computed_at": now,
        "metrics": metrics_of(counts, collected.window_start, collected.window_end),
        "criteria": [],
        "next": None,
        "tiers": [],
        "rules": list(ARCHIVED_RULES),
    }
    return fields, balance


async def my_level(db: AsyncSession, user: User, now: datetime | None = None) -> MyLevel:
    """O elo do próprio técnico, recalculado agora. Só as ocorrências que contam, sem notas da
    central nem desconsiderações, e nada de outros técnicos. Com o elo por pontos ativo, a
    categoria do livro e os mesmos campos (_archived_fields), sem gravar nada."""
    doc = await points_doc(db)
    if doc is not None:
        fields, _ = await _archived_fields(db, user.id, doc, now)
        return MyLevel(**fields, occurrences=[], occurrences_total=0)
    snapshot = await refresh_one(db, user.id, now)
    counting = [o for o in snapshot.occurrences if o.waiver is None]
    return MyLevel(
        **_common(snapshot),
        occurrences=[_occurrence(o) for o in counting[:APP_OCCURRENCES]],
        occurrences_total=len(counting),
    )


# ------------------------------------------------------------------ estatísticas (só leitura)


async def stats(db: AsyncSession, technician_id: uuid.UUID, now: datetime | None = None) -> MyStats:
    """As Estatísticas do técnico, sem gravar nada: o total desde sempre, os 12 meses corridos do
    elo e 12 meses de calendário. Reaproveita collect() (as consultas do elo, só do técnico; sem
    refresh_one: nem trava nem upsert) e soma uma consulta agrupada por mês.

    Os atendimentos contam pelo mês da conclusão; a chegada fora do horário, pelo da chegada; o
    retorno, pelo da reabertura; a visita perdida, pelo da visita (as ocorrências que collect()
    traz cobrem os 12 meses de calendário, que cabem na janela do elo). As desconsideradas pela
    central não contam. A soma das barras pode ser menor que `metrics`: o elo conta 365 dias
    corridos, com a ponta do 13º mês."""
    now = now or utcnow()
    collected = await collect(db, now, technician_id)
    counts = collected.counts.get(technician_id) or Counts()
    month = month_key(Ticket.resolved_at)
    mine = Ticket.assignee_id == technician_id
    native = Ticket.legacy.is_(None)
    timed = and_(native, Ticket.scheduled_start.is_not(None), Ticket.arrived_at.is_not(None))
    rows = (
        await db.execute(
            select(
                month.label("month"),
                func.count().label("services"),
                func.count().filter(mine).label("as_assignee"),
                func.count().filter(Ticket.legacy.is_not(None)).label("legacy"),
                func.count().filter(and_(mine, native)).label("measured"),
                func.count().filter(and_(mine, timed)).label("arrivals"),
            )
            .select_from(Ticket)
            .where(attended_clause(technician_id), Ticket.resolved_at <= now)
            .group_by(month)
        )
    ).all()
    by_month = {row.month: row for row in rows}
    events: dict[str, Counter[LevelOccurrenceKind]] = defaultdict(Counter)
    for occ in collected.occurrences.get(technician_id, []):
        if occ.waiver is None:
            events[local_month(occ.at)][occ.kind] += 1

    services = sum(row.services for row in rows)
    as_assignee = sum(row.as_assignee for row in rows)
    lifetime = StatsLifetime(
        services=services,
        as_assignee=as_assignee,
        as_helper=services - as_assignee,
        legacy=sum(row.legacy for row in rows),
        first_month=min(by_month, default=None),
    )
    keys = last_months(now)
    months: list[StatsMonth] = []
    for key in keys:
        row = by_month.get(key)
        happened = events.get(key) or Counter()
        served = row.services if row is not None else 0
        assigned = row.as_assignee if row is not None else 0
        legacy = row.legacy if row is not None else 0
        months.append(
            StatsMonth(
                month=key,
                current=key == keys[-1],
                services=served,
                as_assignee=assigned,
                as_helper=served - assigned,
                legacy=legacy,
                legacy_only=served > 0 and legacy == served,
                measured=row.measured if row is not None else 0,
                arrivals=row.arrivals if row is not None else 0,
                late=happened[LevelOccurrenceKind.LATE],
                reworks=happened[LevelOccurrenceKind.REWORK],
                lost=happened[LevelOccurrenceKind.UNPRODUCTIVE],
            )
        )
    return MyStats(
        computed_at=now,
        lifetime=lifetime,
        metrics=metrics_of(counts, collected.window_start, collected.window_end),
        months=months,
    )


async def technician_reasons(db: AsyncSession) -> int:
    """Motivos de improdutiva ativos com responsabilidade "Técnico" (sem nenhum, visitas perdidas
    não contam: a central é avisada no cadastro)."""
    return (
        await db.scalar(
            select(func.count())
            .select_from(UnproductiveReason)
            .where(
                UnproductiveReason.is_active.is_(True),
                UnproductiveReason.responsibility == Responsibility.TECHNICIAN,
            )
        )
        or 0
    )


def _visibility(viewer: User | None) -> ColumnElement[bool] | None:
    """As OS que `viewer` vê (a fila, services/tickets.visibility_clause); None: todas. Import
    aqui: tickets importa este módulo (pelas sugestões)."""
    if viewer is None:
        return None
    from app.services.tickets import visibility_clause

    return visibility_clause(viewer)


async def hidden_tickets(
    db: AsyncSession, viewer: User | None, ticket_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """As OS da lista que `viewer` não vê (fila de outro analista). Uma consulta, e nenhuma para
    quem vê todas as filas."""
    wanted = list(dict.fromkeys(ticket_ids))
    vis = _visibility(viewer)
    if vis is None or not wanted:
        return set()
    seen = set(await db.scalars(select(Ticket.id).where(Ticket.id.in_(wanted), vis)))
    return set(wanted) - seen


async def _require_visible(db: AsyncSession, viewer: User | None, ticket_id: uuid.UUID) -> None:
    """Desconsiderar e voltar a contar só nas OS da fila de quem pede: fora dela, o mesmo 403 de
    abrir a OS."""
    if ticket_id in await hidden_tickets(db, viewer, [ticket_id]):
        from app.services.tickets import QUEUE_FORBIDDEN

        raise AccessDenied(QUEUE_FORBIDDEN, code="QUEUE_FORBIDDEN")


async def central_detail(
    db: AsyncSession, technician: User, viewer: User | None, now: datetime | None = None
) -> TechnicianLevelDetail:
    """O elo do técnico na central, recalculado agora, com as desconsiderações. `viewer`: quem
    pede; com "Somente a própria fila", a ocorrência de OS de outra fila vem mascarada
    (_central_occurrence). Contagens, faixa e critérios continuam com todas. None: sem fila (uso
    interno). Com o elo por pontos ativo, arquivado: a categoria do livro (`computed_tier` igual),
    nada desconsiderado nem ocorrências, os motivos de verdade, `archived` e `points` (o saldo, a
    categoria, desde quando e a abertura; null sem abertura ainda), sem gravar nada."""
    doc = await points_doc(db)
    if doc is not None:
        return await _archived_detail(db, technician, doc, now)
    snapshot = await refresh_one(db, technician.id, now)
    shown = snapshot.occurrences[:CENTRAL_OCCURRENCES]
    hidden = await hidden_tickets(db, viewer, (o.ticket_id for o in shown))
    return TechnicianLevelDetail(
        **_common(snapshot),
        technician=Ref(id=technician.id, name=technician.name),
        computed_tier=snapshot.computed,
        waived=snapshot.counts.waived,
        technician_reasons=await technician_reasons(db),
        occurrences=[_central_occurrence(o, hidden=o.ticket_id in hidden) for o in shown],
        occurrences_total=len(snapshot.occurrences),
    )


async def _archived_detail(
    db: AsyncSession, technician: User, doc: dict[str, Any], now: datetime | None
) -> TechnicianLevelDetail:
    """O detalhe da central com o elo por pontos ativo (central_detail)."""
    fields, balance = await _archived_fields(db, technician.id, doc, now)
    points = None
    if balance is not None:
        opening = await level_ledger.opening_entry(db, technician.id)
        points = LevelPointsSummary(
            balance=balance.points,
            tier=balance.tier,
            since=fields["since"],
            opening_count=(opening.opening_count or 0) if opening is not None else 0,
            opened_at=opening.created_at if opening is not None else fields["since"],
        )
    return TechnicianLevelDetail(
        **fields,
        technician=Ref(id=technician.id, name=technician.name),
        computed_tier=fields["tier"],
        waived=0,
        technician_reasons=await technician_reasons(db),
        occurrences=[],
        occurrences_total=0,
        archived=True,
        points=points,
    )


async def occurrences(
    db: AsyncSession, technician_id: uuid.UUID, now: datetime | None = None
) -> list[Occurrence]:
    """As ocorrências do técnico na janela (inclusive as desconsideradas), sem gravar nada."""
    collected = await collect(db, now or utcnow(), technician_id)
    return collected.occurrences.get(technician_id, [])


async def add_waiver(
    db: AsyncSession,
    technician: User,
    body: LevelWaiverCreate,
    actor: User,
    now: datetime | None = None,
) -> TechnicianLevelDetail:
    """Desconsidera uma ocorrência do técnico (com o motivo) e recalcula. Só vale uma ocorrência
    dele na janela, de OS da fila de quem pede (fora dela, 403 QUEUE_FORBIDDEN); a repetida cai
    na restrição única (409 em app.main). Com o elo por pontos ativo: 409 LEVEL_ARCHIVED."""
    if await points_doc(db) is not None:
        raise _refuse_archived()
    now = now or utcnow()
    match = next(
        (
            o
            for o in await occurrences(db, technician.id, now)
            if o.kind == body.kind and o.ref_id == body.ref_id
        ),
        None,
    )
    if match is None:
        raise WorkflowError("Ocorrência não encontrada nos últimos 12 meses")
    await _require_visible(db, actor, match.ticket_id)
    db.add(
        TechnicianLevelWaiver(
            technician_id=technician.id,
            kind=body.kind,
            ticket_id=match.ticket_id,
            ref_id=body.ref_id,
            note=body.note,
            created_by_id=actor.id,
            created_at=now,
        )
    )
    await db.flush()
    return await central_detail(db, technician, actor, now)


async def remove_waiver(
    db: AsyncSession,
    technician: User,
    waiver_id: uuid.UUID,
    actor: User | None,
    now: datetime | None = None,
) -> TechnicianLevelDetail:
    """A ocorrência volta a contar (apaga a desconsideração) e o técnico é recalculado. OS fora da
    fila de quem pede: 403 QUEUE_FORBIDDEN. Com o elo por pontos ativo: 409 LEVEL_ARCHIVED."""
    if await points_doc(db) is not None:
        raise _refuse_archived()
    waiver = await db.get(TechnicianLevelWaiver, waiver_id)
    if waiver is None or waiver.technician_id != technician.id:
        raise NotFound("Ocorrência desconsiderada não encontrada")
    await _require_visible(db, actor, waiver.ticket_id)
    await db.delete(waiver)
    await db.flush()
    return await central_detail(db, technician, actor, now)
