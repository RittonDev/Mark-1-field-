"""Integração no formato do "Criar OS" do Field Control (2026-12-01).

- `router` (login da central): os cadastros mínimos de Configurações (acordos de atendimento e
  tipos de atividade: a gestão lê, Configurações em Editar grava) e a administração da API (liga,
  desliga e as chaves: só o administrador).
- `orders` (sem login, com a chave no X-Api-Key): POST /orders. Só esta rota responde os erros no
  formato do Field Control (OrdersRoute): os handlers globais de app.main continuam iguais para as
  outras rotas.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.deps import DB, AdminUser, TicketManagerUser, access_user
from app.core.enums import UserRole
from app.models import IntegrationKey, ServiceAgreement, TaskType, User
from app.schemas.integration import (
    IntegrationCatalogCreate,
    IntegrationCatalogOut,
    IntegrationCatalogUpdate,
    IntegrationKeyCreate,
    IntegrationKeyCreated,
    IntegrationKeyOut,
    IntegrationOut,
    IntegrationUpdate,
)
from app.services import access as access_svc
from app.services import integration as svc
from app.services import integration_orders as orders_svc
from app.services.integration_orders import (
    CREATOR_INACTIVE,
    DISABLED,
    INTERNAL,
    INVALID,
    INVALID_KEY,
    MISSING_KEY,
    REQUIRED,
    TOO_MANY,
    FcError,
    fc_message,
    fc_validation,
    issue,
)
from app.services.realtime import commit_and_publish

log = logging.getLogger("maxxchamados.integration")

router = APIRouter(tags=["integration"])

# Os cadastros ficam em Configurações (como os motivos de violação).
SettingsEdit = access_user("setup.settings", level="edit")


# ------------------------------------------------------------------ cadastros mínimos


@router.get("/service-agreements", response_model=list[IntegrationCatalogOut])
async def list_service_agreements(
    db: DB, _: TicketManagerUser, q: str | None = None, include_inactive: bool = False
) -> list[ServiceAgreement]:
    """Acordos de atendimento por nome (`q`: parte do nome; sem `include_inactive`, só os
    ativos)."""
    return await svc.list_catalog(db, ServiceAgreement, q, include_inactive)  # type: ignore[return-value]


@router.post(
    "/service-agreements",
    response_model=IntegrationCatalogOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_service_agreement(
    body: IntegrationCatalogCreate, db: DB, _: SettingsEdit
) -> ServiceAgreement:
    """Acordo novo, já ativo. Nome repetido (sem diferença de acento ou maiúsculas): 409."""
    item = await svc.create_catalog(db, ServiceAgreement, body.name)
    await db.commit()
    return item  # type: ignore[return-value]


@router.patch("/service-agreements/{agreement_id}", response_model=IntegrationCatalogOut)
async def update_service_agreement(
    agreement_id: uuid.UUID, body: IntegrationCatalogUpdate, db: DB, _: SettingsEdit
) -> ServiceAgreement:
    """Renomear ou desativar/reativar (null é ignorado)."""
    item = await svc.update_catalog(db, ServiceAgreement, agreement_id, body)
    await db.commit()
    return item  # type: ignore[return-value]


@router.get("/task-types", response_model=list[IntegrationCatalogOut])
async def list_task_types(
    db: DB, _: TicketManagerUser, q: str | None = None, include_inactive: bool = False
) -> list[TaskType]:
    """Tipos de atividade por nome (`q`: parte do nome; sem `include_inactive`, só os ativos)."""
    return await svc.list_catalog(db, TaskType, q, include_inactive)  # type: ignore[return-value]


@router.post(
    "/task-types", response_model=IntegrationCatalogOut, status_code=status.HTTP_201_CREATED
)
async def create_task_type(body: IntegrationCatalogCreate, db: DB, _: SettingsEdit) -> TaskType:
    """Tipo novo, já ativo. Nome repetido (sem diferença de acento ou maiúsculas): 409."""
    item = await svc.create_catalog(db, TaskType, body.name)
    await db.commit()
    return item  # type: ignore[return-value]


@router.patch("/task-types/{task_type_id}", response_model=IntegrationCatalogOut)
async def update_task_type(
    task_type_id: uuid.UUID, body: IntegrationCatalogUpdate, db: DB, _: SettingsEdit
) -> TaskType:
    """Renomear ou desativar/reativar (null é ignorado)."""
    item = await svc.update_catalog(db, TaskType, task_type_id, body)
    await db.commit()
    return item  # type: ignore[return-value]


# ------------------------------------------------------------------ administração (admin)


async def _integration_out(db: DB) -> IntegrationOut:
    return IntegrationOut(
        enabled=await svc.is_enabled(db),
        keys=[IntegrationKeyOut.model_validate(k) for k in await svc.list_keys(db)],
    )


@router.get("/integration", response_model=IntegrationOut)
async def get_integration(db: DB, _: AdminUser) -> IntegrationOut:
    """Ligada ou desligada e as chaves (as revogadas também), das mais novas para as antigas."""
    return await _integration_out(db)


@router.put("/integration", response_model=IntegrationOut)
async def put_integration(body: IntegrationUpdate, db: DB, user: AdminUser) -> IntegrationOut:
    await svc.set_enabled(db, body.enabled, user)
    await db.commit()
    return await _integration_out(db)


@router.post(
    "/integration/keys",
    response_model=IntegrationKeyCreated,
    status_code=status.HTTP_201_CREATED,
)
async def create_integration_key(
    body: IntegrationKeyCreate, db: DB, user: AdminUser
) -> IntegrationKeyCreated:
    """Chave nova: `secret` é a chave inteira e só aparece nesta resposta."""
    key, secret = await svc.create_key(db, body.name, user)
    await db.commit()
    loaded = await svc.get_key(db, key.id)
    return IntegrationKeyCreated(key=IntegrationKeyOut.model_validate(loaded), secret=secret)


@router.post("/integration/keys/{key_id}/revoke", response_model=IntegrationKeyOut)
async def revoke_integration_key(key_id: uuid.UUID, db: DB, _: AdminUser) -> IntegrationKey:
    """Revoga a chave (revogada não volta; revogar de novo não muda nada)."""
    key = await svc.revoke_key(db, key_id)
    await db.commit()
    return key


# ------------------------------------------------------------------ POST /orders


class _PassThrough(Exception):
    """Falha ao ler o corpo (envio maior que o limite, conexão caída): segue para quem trata
    (o RequestGuard responde o 413 de sempre), sem virar o 500 da integração."""

    def __init__(self, original: BaseException) -> None:
        self.original = original
        super().__init__(type(original).__name__)


RATE_STATE = "integration_rate_headers"


class OrdersRoute(APIRoute):
    """Os erros de POST /orders no formato do Field Control: 401/403/429 `{"message"}`, 422
    resourceValidationErr e 500 `{"errorEventId", "message"}` (o id vai para o log com o erro).
    Toda resposta com chave válida leva os cabeçalhos RateLimit-*."""

    def get_route_handler(self):  # noqa: ANN201
        handler = super().get_route_handler()

        async def fc_handler(request: Request) -> Response:
            event_id = uuid.uuid4().hex
            try:
                response = await handler(request)
            except FcError as exc:
                response = exc.response()
            except _PassThrough as exc:
                raise exc.original from None
            except RequestValidationError:
                response = fc_validation([issue(INVALID, "@", "Pedido inválido")]).response()
            except StarletteHTTPException as exc:
                response = fc_message(exc.status_code, str(exc.detail), exc.headers).response()
            except Exception:
                log.exception("Erro não tratado em POST /orders (errorEventId %s)", event_id)
                response = JSONResponse(
                    status_code=500, content={"errorEventId": event_id, "message": INTERNAL}
                )
            for name, value in (getattr(request.state, RATE_STATE, None) or {}).items():
                if name not in response.headers:
                    response.headers[name] = value
            return response

        return fc_handler


orders = APIRouter(tags=["integration"], route_class=OrdersRoute)


@dataclass
class IntegrationCaller:
    key: IntegrationKey
    user: User


async def integration_caller(request: Request, db: DB) -> IntegrationCaller:
    """A chave do X-Api-Key, nesta ordem: ausente 401; desconhecida ou revogada 401; integração
    desligada 403; quem criou a chave inativo ou fora de administrador 403; acima do limite 429
    (com Retry-After). Passou: grava o último uso (na hora, fora da transação da OS)."""
    secret = (request.headers.get("x-api-key") or "").strip()
    if not secret:
        raise fc_message(status.HTTP_401_UNAUTHORIZED, MISSING_KEY)
    key = await svc.find_key(db, secret)
    if key is None:
        raise fc_message(status.HTTP_401_UNAUTHORIZED, INVALID_KEY)
    if not await svc.is_enabled(db):
        raise fc_message(status.HTTP_403_FORBIDDEN, DISABLED, (await svc.peek(key.id)).headers())
    creator = await db.get(User, key.created_by_id) if key.created_by_id is not None else None
    if creator is None or not creator.is_active or creator.role != UserRole.ADMIN:
        raise fc_message(
            status.HTTP_403_FORBIDDEN, CREATOR_INACTIVE, (await svc.peek(key.id)).headers()
        )
    rate, exceeded = await svc.count_request(key.id)
    setattr(request.state, RATE_STATE, rate.headers())
    if exceeded:
        raise fc_message(
            status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY, {"Retry-After": str(rate.reset)}
        )
    await svc.touch_key(db, key)
    await db.commit()
    await access_svc.attach(db, creator)
    return IntegrationCaller(key=key, user=creator)


Caller = Annotated[IntegrationCaller, Depends(integration_caller)]


@orders.post(
    "/orders",
    status_code=status.HTTP_201_CREATED,
    response_model=None,
    responses={201: {"description": "OS criada (formato do Field Control)"}},
)
async def create_order(request: Request, db: DB, caller: Caller) -> JSONResponse:
    """Cria a OS no formato do "Criar OS" do Field Control (ver docs/API.md)."""
    if not (request.headers.get("user-agent") or "").strip():
        raise fc_validation([issue(REQUIRED, "User-Agent", "Informe o User-Agent")])
    try:
        raw = await request.body()
    except Exception as exc:
        raise _PassThrough(exc) from exc
    plan = await orders_svc.read_order(db, orders_svc.parse_body(raw))
    ticket = await orders_svc.create_order(db, plan, caller.user)
    await commit_and_publish(db)
    return JSONResponse(
        status_code=status.HTTP_201_CREATED, content=await orders_svc.order_out(db, ticket, plan)
    )
