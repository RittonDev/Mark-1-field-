import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.router import api_router
from app.core.config import settings
from app.core.enums import QuoteStatus
from app.db.errors import RETRY_SQLSTATES, constraint_name, db_sqlstate
from app.db.session import SessionLocal
from app.models import Quote
from app.services import (
    mail,
    technician_levels,
    technician_regions,
    ticket_activities_history,
    validation_messages,
)
from app.services import onboarding as onboarding_svc
from app.services.activities import local_today
from app.services.errors import (
    AccessDenied,
    CodedError,
    DomainError,
    NotFound,
    OfferError,
    PermissionDenied,
    ScheduleConflict,
    VersionConflict,
    WorkflowError,
)
from app.services.realtime import bus, commit_and_publish, manager
from app.services.tickets import auto_close_resolved
from app.services.tracking import purge_old_pings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("maxxchamados")


class RedactTokens(logging.Filter):
    """Tira tokens dos logs: o WebSocket e os links de anexo levam o token na URL, e o log de
    acesso do uvicorn gravaria a sessão de quem acessou. Os links públicos (relatório, orçamento,
    ficha de técnico) levam o token no caminho: ele também sai do log. O CEP buscado (dado do
    endereço de alguém) também não fica no log: nem o da rota nem o das URLs do ViaCEP e da
    BrasilAPI, que o httpx registra a cada pedido (services/cep.py)."""

    _pattern = re.compile(r"((?:token|access_token|refresh_token)=)[^&\s\"']+")
    _public = re.compile(r"(/public/(?:reports|quotes|onboarding|cep)/)(?!catalog\b)[^/?\s\"']+")
    _cep_services = re.compile(
        r"((?:viacep\.com\.br/ws|brasilapi\.com\.br/api/cep/v\d+)/)[^/?\s\"']+"
    )

    def _clean(self, value: object) -> object:
        if isinstance(value, str):
            value = self._pattern.sub(r"\1***", value)
            return self._cep_services.sub(r"\1***", self._public.sub(r"\1***", value))
        if value is None or isinstance(value, bool | int | float):
            return value
        # Objetos que viram texto no log (a URL do httpx): limpa o texto só quando muda.
        try:
            text_ = str(value)
        except Exception:  # o filtro nunca derruba quem está registrando
            return value
        cleaned = self._clean(text_)
        return cleaned if cleaned != text_ else value

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._clean(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._clean(a) for a in record.args)
        return True


for _name in ("uvicorn.access", "uvicorn.error", "httpx"):
    logging.getLogger(_name).addFilter(RedactTokens())


# Trava do Postgres para as rotinas periódicas: com várias instâncias da API, só uma roda cada vez.
_MAINTENANCE_LOCK = 0x4D415846  # "MAXF"


async def _expire_quotes(db: AsyncSession) -> int:
    """Orçamento enviado e vencido sem resposta passa a "vencido" no banco (os filtros da lista
    e os totais leem o banco; antes só mudava quando alguém abria o orçamento)."""
    result = await db.execute(
        update(Quote)
        .where(Quote.status == QuoteStatus.SENT, Quote.valid_until < local_today())
        .values(status=QuoteStatus.EXPIRED)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


async def _close_and_purge(db: AsyncSession) -> int:
    closed = await auto_close_resolved(db)
    purged = await purge_old_pings(db)
    if purged:
        log.info("Retenção do rastreamento: %d posições antigas apagadas", purged)
    return closed


async def _refresh_regions(db: AsyncSession) -> int:
    return 1 if await technician_regions.refresh_if_stale(db) else 0


async def _refresh_levels(db: AsyncSession) -> int:
    """Elo dos técnicos: todos de novo quando a conta mais antiga tem 6 h (ou falta alguém)."""
    return 1 if await technician_levels.refresh_if_stale(db) else 0


_JOBS: tuple[tuple[str, Callable[[AsyncSession], Awaitable[int]]], ...] = (
    ("Fechamento automático", _close_and_purge),
    ("Orçamentos vencidos", _expire_quotes),
    ("Regiões dos técnicos", _refresh_regions),
    ("Elos dos técnicos", _refresh_levels),
    ("Retenção das fichas de técnico (LGPD)", onboarding_svc.purge_expired),
    ("Fila de e-mails (retenção)", mail.purge_old),
    # Por último: os blocos fazem commit em sessões próprias e não seguram as rotinas de antes.
    ("Atividades do histórico", ticket_activities_history.run_job),
)


async def _run_job(name: str, job: Callable[[AsyncSession], Awaitable[int]]) -> None:
    """Cada rotina na própria transação (uma falha não segura as outras), sob a trava."""
    try:
        async with SessionLocal() as db:
            if not await db.scalar(select(func.pg_try_advisory_xact_lock(_MAINTENANCE_LOCK))):
                return  # outra instância está rodando as rotinas agora
            changed = await job(db)
            await commit_and_publish(db)
        if changed:
            log.info("%s: %d registro(s)", name, changed)
    except Exception:
        log.exception("Falha na rotina: %s", name)


async def _auto_close_loop() -> None:
    while True:
        await asyncio.sleep(settings.AUTO_CLOSE_INTERVAL_SECONDS)
        for name, job in _JOBS:
            await _run_job(name, job)


async def _mail_loop() -> None:
    """Fila de e-mails: a cada MAIL_RETRY_SECONDS vence o que passou do prazo e manda o que está
    pendente (o e-mail novo já sai na hora, por mail.deliver_soon; aqui ficam as novas tentativas).
    Várias instâncias da API não mandam o mesmo e-mail (FOR UPDATE SKIP LOCKED)."""
    while True:
        await asyncio.sleep(settings.MAIL_RETRY_SECONDS)
        try:
            async with SessionLocal() as db:
                sent = await mail.deliver_pending(db)
            if sent:
                log.info("Fila de e-mails: %d enviado(s)", sent)
        except Exception:
            log.exception("Falha na fila de e-mails")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await bus.start()
    tasks = [asyncio.create_task(_auto_close_loop()), asyncio.create_task(_mail_loop())]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await bus.stop()


# Em produção a documentação interativa (que lista a API inteira) não fica aberta.
_DOCS = not settings.is_production

app = FastAPI(
    title=f"{settings.APP_NAME} API",
    version="0.1.0",
    description="Gestão de chamados/OS de T.I. com sincronização em tempo real para apps mobile.",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS else None,
    redoc_url="/redoc" if _DOCS else None,
    openapi_url="/openapi.json" if _DOCS else None,
)

INTERNAL_ERROR = "Erro interno. Tente de novo; se continuar, avise a central."


class _BodyTooLarge(Exception):
    pass


class RequestGuard:
    """Middleware ASGI por dentro do CORS: limita o tamanho do corpo e transforma erro não
    tratado em 500 com JSON. Como fica dentro do CORS, a resposta de erro sai com os cabeçalhos
    de CORS e a web mostra a mensagem (e não "sem conexão")."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = settings.max_body_bytes
        headers = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await self._too_large(scope, receive, send)
            return
        state: dict[str, Any] = {"received": 0, "too_large": False, "started": False}

        async def limited_receive() -> Message:
            message = await receive()
            if message["type"] == "http.request":
                state["received"] += len(message.get("body", b""))
                if state["received"] > limit:
                    state["too_large"] = True
                    raise _BodyTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            if state["too_large"]:
                # O FastAPI transforma a falha de leitura do corpo num 400 genérico: troca pelo 413.
                if message["type"] == "http.response.start" and not state["started"]:
                    state["started"] = True
                    await self._too_large(scope, receive, send)
                return
            if message["type"] == "http.response.start":
                state["started"] = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except Exception as exc:
            if state["started"]:
                raise
            if state["too_large"] or isinstance(exc, _BodyTooLarge):
                await self._too_large(scope, receive, send)
                return
            log.exception("Erro não tratado em %s %s", scope.get("method"), scope.get("path"))
            response = JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR})
            await response(scope, receive, send)

    @staticmethod
    async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            status_code=413,
            content={"detail": f"Arquivo ou envio maior que {settings.MAX_UPLOAD_MB} MB"},
        )
        await response(scope, receive, send)


# A ordem importa: o guarda fica por dentro do CORS (adicionado antes).
app.add_middleware(RequestGuard)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    # Em desenvolvimento, também localhost e a rede local (o app no navegador do celular).
    allow_origin_regex=settings.cors_origin_regex,
    # A web manda o token no cabeçalho Authorization: não há cookie de sessão para a API.
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    # Lidos pela web: total das listas paginadas, espera do 429 e nome do arquivo baixado.
    expose_headers=["X-Total-Count", "Retry-After", "Content-Disposition"],
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):  # noqa: ANN001, ANN202
    """Cabeçalhos básicos em toda resposta da API (sem sobrescrever os de quem já definiu)."""
    response = await call_next(request)
    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Referrer-Policy", "no-referrer")
    # JSON leva tokens e dados pessoais: nada de cache no navegador nem em proxy.
    if headers.get("content-type", "").startswith("application/json"):
        headers.setdefault("Cache-Control", "no-store")
    # Links públicos (relatório, orçamento, ficha de técnico) não entram em buscadores.
    if request.url.path.startswith(f"{settings.API_PREFIX}/public/"):
        headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    if settings.is_production:
        headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
    return response


def _error(status_code: int, detail: str, **extra: object) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail, **extra})


def _plain(value: Any) -> Any:
    return value if value is None or isinstance(value, bool | int | float | str) else str(value)


# Nome que a pessoa vê nos campos do login, dos cadastros, do portal e do comercial (os campos
# da OS ficam em services/validation_messages, que o sync do app também usa).
FIELD_LABELS: dict[str, str] = {
    "name": "Nome",
    "full_name": "Nome completo",
    "email": "E-mail",
    "password": "Senha",
    "current_password": "Senha atual",
    "new_password": "Nova senha",
    "phone": "Telefone",
    "job_title": "Cargo",
    "document": "CPF/CNPJ",
    "company_document": "CNPJ",
    "birth_date": "Data de nascimento",
    "address_line": "Endereço",
    "address": "Endereço",
    "district": "Bairro",
    "city": "Cidade",
    "state": "UF",
    "zip_code": "CEP",
    "postal_code": "CEP",
    "code": "Código",
    "contact": "Contato",
    "contact_name": "Contato",
    "contact_phone": "Telefone do contato",
    "amount": "Valor",
    "unit_value": "Valor unitário",
    "unit_price": "Preço unitário",
    "discount": "Desconto",
    "valid_until": "Validade",
    "problem": "Defeito",
    "signature": "Assinatura",
    # Meu cadastro do técnico (PATCH /me/profile) e a ficha em Técnicos.
    "pix": "Chave PIX",
    "key_type": "Tipo da chave PIX",
    "holder_name": "Titular da conta",
    "home_city": "Cidade",
    "home_state": "UF",
    "coverage_area": "Região que atende",
    "address_district": "Bairro",
    "address_zip": "CEP",
    # Perfil técnico (PATCH /me/profile) e os filtros da lista de técnicos.
    "tool_ids": "Ferramental",
    "availability": "Disponibilidade",
    "transport": "Transporte",
    "modes": "Meios de transporte",
    "driver_license": "CNH",
    "skills": "Aptidões",
    "education": "Formação",
    "course": "Curso",
    "institution": "Instituição",
    "level": "Nível",
    "start": "Início",
    "end": "Fim",
    "day": "Dia",
    "period": "Turno",
    # Cadastro V2: dados pessoais, empresa, veículo, endereço em partes e indisponibilidade
    # (ficha, app e central).
    "cpf": "CPF",
    "rg_number": "RG",
    "rg_issuer": "Órgão emissor",
    "rg_state": "UF do RG",
    "phone_secondary": "Telefone secundário",
    "address_number": "Número",
    "address_complement": "Complemento",
    "bio": "Mini biografia",
    "company_name": "Razão social",
    "company_trade_name": "Nome fantasia",
    "vehicle_model": "Modelo do veículo",
    "vehicle_plate": "Placa",
    "unavailability": "Indisponibilidade",
    # Formas de recebimento (app) e a situação na operação (central).
    "kind": "Tipo",
    "pix_key_type": "Tipo da chave",
    "pix_key": "Chave PIX",
    "holder_document": "CPF ou CNPJ do titular",
    "bank_code": "Código do banco",
    "bank_name": "Banco",
    "branch": "Agência",
    "account_number": "Conta",
    "account_digit": "Dígito",
    "account_type": "Tipo de conta",
    "status": "Situação",
    "reason": "Motivo",
    # Links por e-mail (validar o e-mail, nova senha).
    "token": "Link",
    # Gestão dos técnicos (Entrega 2): áreas e aptidões do catálogo (a ficha da homologação manda
    # as áreas em service_areas; o app e a central, em area_ids), documentos e a avaliação do
    # cliente na OS concluída.
    "service_areas": "Áreas de atuação",
    "area_ids": "Áreas de atuação",
    "skill_id": "Aptidão",
    "title": "Título",
    "expires_on": "Validade",
    "file": "Arquivo",
    "score": "Nota",
    "comment": "Comentário",
    "rater_name": "Quem avaliou",
    # Integração no formato do Field Control (2026-12-01): o local principal.
    "is_primary": "Local principal",
}


def _field_label(loc: list[Any]) -> str:
    """Rótulo do campo: o da OS (validation_messages) ou o dos cadastros; vazio quando o erro é
    do formulário inteiro ou o campo não tem nome conhecido."""
    names = [p for p in loc if isinstance(p, str) and p not in ("body", "query", "path", "header")]
    if not names:
        return ""
    label = validation_messages.field_label(loc)
    return label if label != names[-1] else FIELD_LABELS.get(label, "")


def validation_issue(error: dict[str, Any]) -> dict[str, Any]:
    """Um erro do pydantic no formato de sempre ({loc, msg, type, ctx}), com o texto em
    português. O `loc` segue com o nome técnico do campo (as telas acham o rótulo por ele) e
    `label` traz o nome que a pessoa vê. O valor enviado (`input`) não volta: não ecoa senha
    nem arquivo."""
    loc = list(error.get("loc") or ())
    text = validation_messages.message(error)
    if text.startswith("value is not a valid email address"):
        text = "e-mail inválido"
    issue: dict[str, Any] = {
        "loc": loc,
        "msg": text[:1].upper() + text[1:],
        "type": str(error.get("type") or ""),
    }
    ctx = error.get("ctx")
    if isinstance(ctx, dict):
        # O rótulo dado pelo próprio validador (ctx["label"]) vale mais que o do nome do campo.
        limits = {str(k): _plain(v) for k, v in ctx.items() if k != "label"}
        if limits:
            issue["ctx"] = limits
    label = validation_messages.given_label(error) or _field_label(loc)
    if label:
        issue["label"] = label
    return issue


@app.exception_handler(RequestValidationError)
async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
    """422 de validação em português (a web e o app mostram o `msg`)."""
    return JSONResponse(
        status_code=422, content={"detail": [validation_issue(e) for e in exc.errors()]}
    )


DATA_ERROR = "Algum valor está fora do tamanho ou do formato aceito. Confira os campos."
# Impasse com outra gravação (SQLSTATE 40P01) ou falha de serialização (40001): o banco desfez esta.
CONCURRENT_WRITE = "Outra gravação ao mesmo tempo. Tente de novo"

# Os logs dos erros do banco levam só o SQLSTATE e o nome da restrição (app/db/errors.py): o texto
# do erro (str(exc.orig)) traz os valores, como o CPF no DETAIL do índice único.


@app.exception_handler(DataError)
async def _data_error(_: Request, exc: DataError) -> JSONResponse:
    log.warning("DataError (SQLSTATE %s)", db_sqlstate(exc) or "?")
    return _error(422, DATA_ERROR)


def _route_path(request: Request) -> str:
    """O caminho da rota com os parâmetros por nome ("/api/v1/public/onboarding/{token}"), nunca o
    pedido (ele pode levar o token de um link público). A rota guarda o caminho sem o prefixo do
    roteador incluído (API_PREFIX): ele volta na frente."""
    template = str(getattr(request.scope.get("route"), "path", "") or "")
    if not template:
        return "?"
    prefix = settings.API_PREFIX.rstrip("/")
    inside = prefix and request.url.path.startswith(f"{prefix}/")
    if inside and not template.startswith(f"{prefix}/"):
        return prefix + template
    return template


@app.exception_handler(DBAPIError)
async def _dbapi_error(request: Request, exc: DBAPIError) -> JSONResponse:
    """Erro do banco da classe 22 ("data exception": U+0000 num texto, texto maior que a coluna):
    o mesmo 422 do DataError (o asyncpg não o entrega como DataError, e sim como DBAPIError
    genérico). Impasse com outra gravação ou falha de serialização (40P01, 40001): 503
    CONCURRENT_WRITE, sem o traceback (nada quebrou; as rotas dos links do e-mail já repetem uma
    vez). Qualquer outro segue como erro não tratado (500 "Erro interno" e o log do RequestGuard).
    IntegrityError e DataError têm os handlers deles."""
    sqlstate = db_sqlstate(exc)
    if sqlstate in RETRY_SQLSTATES:
        log.warning(
            "Gravação desfeita pelo banco (SQLSTATE %s) em %s %s",
            sqlstate,
            request.method,
            _route_path(request),
        )
        return _error(503, CONCURRENT_WRITE)
    if not sqlstate.startswith("22"):
        raise exc
    log.warning("DBAPIError (SQLSTATE %s)", sqlstate)
    return _error(422, DATA_ERROR)


@app.exception_handler(NotFound)
async def _not_found(_: Request, exc: NotFound) -> JSONResponse:
    return _error(404, str(exc))


@app.exception_handler(PermissionDenied)
async def _forbidden(_: Request, exc: PermissionDenied) -> JSONResponse:
    return _error(403, str(exc))


@app.exception_handler(AccessDenied)
async def _access_denied(_: Request, exc: AccessDenied) -> JSONResponse:
    """403 com código (tela fora do perfil, OS de outra fila, teto do acesso): a web mostra a
    tela de "sem acesso" em vez do erro genérico."""
    return _error(403, str(exc), code=exc.code, **exc.extra)


@app.exception_handler(WorkflowError)
async def _workflow(_: Request, exc: WorkflowError) -> JSONResponse:
    return _error(422, str(exc))


@app.exception_handler(VersionConflict)
async def _conflict(_: Request, exc: VersionConflict) -> JSONResponse:
    return _error(409, str(exc), current_version=exc.current_version)


@app.exception_handler(ScheduleConflict)
async def _schedule_conflict(_: Request, exc: ScheduleConflict) -> JSONResponse:
    return _error(409, str(exc), code="SCHEDULE_CONFLICT", conflicts=exc.conflicts)


@app.exception_handler(CodedError)
async def _coded_error(_: Request, exc: CodedError) -> JSONResponse:
    """Erro de regra com código (link vencido, e-mail em uso, envio de e-mail desligado, CEP, forma
    de recebimento...): o status dele e {"detail", "code"}."""
    return _error(exc.status_code, str(exc), code=exc.code)


@app.exception_handler(OfferError)
async def _offer_error(_: Request, exc: OfferError) -> JSONResponse:
    """Oferta de OS: 409 (outro técnico aceitou, prazo vencido, cancelada, OS indisponível, já
    respondida) ou 422 (aceite sem abrir a oferta), com o code para o app."""
    return _error(exc.status_code, str(exc), code=exc.code)


@app.exception_handler(StaleDataError)
async def _stale(_: Request, __: StaleDataError) -> JSONResponse:
    return _error(409, "A OS foi alterada por outra pessoa. Recarregue e tente de novo.")


# Registro repetido: a mensagem diz o que repetiu (pelo nome da restrição no banco).
CONSTRAINT_MESSAGES: dict[str, str] = {
    "uq_customers_document": "Já existe um cliente com este CPF/CNPJ",
    "ix_users_email": "E-mail já cadastrado",
    "uq_teams_name": "Já existe um grupo com este nome",
    "uq_categories_parent_name": "Já existe uma categoria com este nome aqui",
    "uq_service_types_customer_name": "Já existe um tipo de serviço com este nome",
    "uq_violation_reasons_name": "Já existe um motivo com este nome",
    "uq_unproductive_reasons_name": "Já existe um motivo com este nome",
    "uq_quote_item_catalog_name": "Já existe um item com este nome no catálogo",
    "uq_ticket_payouts_ticket_tech": "O valor deste técnico já foi definido. Recarregue a OS.",
    "uq_ticket_offers_ticket_tech_pending": "Este técnico já tem uma oferta em aberto nesta OS",
    "uq_users_entra_oid": "Esta conta Microsoft já está ligada a outro usuário",
    "uq_access_profiles_name": "Já existe um perfil com este nome",
    # O mesmo envio de nota fiscal chegou duas vezes ao mesmo tempo (o app reenvia).
    "uq_technician_invoices_technician_upload": "Esta nota já foi recebida. Atualize a lista.",
    # A mesma ocorrência desconsiderada duas vezes (elo do técnico).
    "uq_technician_level_waivers_occurrence": "Esta ocorrência já foi desconsiderada",
    # Catálogos de Configurações › Técnicos: o serviço trava o catálogo e recusa o mesmo nome com
    # outra grafia (acento, maiúsculas); os índices únicos ficam de reserva (o nome exato do
    # Ferramental e o nome sem acento e sem maiúsculas dos três).
    "uq_tool_catalog_name": "Já existe uma ferramenta com este nome",
    "uq_tool_catalog_name_key": "Já existe uma ferramenta com este nome",
    "uq_area_catalog_name_key": "Já existe uma área com este nome",
    "uq_skill_catalog_name_key": "Já existe uma aptidão com este nome",
    # Documentos do técnico e a avaliação do cliente (o serviço trava o dono antes; os índices
    # ficam de reserva para os dois pedidos juntos).
    "uq_technician_documents_user_resume": "Já há um currículo. Atualize a lista",
    "uq_technician_documents_client_upload_id": "Este arquivo já foi recebido. Atualize a lista",
    "uq_technician_ratings_ticket_technician": (
        "Este técnico já foi avaliado nesta OS. Atualize a OS"
    ),
    # Cadastro V2: o CPF é único entre os usuários; formas de recebimento (o serviço trava o técnico
    # e recusa antes; os índices ficam de reserva para a gravação simultânea).
    "uq_users_cpf": "Este CPF já está em outro cadastro",
    "uq_technician_payout_methods_preferred": (
        "Só uma forma de recebimento pode ser a preferencial. Atualize a lista"
    ),
    "uq_technician_payout_methods_pix": "Esta chave PIX já está na lista",
    "uq_technician_payout_methods_bank": "Esta conta já está na lista",
    # Livro de pontos do elo (services/level_ledger.py): o gatilho recusa UPDATE e DELETE (erro
    # 23001 com o nome dele); o serviço trava o técnico e confere antes, os índices ficam de
    # reserva para duas gravações juntas.
    "technician_level_entries_immutable": (
        "Lançamento de pontos não muda nem se apaga: use o estorno"
    ),
    "uq_technician_level_entries_occurrence": "Esta ocorrência já foi lançada no elo",
    "uq_technician_level_entries_reverses_id": "Este lançamento já foi estornado",
    "uq_technician_level_entries_seq": "Outro lançamento deste técnico entrou agora. Tente de novo",
    # Atividades da OS e abertura do elo (Etapa 2): o serviço trava a OS antes (uma atividade em
    # aberto por OS) e a ativação trava as regras; os índices ficam de reserva.
    "uq_ticket_activities_open": "Esta OS já tem uma atividade em aberto. Tente de novo",
    "uq_level_openings_singleton": "A abertura do elo já foi registrada",
    # Integração no formato do Field Control (2026-12-01): os cadastros mínimos e o local principal
    # (o serviço confere ou desmarca antes; os índices ficam de reserva para duas gravações juntas).
    # O id externo repetido na integração volta no formato do Field Control (routes/integration.py).
    "uq_service_agreements_name": "Já existe um acordo de atendimento com este nome",
    "uq_task_types_name": "Já existe um tipo de atividade com este nome",
    "uq_locations_primary": "Este cliente já tem outro local principal. Tente de novo",
    "uq_tickets_external_id": "Já existe uma OS com este id externo",
    "uq_integration_keys_key_hash": "Chave repetida. Tente de novo",
}
CONFLICT = "Conflito de dados: registro duplicado ou referência inválida"


def _integrity_parts(exc: IntegrityError) -> tuple[str | None, str]:
    """O nome da restrição (o do erro do asyncpg ou, sem ele, uma das conhecidas achada no texto
    do erro) e o SQLSTATE ("" sem ele)."""
    name = constraint_name(exc)
    if name is None:
        text_ = str(exc.orig)
        name = next((c for c in CONSTRAINT_MESSAGES if c in text_), None)
    return name, db_sqlstate(exc)


def integrity_message(exc: IntegrityError) -> str:
    name, sqlstate = _integrity_parts(exc)
    if name in CONSTRAINT_MESSAGES:
        return CONSTRAINT_MESSAGES[name]
    if sqlstate == "23503" or "foreign key" in str(exc.orig).lower():
        return "Registro ligado a outro que não existe mais. Recarregue e tente de novo."
    return CONFLICT


@app.exception_handler(IntegrityError)
async def _integrity(_: Request, exc: IntegrityError) -> JSONResponse:
    name, sqlstate = _integrity_parts(exc)
    log.warning("IntegrityError: %s (SQLSTATE %s)", name or "?", sqlstate or "?")
    return _error(409, integrity_message(exc))


@app.exception_handler(DomainError)
async def _domain(_: Request, exc: DomainError) -> JSONResponse:
    return _error(400, str(exc))


app.include_router(api_router, prefix=settings.API_PREFIX)


@app.get("/health", tags=["infra"])
async def health() -> dict:
    db_ok = True
    try:
        async with SessionLocal() as db:
            await db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "database": db_ok,
        "realtime_connections": manager.count,
        "event_bus": "redis" if settings.REDIS_URL else "memory",
    }
