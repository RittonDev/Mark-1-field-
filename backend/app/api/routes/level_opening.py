"""Elo por pontos (Etapa 2): a página "Abertura do elo" (services/level_opening.py).

Lê quem tem Configurações e Técnicos (este conferido no serviço, 403 MODULE_FORBIDDEN do item);
prepara o histórico com Configurações em Editar; revisa e ativa com Configurações em Editar e
Técnicos (no serviço); só administrador ou supervisor. Técnico e cliente: 403 (nunca recebem
pontos). A OS de outra fila vem mascarada nos atendimentos, e revisar nela dá 403 QUEUE_FORBIDDEN.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import DB, MANAGER_ROLES, access_user
from app.core import permissions
from app.core.enums import OpeningExceptionKind
from app.models import User
from app.schemas.level_opening import (
    PAGE_SIZE_MAX,
    LevelOpeningActivateIn,
    LevelOpeningOut,
    LevelOpeningPrepareIn,
    LevelOpeningPrepareOut,
    LevelOpeningRecordsPage,
    LevelOpeningReviewIn,
    LevelOpeningReviewResult,
    RecordFilter,
)
from app.services import level_opening as svc

router = APIRouter(tags=["settings"])

SettingsView = access_user("setup.settings")
SettingsManager = access_user("setup.settings", level="edit", roles=MANAGER_ROLES)


def _can_edit(user: User) -> bool:
    """Revisa e ativa: administrador ou supervisor com Configurações em Editar e Técnicos em
    Visualizar."""
    acc = permissions.of(user)
    return (
        user.role in MANAGER_ROLES
        and acc.can("setup.settings", "edit")
        and acc.can("base.technicians", "view")
    )


@router.get("/level-opening", response_model=LevelOpeningOut)
async def get_level_opening(db: DB, user: SettingsView) -> LevelOpeningOut:
    """A simulação da abertura pelo histórico (corte = agora): as regras (as que valem, ou as de
    agora com o que falta), a preparação do histórico, a impressão, os totais por categoria, a
    conciliação, o contexto, os técnicos e os nomes repetidos. Com OS por montar, sem técnicos,
    totais, conciliação, contexto nem impressão. Com o elo ativo, o registro da ativação. Cria os
    perfis padrão que faltarem."""
    out = await svc.read(db, user, can_edit=_can_edit(user))
    await db.commit()
    return out


@router.get("/level-opening/records", response_model=LevelOpeningRecordsPage)
async def level_opening_records(
    db: DB,
    user: SettingsView,
    status: RecordFilter = "pending",
    kind: OpeningExceptionKind | None = None,
    technician_id: uuid.UUID | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 50,
) -> LevelOpeningRecordsPage:
    """Os atendimentos concluídos recebidos, com a situação, do fim mais recente para o mais
    antigo. `status`: pending (padrão), reviewed (contada na revisão ou não conta), counted,
    included, excluded ou all; `kind`: o motivo da exceção; `technician_id`: o técnico da atividade
    ou o creditado. Com OS por montar: 422 LEVEL_HISTORY_NOT_READY."""
    return await svc.records(
        db,
        user,
        status=status,
        kind=kind,
        technician_id=technician_id,
        page=page,
        page_size=page_size,
    )


@router.post("/level-opening/prepare", response_model=LevelOpeningPrepareOut)
async def prepare_level_opening(
    db: DB, _: SettingsManager, body: LevelOpeningPrepareIn | None = None
) -> LevelOpeningPrepareOut:
    """Monta as atividades de um bloco de OS pelo histórico e devolve o progresso. Com
    `retry_failed`, as OS que falharam voltam à fila antes. Não confere Técnicos (só conta OS)."""
    return await svc.prepare(db, retry_failed=bool(body and body.retry_failed))


@router.post("/level-opening/reviews", response_model=LevelOpeningReviewResult)
async def review_level_opening(
    body: LevelOpeningReviewIn, db: DB, user: SettingsManager
) -> LevelOpeningReviewResult:
    """Revisa os atendimentos, tudo ou nada: "count" (contar), "exclude" (não contar) ou "clear"
    (voltar ao padrão), com o motivo (10 a 500, menos no clear). 403 QUEUE_FORBIDDEN (OS de outra
    fila), 404 "Atendimento não encontrado", 409 LEVEL_OPENING_REVIEW_CHANGED (outra pessoa revisou
    antes) e os 422 da abertura (LEVEL_OPENING_CLOSED, LEVEL_HISTORY_NOT_READY,
    LEVEL_OPENING_RECORD, LEVEL_OPENING_TECHNICIAN, LEVEL_OPENING_COUNT_DEFAULT,
    LEVEL_OPENING_DUPLICATE, LEVEL_REASON)."""
    out = await svc.review(db, user, body)
    await db.commit()
    return out


@router.post("/level-opening/activate", response_model=LevelOpeningOut)
async def activate_level_opening(
    body: LevelOpeningActivateIn, db: DB, user: SettingsManager
) -> LevelOpeningOut:
    """Ativa o elo por pontos numa transação, conferindo a impressão que a tela mostrou: abre o
    saldo de todos os técnicos, grava o registro e o `activated_at`. 422
    LEVEL_ACTIVATION_DISABLED (chave do servidor), LEVEL_RULES_PENDING e LEVEL_HISTORY_NOT_READY;
    409 LEVEL_ALREADY_ACTIVE, LEVEL_LEDGER_NOT_EMPTY e LEVEL_OPENING_CHANGED."""
    out = await svc.activate(db, user, body.fingerprint, can_edit=_can_edit(user))
    await db.commit()
    return out
