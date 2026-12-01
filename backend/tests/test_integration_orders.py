"""Integração no formato do "Criar OS" do Field Control (POST /orders): a chave (ausente, inválida,
revogada), a integração desligada, quem criou a chave, o limite com os cabeçalhos RateLimit-*, o
User-Agent, cada 422 (reason e property no formato do FC, todos de uma vez), os cortes, o endereço
igual × diferente do local, o local principal e o único ativo, o contrato de prazos × o acordo de
atendimento, o id externo, os campos customizados de cada tipo, a atividade, o conflito de agenda,
o sucesso (a resposta 201 e o que foi gravado na OS), o 500 com errorEventId e a administração da
API (só o administrador). Só dados fictícios (Cliente Exemplo, Loja Exemplo).
"""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.api.routes import integration as routes
from app.core.config import settings
from app.core.enums import TicketPriority, TicketSource, UserRole
from app.main import app
from app.models import (
    Customer,
    FormTemplate,
    IntegrationKey,
    Location,
    ServiceAgreement,
    ServiceType,
    SlaPolicy,
    TaskType,
    Ticket,
    TicketActivity,
    TicketForm,
    User,
)
from app.services import integration as integration_svc
from app.services import integration_orders as orders_svc
from tests.conftest import World, requires_db

pytestmark = requires_db

API = settings.API_PREFIX
ORDERS = f"{API}/orders"
TZ = ZoneInfo(settings.TIMEZONE)
COORDS = {"latitude": -23.5614, "longitude": -46.6559}


@dataclass
class Seed:
    customer_id: str
    loja_id: str  # Loja Exemplo: principal, com endereço
    centro_id: str  # Loja Exemplo Centro: ativa, sem marca
    inactive_location_id: str
    service_id: str
    other_service_id: str  # do catálogo de outro cliente
    inactive_service_id: str
    template_id: str
    other_template_id: str  # ligado a outro tipo de OS
    policy_id: str
    agreement_id: str
    inactive_agreement_id: str
    task_type_id: str
    inactive_task_type_id: str
    other_customer_id: str


FIELDS = [
    {"id": "obs", "type": "text", "label": "Observação", "required": True},
    {"id": "detalhes", "type": "textarea", "label": "Detalhes"},
    {"id": "temperatura", "type": "number", "label": "Temperatura"},
    {"id": "data_visita", "type": "date", "label": "Data da visita"},
    {"id": "tipo", "type": "choice", "label": "Tipo", "options": ["Rack", "Parede"]},
    {"id": "energia", "type": "yes_no", "label": "Tem energia"},
    {"id": "itens", "type": "multi_choice", "label": "Itens", "options": ["Cabo", "Switch"]},
    {"id": "foto", "type": "photo", "label": "Foto do rack"},
    {"id": "ok", "type": "confirm", "label": "Confirmo a visita"},
    {"id": "sec", "type": "section", "label": "Seção"},
]


async def _seed(engine: AsyncEngine) -> Seed:
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        customer = Customer(name="Cliente Exemplo", is_active=True)
        other = Customer(name="Outro Cliente Exemplo", is_active=True)
        db.add_all([customer, other])
        await db.flush()
        loja = Location(
            customer_id=customer.id,
            name="Loja Exemplo",
            address_line="Rua das Flores, 100 - Centro",
            zip_code="01310-100",
            city="São Paulo",
            state="SP",
            is_active=True,
            is_primary=True,
        )
        centro = Location(customer_id=customer.id, name="Loja Exemplo Centro", is_active=True)
        closed = Location(customer_id=customer.id, name="Loja Exemplo Fechada", is_active=False)
        service = ServiceType(name="Manutenção preventiva", estimated_minutes=90, is_active=True)
        other_service = ServiceType(
            name="Instalação de rede", estimated_minutes=60, customer_id=other.id, is_active=True
        )
        inactive_service = ServiceType(name="Vistoria antiga", estimated_minutes=30, is_active=False)
        policy = SlaPolicy(
            priority=TicketPriority.HIGH, response_minutes=60, resolution_minutes=240
        )
        agreement = ServiceAgreement(name="Acordo Ouro", is_active=True)
        old_agreement = ServiceAgreement(name="Acordo Antigo", is_active=False)
        task_type = TaskType(name="Corretiva", is_active=True)
        old_task_type = TaskType(name="Tipo Antigo", is_active=False)
        db.add_all(
            [
                loja,
                centro,
                closed,
                service,
                other_service,
                inactive_service,
                policy,
                agreement,
                old_agreement,
                task_type,
                old_task_type,
            ]
        )
        await db.flush()
        template = FormTemplate(
            name="Checklist da visita",
            fields=FIELDS,
            service_type_ids=[str(service.id)],
            category_ids=[],
            default_required=True,
            requires_signature=False,
            is_active=True,
            version=1,
        )
        other_template = FormTemplate(
            name="Checklist de rede",
            fields=[{"id": "obs", "type": "text", "label": "Observação"}],
            service_type_ids=[str(other_service.id)],
            category_ids=[],
            default_required=True,
            requires_signature=False,
            is_active=True,
            version=1,
        )
        db.add_all([template, other_template])
        await db.commit()
        return Seed(
            customer_id=str(customer.id),
            loja_id=str(loja.id),
            centro_id=str(centro.id),
            inactive_location_id=str(closed.id),
            service_id=str(service.id),
            other_service_id=str(other_service.id),
            inactive_service_id=str(inactive_service.id),
            template_id=str(template.id),
            other_template_id=str(other_template.id),
            policy_id=str(policy.id),
            agreement_id=str(agreement.id),
            inactive_agreement_id=str(old_agreement.id),
            task_type_id=str(task_type.id),
            inactive_task_type_id=str(old_task_type.id),
            other_customer_id=str(other.id),
        )


async def _key(client: AsyncClient, world: World, *, enabled: bool = True) -> str:
    """Chave nova do administrador (e a integração ligada)."""
    r = await client.post(
        f"{API}/integration/keys", json={"name": "ERP Exemplo"}, headers=world.admin.headers
    )
    assert r.status_code == 201, r.text
    if enabled:
        r = await client.put(
            f"{API}/integration", json={"enabled": True}, headers=world.admin.headers
        )
        assert r.status_code == 200, r.text
    return r.json()["secret"] if not enabled else (await _last_secret(client, world, r))


async def _last_secret(client: AsyncClient, world: World, _: Response) -> str:
    # A chave inteira só volta na criação: cria outra e devolve o segredo dela.
    r = await client.post(
        f"{API}/integration/keys", json={"name": "ERP Exemplo 2"}, headers=world.admin.headers
    )
    assert r.status_code == 201, r.text
    return r.json()["secret"]


def _task(**over: Any) -> dict[str, Any]:
    task: dict[str, Any] = {"status": "pending", "scheduling": {"coords": dict(COORDS)}}
    task.update(over)
    return task


def _body(seed: Seed, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "identifier": None,
        "customer": {"id": seed.customer_id},
        "service": {"id": seed.service_id},
        "description": "Troca do switch da Loja Exemplo",
        "address": {
            "zipCode": "01310100",
            "street": "Rua das Flores",
            "number": "100",
            "neighborhood": "Centro",
            "complement": None,
            "city": "São Paulo",
            "state": "SP",
        },
        "coords": dict(COORDS),
        "tasks": [_task()],
    }
    body.update(over)
    return body


async def _post(
    client: AsyncClient, secret: str | None, body: Any, **headers: str
) -> Response:
    sent = dict(headers)
    if secret is not None:
        sent["X-Api-Key"] = secret
    if isinstance(body, bytes | str):
        return await client.post(ORDERS, content=body, headers=sent)
    return await client.post(ORDERS, json=body, headers=sent)


def _errors(r: Response) -> list[tuple[str, str, str]]:
    assert r.status_code == 422, r.text
    data = r.json()
    assert data["code"] == "resourceValidationErr", data
    for item in data["errors"]:
        assert item["code"] is None
        assert not item["message"].endswith("."), item
    return [(e["reason"], e["property"], e["message"]) for e in data["errors"]]


def _rate(r: Response) -> tuple[str, str, str]:
    return (
        r.headers.get("RateLimit-Limit"),
        r.headers.get("RateLimit-Remaining"),
        r.headers.get("RateLimit-Reset"),
    )


async def _detail(client: AsyncClient, world: World, ticket_id: str) -> dict[str, Any]:
    r = await client.get(f"{API}/tickets/{ticket_id}", headers=world.admin.headers)
    assert r.status_code == 200, r.text
    return r.json()


def _tomorrow_local(hour: int) -> datetime:
    now = datetime.now(TZ)
    return (now + timedelta(days=1)).replace(hour=hour, minute=0, second=0, microsecond=0)


# ------------------------------------------------------------------ administração


async def test_admin_switch_and_keys(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """Só o administrador: sem linha a integração está desligada; a chave inteira só aparece na
    criação (mfk_ + token), o banco guarda o sha256 e o começo; revogar não volta."""
    for actor in (world.supervisor, world.analyst, world.tech):
        r = await client.get(f"{API}/integration", headers=actor.headers)
        assert r.status_code == 403, (actor.user.name, r.text)
        r = await client.post(
            f"{API}/integration/keys", json={"name": "ERP Exemplo"}, headers=actor.headers
        )
        assert r.status_code == 403, r.text
    r = await client.get(f"{API}/integration", headers=world.admin.headers)
    assert r.json() == {"enabled": False, "keys": []}

    r = await client.post(f"{API}/integration/keys", json={"name": " ab "}, headers=world.admin.headers)
    assert r.status_code == 422, r.text
    r = await client.post(
        f"{API}/integration/keys", json={"name": "  ERP   Exemplo "}, headers=world.admin.headers
    )
    assert r.status_code == 201, r.text
    created = r.json()
    secret = created["secret"]
    key = created["key"]
    assert secret.startswith("mfk_") and len(secret) > 40
    assert key["name"] == "ERP Exemplo"
    assert key["prefix"] == secret[:12]
    assert key["created_by"]["name"] == "Admin"
    assert key["last_used_at"] is None and key["revoked_at"] is None
    assert set(key) == {
        "id",
        "name",
        "prefix",
        "created_at",
        "created_by",
        "last_used_at",
        "revoked_at",
    }

    async with async_sessionmaker(engine)() as db:
        stored = await db.scalar(select(IntegrationKey))
        assert stored is not None
        assert stored.key_hash == hashlib.sha256(secret.encode()).hexdigest()
        assert secret not in (stored.prefix, stored.key_hash, stored.name)

    listed = (await client.get(f"{API}/integration", headers=world.admin.headers)).json()
    assert listed["enabled"] is False
    assert [k["id"] for k in listed["keys"]] == [key["id"]]
    assert "secret" not in listed["keys"][0]

    r = await client.put(f"{API}/integration", json={"enabled": True}, headers=world.admin.headers)
    assert r.status_code == 200 and r.json()["enabled"] is True
    r = await client.put(f"{API}/integration", json={"enabled": None}, headers=world.admin.headers)
    assert r.status_code == 422, r.text

    r = await client.post(
        f"{API}/integration/keys/{key['id']}/revoke", headers=world.admin.headers
    )
    assert r.status_code == 200, r.text
    revoked_at = r.json()["revoked_at"]
    assert revoked_at is not None
    again = await client.post(
        f"{API}/integration/keys/{key['id']}/revoke", headers=world.admin.headers
    )
    assert again.json()["revoked_at"] == revoked_at
    r = await client.post(
        f"{API}/integration/keys/{uuid.uuid4()}/revoke", headers=world.admin.headers
    )
    assert r.status_code == 404 and r.json()["detail"] == "Chave não encontrada"


# ------------------------------------------------------------------ chave, ligada, limite


async def test_key_checks_in_order(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    seed = await _seed(engine)
    r = await _post(client, None, _body(seed))
    assert (r.status_code, r.json()) == (401, {"message": "Chave de API ausente"})
    assert r.headers.get("RateLimit-Limit") is None
    r = await _post(client, "   ", _body(seed))
    assert (r.status_code, r.json()) == (401, {"message": "Chave de API ausente"})
    r = await _post(client, "mfk_" + "x" * 43, _body(seed))
    assert (r.status_code, r.json()) == (401, {"message": "Chave de API inválida"})

    # Desligada (sem linha em system_settings): 403, com os cabeçalhos do limite (chave válida).
    r = await client.post(
        f"{API}/integration/keys", json={"name": "ERP Exemplo"}, headers=world.admin.headers
    )
    secret, key_id = r.json()["secret"], r.json()["key"]["id"]
    r = await _post(client, secret, _body(seed))
    assert (r.status_code, r.json()) == (403, {"message": "Integração desligada"})
    assert _rate(r) == ("100", "100", "60")

    await client.put(f"{API}/integration", json={"enabled": True}, headers=world.admin.headers)
    r = await _post(client, secret, {})
    assert r.status_code == 422, r.text

    # Quem criou a chave deixa de ser administrador ou fica inativo: 403.
    async with async_sessionmaker(engine)() as db:
        admin = await db.get(User, world.admin.user.id)
        assert admin is not None
        admin.role = UserRole.SUPERVISOR
        await db.commit()
    r = await _post(client, secret, _body(seed))
    assert (r.status_code, r.json()) == (403, {"message": "Quem criou a chave não está mais ativo"})
    assert r.headers.get("RateLimit-Limit") == "100"
    async with async_sessionmaker(engine)() as db:
        admin = await db.get(User, world.admin.user.id)
        assert admin is not None
        admin.role = UserRole.ADMIN
        admin.is_active = False
        await db.commit()
    r = await _post(client, secret, _body(seed))
    assert (r.status_code, r.json()) == (403, {"message": "Quem criou a chave não está mais ativo"})
    async with async_sessionmaker(engine)() as db:
        admin = await db.get(User, world.admin.user.id)
        assert admin is not None
        admin.is_active = True
        await db.commit()

    # Revogada: inválida (401), mesmo com a integração ligada.
    r = await client.post(f"{API}/integration/keys/{key_id}/revoke", headers=world.admin.headers)
    assert r.status_code == 200, r.text
    r = await _post(client, secret, _body(seed))
    assert (r.status_code, r.json()) == (401, {"message": "Chave de API inválida"})


async def test_rate_limit_headers_and_last_use(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """100 por minuto por chave; toda resposta da chave válida leva os RateLimit-*; acima, 429
    "Muitas requisições" com Retry-After. O último uso fica gravado mesmo no 422."""
    assert integration_svc.RATE_LIMIT == 100 and integration_svc.RATE_WINDOW == 60
    secret = await _key(client, world)
    r = await _post(client, secret, {})
    assert r.status_code == 422
    limit, remaining, reset = _rate(r)
    assert (limit, remaining) == ("100", "99") and 0 < int(reset) <= 60
    listed = (await client.get(f"{API}/integration", headers=world.admin.headers)).json()
    used = [k for k in listed["keys"] if k["last_used_at"] is not None]
    assert len(used) == 1 and used[0]["prefix"] == secret[:12]

    monkeypatch.setattr(integration_svc, "RATE_LIMIT", 3)
    r = await _post(client, secret, {})
    assert _rate(r)[:2] == ("3", "1")
    r = await _post(client, secret, {})
    assert _rate(r)[:2] == ("3", "0") and r.status_code == 422
    r = await _post(client, secret, {})
    assert (r.status_code, r.json()) == (429, {"message": "Muitas requisições"})
    assert _rate(r)[:2] == ("3", "0")
    assert 0 < int(r.headers["Retry-After"]) <= 60
    assert r.headers["Retry-After"] == r.headers["RateLimit-Reset"]

    # Outra chave tem a contagem dela.
    other = await _last_secret(client, world, r)
    r = await _post(client, other, {})
    assert r.status_code == 422 and _rate(r)[:2] == ("3", "2")


async def test_user_agent_is_required(client: AsyncClient, world: World) -> None:
    secret = await _key(client, world)
    r = await _post(client, secret, {}, **{"User-Agent": "  "})
    assert _errors(r) == [("required", "User-Agent", "Informe o User-Agent")]
    assert r.headers.get("RateLimit-Limit") == "100"
    del client.headers["user-agent"]
    r = await _post(client, secret, {})
    assert _errors(r) == [("required", "User-Agent", "Informe o User-Agent")]


async def test_route_uses_the_key_dependency_and_other_routes_keep_their_format(
    client: AsyncClient, world: World
) -> None:
    """POST /orders depende da chave (integration_caller) e só ela fala no formato do FC: as
    outras rotas seguem com {"detail"}."""
    [route] = [
        r for r in app.routes if getattr(r, "path", "") == ORDERS and "POST" in r.methods
    ] or [None]
    if route is None:  # FastAPI novo: as rotas incluídas ficam dentro do roteador
        from fastapi.routing import iter_route_contexts

        route = next(c.route for c in iter_route_contexts(app.routes) if c.path == ORDERS)
    calls = {dep.call for dep in route.dependant.dependencies}
    assert routes.integration_caller in calls
    assert isinstance(route, routes.OrdersRoute)
    r = await client.post(f"{API}/tickets", json={}, headers=world.supervisor.headers)
    assert r.status_code == 422 and "detail" in r.json()
    r = await client.get(f"{API}/tickets/{uuid.uuid4()}", headers=world.supervisor.headers)
    assert r.status_code == 404 and "detail" in r.json()


# ------------------------------------------------------------------ 422


async def test_body_errors_all_at_once(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    secret = await _key(client, world)
    r = await _post(client, secret, b"{nao e json")
    assert _errors(r) == [("invalid value", "@", "Envie a OS em JSON")]
    r = await _post(client, secret, [1, 2])
    assert _errors(r) == [("invalid value", "@", "Envie a OS como um objeto JSON")]

    r = await _post(client, secret, {"identifier": "OS-1"})
    assert set(_errors(r)) == {
        ("invalid value", "@.identifier", "A numeração das OS é automática"),
        ("required", "@.customer", "Informe o cliente"),
        ("required", "@.service", "Informe o tipo de OS"),
        ("required", "@.address", "Informe o endereço"),
        ("required", "@.coords", "Informe as coordenadas"),
        ("required", "@.tasks", "Envie uma atividade"),
    }

    seed = await _seed(engine)
    r = await _post(
        client,
        secret,
        _body(
            seed,
            description=123,
            customer={"name": 5},
            coords={"latitude": 91, "longitude": "x"},
            address={"zipCode": "1234", "street": " ", "number": None, "city": True},
            deadlineAt="01/12/2026",
            customFields={"id": "x"},
            tasks=[_task(), _task()],
        ),
    )
    assert set(_errors(r)) == {
        ("invalid value", "@.description", "Envie a descrição como texto"),
        ("required", "@.customer", "Informe o id ou o nome do cliente"),
        ("invalid value", "@.deadlineAt", "Use a data no formato AAAA-MM-DD"),
        ("invalid value", "@.address.zipCode", "O CEP deve ter 8 dígitos"),
        ("required", "@.address.street", "Informe a rua"),
        ("required", "@.address.number", "Informe o número"),
        ("invalid value", "@.address.city", "Envie a cidade como texto"),
        ("required", "@.address.state", "Informe o estado"),
        ("invalid value", "@.coords.latitude", "A latitude vai de -90 a 90"),
        ("invalid value", "@.coords.longitude", "A longitude deve ser um número"),
        ("invalid value", "@.customFields", "Envie os campos customizados como lista"),
        ("invalid value", "@.tasks", "Só uma atividade por OS"),
    }
    # Nada foi gravado.
    async with async_sessionmaker(engine)() as db:
        assert await db.scalar(select(Ticket.id)) is None


async def test_customer_service_and_location_lookup(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    secret = await _key(client, world)
    seed = await _seed(engine)
    missing = str(uuid.uuid4())
    r = await _post(
        client,
        secret,
        _body(seed, customer={"id": missing}, service={"name": "Nada Parecido"}),
    )
    assert set(_errors(r)) == {
        ("not found", "@.customer", "Cliente não encontrado"),
        ("not found", "@.service", "Tipo de OS não encontrado"),
    }
    r = await _post(client, secret, _body(seed, customer={"name": "cliente inexistente"}))
    assert _errors(r) == [("not found", "@.customer", "Cliente não encontrado")]

    # Tipo de outro cliente, tipo inativo, local de outro cliente e local inativo: não acha.
    for service in (seed.other_service_id, seed.inactive_service_id, "123"):
        r = await _post(client, secret, _body(seed, service={"id": service}))
        assert _errors(r) == [("not found", "@.service", "Tipo de OS não encontrado")]
    for location in (seed.inactive_location_id, str(uuid.uuid4())):
        r = await _post(client, secret, _body(seed, location={"id": location}))
        assert _errors(r) == [("not found", "@.location", "Localização não encontrada")]
    r = await _post(client, secret, _body(seed, location={"name": "Fechada"}))
    assert _errors(r) == [("not found", "@.location", "Localização não encontrada")]

    # Por nome: parte do nome, sem acento e sem maiúsculas; o 1º em ordem de nome.
    r = await _post(
        client,
        secret,
        _body(
            seed,
            customer={"name": "CLIENTE exemplo"},
            service={"name": "manutencao PREV"},
            location={"name": "exemplo centro"},
        ),
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["customer"] == {"id": seed.customer_id, "name": "Cliente Exemplo"}
    assert out["service"] == {"id": seed.service_id, "name": "Manutenção preventiva"}
    assert out["location"] == {"id": seed.centro_id, "name": "Loja Exemplo Centro"}


async def test_location_defaults(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """Sem local: o principal; sem principal, o único ativo; senão 422 required."""
    secret = await _key(client, world)
    seed = await _seed(engine)
    r = await _post(client, secret, _body(seed))
    assert r.status_code == 201, r.text
    assert r.json()["location"]["id"] == seed.loja_id

    async with async_sessionmaker(engine)() as db:
        loja = await db.get(Location, uuid.UUID(seed.loja_id))
        assert loja is not None
        loja.is_primary = False
        await db.commit()
    r = await _post(client, secret, _body(seed, location=None))
    assert _errors(r) == [
        ("required", "@.location", "Informe a localização: o cliente não tem local principal")
    ]
    async with async_sessionmaker(engine)() as db:
        centro = await db.get(Location, uuid.UUID(seed.centro_id))
        assert centro is not None
        centro.is_active = False
        await db.commit()
    r = await _post(client, secret, _body(seed, location={}))
    assert r.status_code == 201, r.text
    assert r.json()["location"]["id"] == seed.loja_id
    # O principal inativo não vale.
    async with async_sessionmaker(engine)() as db:
        loja = await db.get(Location, uuid.UUID(seed.loja_id))
        centro = await db.get(Location, uuid.UUID(seed.centro_id))
        assert loja is not None and centro is not None
        loja.is_active, centro.is_active, centro.is_primary = False, True, True
        await db.commit()
    r = await _post(client, secret, _body(seed))
    assert r.status_code == 201 and r.json()["location"]["id"] == seed.centro_id


async def test_address_same_or_different_and_cuts(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    secret = await _key(client, world)
    seed = await _seed(engine)
    # O mesmo CEP (em dígitos) e a rua dentro do endereço do local: nada no endereço da OS.
    same = _body(seed)
    same["address"]["zipCode"] = "01310-100"
    same["address"]["street"] = "RUA DAS FLORES"
    r = await _post(client, secret, same)
    assert r.status_code == 201, r.text
    assert (await _detail(client, world, r.json()["id"]))["service_address"] is None

    # Diferente: vai para o "Endereço do atendimento", com os cortes.
    other = _body(seed)
    other["address"] = {
        "zipCode": "04538133",
        "street": "Avenida Exemplo " + "x" * 60,
        "number": 1234567890123,
        "neighborhood": "Itaim " + "b" * 60,
        "complement": "Sala " + "c" * 60,
        "city": "São Paulo",
        "state": "SP",
    }
    r = await _post(client, secret, other)
    assert r.status_code == 201, r.text
    address = (await _detail(client, world, r.json()["id"]))["service_address"]
    street = ("Avenida Exemplo " + "x" * 60)[:50]
    assert address == (
        f"{street}, 1234567890 - {('Sala ' + 'c' * 60)[:50]}, {('Itaim ' + 'b' * 60)[:50]},"
        " São Paulo/SP, CEP 04538-133"
    )

    # Partes vazias somem; o mesmo CEP com outra rua também é diferente.
    third = _body(seed)
    third["address"] = {
        "zipCode": "01310100",
        "street": "Rua Outra",
        "number": "5",
        "city": "São Paulo",
        "state": "SP",
    }
    r = await _post(client, secret, third)
    assert r.status_code == 201, r.text
    detail = await _detail(client, world, r.json()["id"])
    assert detail["service_address"] == "Rua Outra, 5, São Paulo/SP, CEP 01310-100"


async def test_contract_agreement_external_and_request(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    secret = await _key(client, world)
    seed = await _seed(engine)
    r = await _post(
        client,
        secret,
        _body(
            seed,
            deadlineContract={"id": seed.policy_id},
            serviceAgreement={"id": seed.agreement_id},
        ),
    )
    assert _errors(r) == [
        (
            "invalid value",
            "@.serviceAgreement",
            "Envie o contrato de prazos ou o acordo de atendimento, não os dois",
        )
    ]
    r = await _post(
        client,
        secret,
        _body(
            seed,
            deadlineContract={"id": str(uuid.uuid4())},
            ticket={"id": str(uuid.uuid4())},
            tasks=[_task(taskType={"id": seed.inactive_task_type_id})],
        ),
    )
    assert set(_errors(r)) == {
        ("not found", "@.deadlineContract", "Contrato de prazos não encontrado"),
        ("not found", "@.ticket", "Solicitação não encontrada"),
        ("not found", "@.tasks[0].taskType", "Tipo de atividade não encontrado"),
    }
    r = await _post(client, secret, _body(seed, serviceAgreement={"id": seed.inactive_agreement_id}))
    assert _errors(r) == [
        ("not found", "@.serviceAgreement", "Acordo de atendimento não encontrado")
    ]

    # Contrato de prazos = a prioridade da SlaPolicy.
    r = await _post(client, secret, _body(seed, deadlineContract={"id": seed.policy_id}))
    assert r.status_code == 201, r.text
    assert r.json()["deadlineContract"] == {"id": seed.policy_id}
    assert r.json()["serviceAgreement"] is None
    assert (await _detail(client, world, r.json()["id"]))["priority"] == "high"

    # Id externo: até 100, único (o 2º é duplicated).
    r = await _post(client, secret, _body(seed, external={"id": "x" * 101}))
    assert _errors(r) == [
        ("invalid value", "@.external.id", "O id externo tem no máximo 100 caracteres")
    ]
    r = await _post(client, secret, _body(seed, external={"id": " ERP-77 "}))
    assert r.status_code == 201 and r.json()["external"] == {"id": "ERP-77"}
    r = await _post(client, secret, _body(seed, external={"id": "ERP-77"}))
    assert _errors(r) == [("duplicated", "@.external.id", "Já existe uma OS com este id externo")]

    # Solicitação: só OS do portal; uma OS da central não é solicitação.
    web = await client.post(
        f"{API}/tickets",
        json={"title": "Visita na Loja Exemplo", "customer_id": seed.customer_id},
        headers=world.supervisor.headers,
    )
    r = await _post(client, secret, _body(seed, ticket={"id": web.json()["id"]}))
    assert _errors(r) == [("not found", "@.ticket", "Solicitação não encontrada")]


async def test_custom_fields(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    secret = await _key(client, world)
    seed = await _seed(engine)
    t = seed.template_id
    r = await _post(
        client,
        secret,
        _body(
            seed,
            customFields=[
                {"name": "Campo antigo", "type": 0, "value": "x"},
                {"id": f"{seed.other_template_id}:obs", "value": "x"},
                {"id": f"{t}:nao_existe", "value": "x"},
                {"id": "sem-dois-pontos", "value": "x"},
                {"id": f"{t}:obs", "value": "x" * 501},
                {"id": f"{t}:obs", "value": "repetido"},
                {"id": f"{t}:detalhes", "value": 10},
                {"id": f"{t}:temperatura", "value": "quente"},
                {"id": f"{t}:data_visita", "value": "01/12/2026"},
                {"id": f"{t}:tipo", "value": "Teto"},
                {"id": f"{t}:energia", "value": "sim"},
                {"id": f"{t}:itens", "value": ["Cabo"]},
                {"id": f"{t}:foto", "value": "x"},
                {"id": f"{t}:ok", "value": True},
                {"id": f"{t}:sec", "value": "x"},
                "solto",
            ],
        ),
    )
    cannot = "Este campo não pode ser respondido pela API"
    assert _errors(r) == [
        ("invalid value", "@.customFields[0].id", "Envie o id do campo"),
        ("invalid value", "@.customFields[1].id", "Campo de outro tipo de OS"),
        ("invalid value", "@.customFields[2].id", "Campo de outro tipo de OS"),
        ("invalid value", "@.customFields[3].id", "Campo de outro tipo de OS"),
        ("invalid value", "@.customFields[4].value", "O texto tem no máximo 500 caracteres"),
        ("duplicated", "@.customFields[5].id", "Campo repetido"),
        ("invalid value", "@.customFields[6].value", "Envie a resposta como texto"),
        ("invalid value", "@.customFields[7].value", "Envie um número"),
        ("invalid value", "@.customFields[8].value", "Use a data no formato AAAA-MM-DD"),
        ("invalid value", "@.customFields[9].value", "Escolha uma das opções do campo"),
        ("invalid value", "@.customFields[10].value", "Responda com true ou false"),
        ("invalid value", "@.customFields[11].value", cannot),
        ("invalid value", "@.customFields[12].value", cannot),
        ("invalid value", "@.customFields[13].value", cannot),
        ("invalid value", "@.customFields[14].value", cannot),
        ("invalid value", "@.customFields[15]", "Envie cada campo como {id, value}"),
    ]

    # Cada tipo respondível; null = sem resposta (também nos que a API não responde); o
    # obrigatório não é exigido na criação.
    r = await _post(
        client,
        secret,
        _body(
            seed,
            customFields=[
                {"id": f"{t}:detalhes", "value": "  Rack no depósito  "},
                {"id": f"{t}:temperatura", "value": "23,5"},
                {"id": f"{t}:data_visita", "value": "2026-12-02"},
                {"id": f"{t}:tipo", "value": "Rack"},
                {"id": f"{t}:energia", "value": False},
                {"id": f"{t}:obs", "value": None},
                {"id": f"{t}:foto", "value": None},
            ],
        ),
    )
    assert r.status_code == 201, r.text
    async with async_sessionmaker(engine)() as db:
        [form] = list(
            await db.scalars(
                select(TicketForm).where(TicketForm.ticket_id == uuid.UUID(r.json()["id"]))
            )
        )
        assert str(form.template_id) == t
        assert form.answers == {
            "detalhes": "Rack no depósito",
            "temperatura": 23.5,
            "data_visita": "2026-12-02",
            "tipo": "Rack",
            "energia": False,
        }
        assert form.status == "in_progress"


async def test_task_rules(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    secret = await _key(client, world)
    seed = await _seed(engine)
    here = "@.tasks[0]"
    r = await _post(client, secret, _body(seed, tasks=[]))
    assert _errors(r) == [("required", "@.tasks", "Envie uma atividade")]
    r = await _post(client, secret, {k: v for k, v in _body(seed).items() if k != "tasks"})
    assert _errors(r) == [("required", "@.tasks", "Envie uma atividade")]

    for status in ("in-progress", "done", "canceled", "reported", "on-route", "paused"):
        r = await _post(client, secret, _body(seed, tasks=[_task(status=status)]))
        assert _errors(r) == [("invalid value", f"{here}.status", "Situação não aceita na criação")]
    r = await _post(client, secret, _body(seed, tasks=[_task(status="aberta")]))
    assert _errors(r) == [("invalid value", f"{here}.status", "Situação inválida")]
    r = await _post(client, secret, _body(seed, tasks=[_task(status=None)]))
    assert _errors(r) == [("required", f"{here}.status", "Informe a situação da atividade")]

    scheduling = f"{here}.scheduling"
    r = await _post(
        client,
        secret,
        _body(seed, tasks=[_task(scheduling={"date": "2026-12-20", "coords": COORDS})]),
    )
    assert _errors(r) == [
        ("invalid value", f"{scheduling}.time", "Informe a hora: não há agenda só com data")
    ]
    r = await _post(
        client,
        secret,
        _body(seed, tasks=[_task(scheduling={"time": "10:00:00", "coords": COORDS})]),
    )
    assert _errors(r) == [
        ("invalid value", f"{scheduling}.date", "Informe a data: a hora veio sem data")
    ]
    r = await _post(
        client,
        secret,
        _body(
            seed,
            tasks=[_task(scheduling={"date": "2026-13-01", "time": "25:00", "coords": COORDS})],
        ),
    )
    assert _errors(r) == [
        ("invalid value", f"{scheduling}.date", "Use a data no formato AAAA-MM-DD"),
        ("invalid value", f"{scheduling}.time", "Use a hora no formato HH:MM:SS"),
    ]
    r = await _post(client, secret, _body(seed, tasks=[_task(status="scheduled")]))
    assert _errors(r) == [
        ("invalid value", f"{here}.status", "Atividade agendada precisa de data e hora")
    ]
    r = await _post(
        client, secret, _body(seed, tasks=[_task(scheduling={"date": None, "type": "x"})])
    )
    assert _errors(r) == [("required", f"{scheduling}.coords", "Informe as coordenadas")]
    r = await _post(client, secret, _body(seed, tasks=[{"status": "pending"}]))
    assert _errors(r) == [("required", scheduling, "Informe o agendamento da atividade")]

    r = await _post(
        client,
        secret,
        _body(
            seed,
            tasks=[
                _task(
                    duration=0,
                    statusDescription="x" * 6001,
                    position="primeira",
                    archived="nao",
                    description=5,
                )
            ],
        ),
    )
    assert _errors(r) == [
        ("invalid value", f"{here}.description", "Envie a descrição como texto"),
        (
            "invalid value",
            f"{here}.statusDescription",
            "A descrição da situação tem no máximo 6.000 caracteres",
        ),
        ("invalid value", f"{here}.duration", "A duração vai de 1 a 10.080 minutos"),
        ("invalid value", f"{here}.position", "A posição deve ser um número inteiro"),
        ("invalid value", f"{here}.archived", "Envie true ou false"),
    ]
    r = await _post(client, secret, _body(seed, tasks=[_task(duration=10081)]))
    assert _errors(r) == [("invalid value", f"{here}.duration", "A duração vai de 1 a 10.080 minutos")]

    # Colaborador: pelo id (o name não liga); as regras de hoje de quem recebe OS.
    r = await _post(
        client, secret, _body(seed, tasks=[_task(employee={"id": str(uuid.uuid4())})])
    )
    assert _errors(r) == [("not found", f"{here}.employee", "Colaborador não encontrado")]
    r = await _post(client, secret, _body(seed, tasks=[_task(employee={"name": "Tecnico"})]))
    assert _errors(r) == [("required", f"{here}.employee.id", "Informe o id do colaborador")]
    r = await _post(
        client,
        secret,
        _body(seed, tasks=[_task(employee={"id": str(world.requester.user.id)})]),
    )
    assert _errors(r) == [("invalid value", f"{here}.employee", "Responsável inválido")]
    async with async_sessionmaker(engine)() as db:
        tech = await db.get(User, world.tech_other.user.id)
        assert tech is not None
        tech.is_active = False
        await db.commit()
    r = await _post(
        client,
        secret,
        _body(seed, tasks=[_task(employee={"id": str(world.tech_other.user.id), "name": "X"})]),
    )
    assert _errors(r) == [
        (
            "invalid value",
            f"{here}.employee",
            "Redes está sem acesso ao app: libere o acesso em Técnicos",
        )
    ]
    async with async_sessionmaker(engine)() as db:
        assert await db.scalar(select(Ticket.id)) is None


async def test_schedule_conflict(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """O técnico já tem OS no horário: 422 em @.tasks[0].scheduling com a mensagem de hoje."""
    secret = await _key(client, world)
    seed = await _seed(engine)
    start = _tomorrow_local(10)
    r = await client.post(
        f"{API}/tickets",
        json={
            "title": "Visita na Loja Exemplo",
            "customer_id": seed.customer_id,
            "assignee_id": str(world.tech.user.id),
            "scheduled_start": start.isoformat(),
            "estimated_minutes": 120,
        },
        headers=world.supervisor.headers,
    )
    assert r.status_code == 201, r.text
    body = _body(
        seed,
        tasks=[
            _task(
                status="scheduled",
                employee={"id": str(world.tech.user.id)},
                scheduling={
                    "date": start.date().isoformat(),
                    "time": "11:00:00",
                    "coords": COORDS,
                },
            )
        ],
    )
    r = await _post(client, secret, body)
    assert _errors(r) == [
        ("invalid value", "@.tasks[0].scheduling", "Tecnico já tem 1 OS neste horário")
    ]
    async with async_sessionmaker(engine)() as db:
        count = len(list(await db.scalars(select(Ticket.id))))
        assert count == 1


# ------------------------------------------------------------------ sucesso


async def test_full_order_is_saved_and_answered(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    secret = await _key(client, world)
    seed = await _seed(engine)
    # A solicitação do portal (o cliente pede pelo portal).
    r = await client.post(
        f"{API}/portal/requests",
        json={
            "title": "Switch da Loja Exemplo sem sinal",
            "description": "Sem rede desde cedo",
            "location_id": world.location_id,
        },
        headers=world.requester.headers,
    )
    assert r.status_code == 201, r.text
    request_id = r.json()["id"]
    before = await _detail(client, world, request_id)

    start = _tomorrow_local(14)
    body = _body(
        seed,
        description="d" * 2500,
        location={"id": seed.loja_id},
        ticket={"id": request_id},
        deadlineAt="2026-12-20",
        serviceAgreement={"id": seed.agreement_id},
        external={"id": "ERP-000123"},
        coords={"latitude": -23.5, "longitude": -46.6},
        customFields=[{"id": f"{seed.template_id}:obs", "value": "Levar escada"}],
        tasks=[
            {
                "status": "scheduled",
                "employee": {"id": str(world.tech.user.id), "name": "Ignorado"},
                "taskType": {"id": seed.task_type_id},
                "description": "Falar com o gerente da Loja Exemplo",
                "statusDescription": "Agendada pelo ERP",
                "duration": 120,
                "position": 100,
                "archived": False,
                "scheduling": {
                    "type": "qualquer",
                    "date": start.date().isoformat(),
                    "time": "14:00:00",
                    "coords": {"latitude": -23.4, "longitude": -46.5},
                },
            }
        ],
    )
    r = await _post(client, secret, body, **{"User-Agent": "ERP Exemplo/1.0"})
    assert r.status_code == 201, r.text
    assert _rate(r)[:2] == ("100", "99")
    out = r.json()
    ticket_id = out["id"]

    async with async_sessionmaker(engine)() as db:
        ticket = await db.get(Ticket, uuid.UUID(ticket_id))
        assert ticket is not None
        activity = await db.scalar(
            select(TicketActivity).where(TicketActivity.ticket_id == ticket.id)
        )
        assert activity is not None
        number = ticket.number
    assert out == {
        "id": ticket_id,
        "identifier": f"OS-{number:06d}",
        "number": number,
        "customer": {"id": seed.customer_id, "name": "Cliente Exemplo"},
        "service": {"id": seed.service_id, "name": "Manutenção preventiva"},
        "location": {"id": seed.loja_id, "name": "Loja Exemplo"},
        "description": "d" * 2000,
        "deadlineAt": "2026-12-20",
        "deadlineContract": None,
        "serviceAgreement": {"id": seed.agreement_id},
        "external": {"id": "ERP-000123"},
        "coords": {"latitude": -23.5, "longitude": -46.6},
        "tasks": [
            {
                "id": str(activity.id),
                "status": "scheduled",
                "employee": {"id": str(world.tech.user.id), "name": "Tecnico"},
                "taskType": {"id": seed.task_type_id},
                "duration": 120,
                "scheduling": {
                    "type": "scheduled-date-and-time",
                    "date": start.date().isoformat(),
                    "time": "14:00:00",
                },
            }
        ],
    }

    detail = await _detail(client, world, ticket_id)
    assert detail["source"] == TicketSource.INTEGRATION == "integration"
    assert detail["title"] == "Manutenção preventiva"
    assert detail["description"] == "d" * 2000
    assert detail["owner"] is None  # fila geral
    assert detail["created_by"]["name"] == "Admin"
    assert detail["assignee"]["id"] == str(world.tech.user.id)
    assert detail["status"] == "assigned"
    assert detail["service_type"]["id"] == seed.service_id
    assert detail["estimated_minutes"] == 120
    assert datetime.fromisoformat(detail["scheduled_start"]) == start
    assert datetime.fromisoformat(detail["scheduled_end"]) == start + timedelta(minutes=120)
    assert detail["visit_note"] == "Falar com o gerente da Loja Exemplo"
    assert detail["service_address"] is None  # o endereço é o do local
    assert detail["deadline_at"] == "2026-12-20"
    assert detail["external_id"] == "ERP-000123"
    assert (detail["latitude"], detail["longitude"]) == (-23.5, -46.6)
    assert detail["service_agreement"] == {"id": seed.agreement_id, "name": "Acordo Ouro"}
    assert detail["task_type"] == {"id": seed.task_type_id, "name": "Corretiva"}
    assert detail["request_ticket"] == {"id": request_id, "code": before["code"]}
    assert detail["version"] == 2  # a da abertura com técnico (as colunas novas não sobem)
    [form] = detail["forms"]
    assert form["answers"] == {"obs": "Levar escada"} and form["status"] == "in_progress"
    created = [
        e
        for e in (
            await client.get(f"{API}/tickets/{ticket_id}/events", headers=world.admin.headers)
        ).json()
        if e["event_type"] == "created"
    ]
    assert created[0]["data"]["source"] == "integration"
    assert created[0]["actor"]["name"] == "Admin"

    # A solicitação do portal não muda.
    after = await _detail(client, world, request_id)
    for key in ("status", "version", "updated_at", "assignee", "request_ticket"):
        assert after[key] == before[key], key

    # O técnico não recebe o prazo, o id externo, o acordo nem a solicitação.
    tech = (await client.get(f"{API}/tickets/{ticket_id}", headers=world.tech.headers)).json()
    for key in ("deadline_at", "external_id", "service_agreement", "request_ticket"):
        assert tech[key] is None, key
    assert tech["task_type"] == {"id": seed.task_type_id, "name": "Corretiva"}

    # A origem nova tem rótulo no /meta.
    meta = (await client.get(f"{API}/meta")).json()
    assert {"value": "integration", "label": "Integração"} in meta["sources"]


async def test_minimal_order(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """Sem técnico nem agenda: atividade "pending", sem id, a duração do tipo de OS e a OS nova,
    sem analista."""
    secret = await _key(client, world)
    seed = await _seed(engine)
    body = _body(seed, description=None)
    del body["identifier"]
    r = await _post(client, secret, body)
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["tasks"] == [
        {
            "id": None,
            "status": "pending",
            "employee": None,
            "taskType": None,
            "duration": 90,
            "scheduling": {"type": "non-scheduled", "date": None, "time": None},
        }
    ]
    assert out["deadlineAt"] is None and out["external"] is None
    assert out["description"] == ""
    detail = await _detail(client, world, out["id"])
    assert (detail["status"], detail["owner"], detail["assignee"]) == ("new", None, None)
    assert detail["priority"] == "medium" and detail["request_ticket"] is None
    # "scheduled" com técnico, mas sem agenda, volta "pending" (e a OS fica sem agenda).
    r = await _post(
        client,
        secret,
        _body(seed, tasks=[_task(status="pending", employee={"id": str(world.tech.user.id)})]),
    )
    assert r.status_code == 201, r.text
    assert r.json()["tasks"][0]["status"] == "pending"
    assert r.json()["tasks"][0]["id"] is not None  # a atividade aberta do técnico


async def test_unexpected_error_is_500_with_event_id(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = await _key(client, world)
    seed = await _seed(engine)

    async def boom(*_: Any, **__: Any) -> None:
        raise RuntimeError("falha de teste")

    monkeypatch.setattr(orders_svc, "create_order", boom)
    r = await _post(client, secret, _body(seed))
    assert r.status_code == 500, r.text
    data = r.json()
    assert set(data) == {"errorEventId", "message"} and data["message"] == "Erro interno"
    assert len(data["errorEventId"]) == 32
    assert r.headers.get("RateLimit-Limit") == "100"
    async with async_sessionmaker(engine)() as db:
        assert await db.scalar(select(Ticket.id)) is None


async def test_constants_and_messages() -> None:
    """Os nomes que a migração copia e as mensagens das restrições novas."""
    from app.main import CONSTRAINT_MESSAGES
    from app.models import integration, ticket

    assert integration.KEY_NAME_MAX == 80 and integration.KEY_HASH_LENGTH == 64
    assert ticket.EXTERNAL_ID_MAX == 100
    assert CONSTRAINT_MESSAGES["uq_tickets_external_id"] == "Já existe uma OS com este id externo"
    assert orders_svc.service_address(
        {
            "street": "Rua A",
            "number": None,
            "complement": None,
            "neighborhood": None,
            "city": "Cidade",
            "state": None,
            "zip": None,
        }
    ) == "Rua A, Cidade"
