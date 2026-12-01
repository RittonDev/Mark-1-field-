"""Integração no formato do Field Control, o que entra nos cadastros e na OS: acordos de
atendimento e tipos de atividade (a gestão lê, Configurações em Editar grava, nome repetido 409),
o local principal (marcar um desmarca o anterior do mesmo cliente) e o "Prazo" da OS (deadline_at)
no POST e no PATCH /tickets (omitido mantém, null apaga). Só dados fictícios."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.core.config import settings
from app.core.enums import TicketPriority
from app.main import CONSTRAINT_MESSAGES
from app.models import Location, SlaPolicy
from tests.conftest import World, requires_db
from tests.test_api import create

pytestmark = requires_db

API = settings.API_PREFIX

CATALOGS = [
    ("/service-agreements", "Já existe um acordo de atendimento com este nome",
     "Acordo de atendimento não encontrado"),
    ("/task-types", "Já existe um tipo de atividade com este nome",
     "Tipo de atividade não encontrado"),
]  # fmt: skip


# ------------------------------------------------------------------ cadastros mínimos


@pytest.mark.parametrize(("path", "taken", "missing"), CATALOGS)
async def test_catalog_crud_and_guards(
    client: AsyncClient, world: World, path: str, taken: str, missing: str
) -> None:
    url = f"{API}{path}"
    # Ler: toda a gestão; o técnico não. Gravar: Configurações em Editar (o analista não tem).
    assert (await client.get(url, headers=world.analyst.headers)).json() == []
    assert (await client.get(url, headers=world.tech.headers)).status_code == 403
    r = await client.post(url, json={"name": "Ouro"}, headers=world.analyst.headers)
    assert r.status_code == 403, r.text
    r = await client.post(url, json={"name": "Ouro"}, headers=world.tech.headers)
    assert r.status_code == 403, r.text

    r = await client.post(
        url, json={"name": "  Contrato   Ouro "}, headers=world.supervisor.headers
    )
    assert r.status_code == 201, r.text
    gold = r.json()
    assert set(gold) == {"id", "name", "is_active"}
    assert (gold["name"], gold["is_active"]) == ("Contrato Ouro", True)
    r = await client.post(url, json={"name": "contráto OURO"}, headers=world.admin.headers)
    assert (r.status_code, r.json()["detail"]) == (409, taken)
    r = await client.post(url, json={"name": " x "}, headers=world.admin.headers)
    assert r.status_code == 422, r.text
    r = await client.post(url, json={"name": "Contrato Prata"}, headers=world.admin.headers)
    silver = r.json()

    # Renomear para um nome que já existe: 409; null é ignorado; desativar some da lista.
    r = await client.patch(
        f"{url}/{silver['id']}", json={"name": "CONTRATO OURO"}, headers=world.admin.headers
    )
    assert (r.status_code, r.json()["detail"]) == (409, taken)
    r = await client.patch(
        f"{url}/{silver['id']}",
        json={"name": None, "is_active": False},
        headers=world.supervisor.headers,
    )
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["is_active"]) == ("Contrato Prata", False)
    r = await client.patch(
        f"{url}/{gold['id']}", json={"name": "Contrato Ouro Plus"}, headers=world.admin.headers
    )
    assert r.json()["name"] == "Contrato Ouro Plus"
    r = await client.patch(
        f"{url}/{uuid.uuid4()}", json={"name": "Nada"}, headers=world.admin.headers
    )
    assert (r.status_code, r.json()["detail"]) == (404, missing)

    listed = (await client.get(url, headers=world.analyst.headers)).json()
    assert [i["name"] for i in listed] == ["Contrato Ouro Plus"]
    every = (
        await client.get(url, params={"include_inactive": True}, headers=world.analyst.headers)
    ).json()
    assert [i["name"] for i in every] == ["Contrato Ouro Plus", "Contrato Prata"]
    found = (
        await client.get(
            url, params={"q": "PRATA", "include_inactive": True}, headers=world.analyst.headers
        )
    ).json()
    assert [i["id"] for i in found] == [silver["id"]]


def test_catalog_constraint_messages() -> None:
    assert CONSTRAINT_MESSAGES["uq_service_agreements_name"] == CATALOGS[0][1]
    assert CONSTRAINT_MESSAGES["uq_task_types_name"] == CATALOGS[1][1]
    assert "uq_locations_primary" in CONSTRAINT_MESSAGES


# ------------------------------------------------------------------ local principal


async def test_primary_location_is_one_per_customer(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    customer = world.customer_id
    base = f"{API}/customers/{customer}/locations"
    # O local que já existe começa sem a marca (padrão false) e a saída traz o campo.
    r = await client.get(f"{API}/locations/{world.location_id}", headers=world.analyst.headers)
    assert r.json()["is_primary"] is False

    r = await client.post(
        base, json={"name": "Loja Exemplo", "is_primary": True}, headers=world.supervisor.headers
    )
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["is_primary"] is True
    r = await client.post(
        base,
        json={"name": "Loja Exemplo Centro", "is_primary": True},
        headers=world.supervisor.headers,
    )
    second = r.json()
    assert second["is_primary"] is True
    r = await client.get(f"{API}/locations/{first['id']}", headers=world.analyst.headers)
    assert r.json()["is_primary"] is False

    # Outro cliente tem o principal dele.
    other = await client.post(
        f"{API}/customers", json={"name": "Outro Cliente Exemplo"}, headers=world.supervisor.headers
    )
    r = await client.post(
        f"{API}/customers/{other.json()['id']}/locations",
        json={"name": "Loja Exemplo Norte", "is_primary": True},
        headers=world.supervisor.headers,
    )
    third = r.json()
    assert third["is_primary"] is True

    # Marcar na edição desmarca o anterior do mesmo cliente; mandar de novo não muda nada.
    for _ in range(2):
        r = await client.patch(
            f"{API}/locations/{world.location_id}",
            json={"is_primary": True},
            headers=world.supervisor.headers,
        )
        assert r.status_code == 200 and r.json()["is_primary"] is True
    async with async_sessionmaker(engine)() as db:
        flags = {str(loc.id): loc.is_primary for loc in await db.scalars(select(Location))}
    assert flags == {
        world.location_id: True,
        first["id"]: False,
        second["id"]: False,
        third["id"]: True,
    }
    # Desmarcar deixa o cliente sem principal; null é recusado; editar outra coisa não mexe.
    r = await client.patch(
        f"{API}/locations/{world.location_id}",
        json={"is_primary": None},
        headers=world.supervisor.headers,
    )
    assert r.status_code == 422, r.text
    r = await client.patch(
        f"{API}/locations/{second['id']}", json={"code": "L2"}, headers=world.supervisor.headers
    )
    assert r.json()["is_primary"] is False
    r = await client.patch(
        f"{API}/locations/{world.location_id}",
        json={"is_primary": False},
        headers=world.supervisor.headers,
    )
    assert r.json()["is_primary"] is False
    listed = (await client.get(base, headers=world.analyst.headers)).json()
    assert {loc["is_primary"] for loc in listed} == {False}


# ------------------------------------------------------------------ "Prazo" da OS


async def test_sla_policies_show_the_contract_id(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """O id da política de SLA é o `deadlineContract.id` da integração: a listagem passa a trazê-lo
    (o resto igual)."""
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        policy = SlaPolicy(
            priority=TicketPriority.LOW, response_minutes=240, resolution_minutes=1440
        )
        db.add(policy)
        await db.commit()
    r = await client.get(f"{API}/sla-policies", headers=world.analyst.headers)
    assert r.status_code == 200, r.text
    policies = r.json()
    assert [p["id"] for p in policies if p["priority"] == "low"] == [str(policy.id)]
    for item in policies:
        assert set(item) == {"id", "priority", "response_minutes", "resolution_minutes"}
        # Sem linha gravada, a prioridade usa o padrão e não tem id (não serve de contrato).
        if item["priority"] != "low":
            assert item["id"] is None


async def test_deadline_on_create_and_patch(client: AsyncClient, world: World) -> None:
    # Sem o campo, a OS nasce sem prazo (o POST /tickets de sempre).
    plain = await create(client, world)
    assert plain["deadline_at"] is None
    for key in ("external_id", "latitude", "longitude", "service_agreement", "task_type"):
        assert plain[key] is None, key
    assert plain["request_ticket"] is None

    t = await create(client, world, deadline_at="2026-12-20")
    assert t["deadline_at"] == "2026-12-20"
    url = f"{API}/tickets/{t['id']}"
    sup = world.supervisor.headers

    # Omitido mantém.
    r = await client.patch(url, json={"title": "Impressora atolando na Loja Exemplo"}, headers=sup)
    assert r.status_code == 200 and r.json()["deadline_at"] == "2026-12-20"
    # Outra data: muda e vai para o histórico (como os outros campos do PATCH).
    r = await client.patch(url, json={"deadline_at": "2026-12-24"}, headers=sup)
    assert r.status_code == 200 and r.json()["deadline_at"] == "2026-12-24"
    events = (await client.get(f"{url}/events", headers=sup)).json()
    changes = [e["data"]["changes"] for e in events if e["event_type"] == "updated"]
    assert {"deadline_at": ["2026-12-20", "2026-12-24"]} in changes
    # Data inválida: 422 com o rótulo "Prazo".
    r = await client.patch(url, json={"deadline_at": "24/12/2026"}, headers=sup)
    assert r.status_code == 422
    assert r.json()["detail"][0]["label"] == "Prazo"
    # O técnico responsável não recebe o prazo.
    await client.patch(url, json={"assignee_id": str(world.tech.user.id)}, headers=sup)
    tech = (await client.get(url, headers=world.tech.headers)).json()
    assert tech["deadline_at"] is None
    # null apaga.
    r = await client.patch(url, json={"deadline_at": None}, headers=sup)
    assert r.status_code == 200 and r.json()["deadline_at"] is None
