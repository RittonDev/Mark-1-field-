"""Sincronização do app do técnico: lote robusto, idempotência, resposta enxuta, impasse que devolve
o lote inteiro (503), revogação, paginação do pull e registro do aparelho para o push."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.api.routes import sync as sync_routes
from app.core.config import settings
from app.core.enums import DevicePlatform
from app.main import CONCURRENT_WRITE
from app.models import DeviceToken, SyncOperation
from app.services import parts, sync
from app.services import tickets as tickets_svc
from tests.conftest import World, requires_db
from tests.test_api import create, transition
from tests.test_offers import capture

pytestmark = requires_db

API = settings.API_PREFIX


class _DriverError(Exception):
    """O erro do driver como o adaptador do asyncpg entrega: com o SQLSTATE em `sqlstate`."""

    def __init__(self, message: str, sqlstate: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def op(ticket_id: str, kind: str, payload: dict, **extra: object) -> dict:
    return {
        "client_op_id": uuid.uuid4().hex,
        "type": kind,
        "ticket_id": ticket_id,
        "payload": payload,
        **extra,
    }


async def push(client: AsyncClient, headers: dict, *ops: dict) -> dict:
    r = await client.post(f"{API}/sync/push", json={"operations": list(ops)}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def test_bad_operation_does_not_block_the_batch(
    client: AsyncClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    th = world.tech.headers
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    res = await push(
        client,
        th,
        op(t["id"], "transition", {"to_status": "en_route"}),
        op(t["id"], "form_answers", {"answers": {"x": 1}}),  # sem form_id
        op(t["id"], "form_answers", {"form_id": str(uuid.uuid4()), "answers": {}}),
    )
    assert [r["status"] for r in res["results"]] == ["applied", "rejected", "rejected"]
    assert res["results"][1]["error"] == "Formulário inválido"
    assert res["results"][0]["ticket"]["status"] == "en_route"

    # Defeito inesperado numa operação: ela volta recusada (sem 500) e as outras seguem.
    async def boom(*_: object, **__: object) -> None:
        raise RuntimeError("falha inesperada")

    monkeypatch.setattr(parts, "create", boom)
    res = await push(
        client,
        th,
        op(t["id"], "part_request", {"description": "Fonte ATX"}),
        op(t["id"], "transition", {"to_status": "in_progress"}),
    )
    assert [r["status"] for r in res["results"]] == ["rejected", "applied"]
    assert res["results"][0]["error"] == sync.UNEXPECTED
    assert res["results"][1]["ticket"]["status"] == "in_progress"


async def test_failed_operation_keeps_the_events_of_the_ones_applied(
    client: AsyncClient, world: World
) -> None:
    """Uma operação que o banco recusa (texto com caractere nulo) é desfeita no meio do lote; a
    anterior, da mesma OS, já valeu: o lote responde normalmente e o evento dela sai."""
    an, th = world.analyst.headers, world.tech.headers
    reason = (
        await client.post(
            f"{API}/unproductive-reasons",
            json={"name": "Loja fechada", "responsibility": "customer"},
            headers=an,
        )
    ).json()
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    res = await push(
        client,
        th,
        op(t["id"], "transition", {"to_status": "en_route"}),
        op(t["id"], "unproductive", {"reason_id": reason["id"], "note": "Loja\u0000fechada"}),
    )
    assert [r["status"] for r in res["results"]] == ["applied", "rejected"]
    assert res["results"][1]["error"] == sync.UNEXPECTED
    assert {r["ticket"]["status"] for r in res["results"]} == {"en_route"}
    assert res["results"][0]["ticket"]["unproductive_count"] == 0


async def test_deadlock_sends_the_whole_batch_back(
    client: AsyncClient,
    world: World,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Impasse (40P01) ou falha de serialização (40001) com outra gravação numa operação: o push
    inteiro responde 503 CONCURRENT_WRITE e nada fica gravado (nem a operação anterior do mesmo
    lote, com a atividade dela, nem o registro das operações, nem aviso em tempo real). Como
    "rejected", o app descartaria a ação; com o 503, mantém a fila (SERVER_DOWN em
    mobile/src/lib/sync.ts) e reenvia o lote, que entra inteiro. Outro erro do banco continua
    recusando só aquela operação."""
    th = world.tech.headers
    one = await create(client, world, assignee_id=str(world.tech.user.id))
    two = await create(client, world, title="Outra", assignee_id=str(world.tech.user.id))
    real = tickets_svc.transition_ticket
    collision = {"sqlstate": "40P01"}
    applied: list[str] = []

    async def collide(db: Any, ticket: Any, *args: Any, **kwargs: Any) -> Any:
        if str(ticket.id) == two["id"]:
            error = _DriverError("outra gravação ao mesmo tempo", collision["sqlstate"])
            raise OperationalError("UPDATE tickets", {}, error)
        done = await real(db, ticket, *args, **kwargs)
        applied.append(str(ticket.id))
        return done

    monkeypatch.setattr(tickets_svc, "transition_ticket", collide)
    published = capture(monkeypatch)
    caplog.set_level(logging.INFO)
    batch = [op(t["id"], "transition", {"to_status": "en_route"}) for t in (one, two)]
    for sqlstate in ("40P01", "40001"):
        collision["sqlstate"] = sqlstate
        applied.clear()
        caplog.clear()
        r = await client.post(f"{API}/sync/push", json={"operations": batch}, headers=th)
        assert (r.status_code, r.json()) == (503, {"detail": CONCURRENT_WRITE}), sqlstate
        assert applied == [one["id"]]  # a 1ª entrou antes do impasse e saiu junto
        assert published == []
        # Nada de "Falha ao aplicar a operação": não virou recusa.
        assert not any(rec.name == sync.__name__ for rec in caplog.records)
        warnings = [rec.getMessage() for rec in caplog.records if rec.name == "maxxchamados"]
        assert warnings == [
            f"Gravação desfeita pelo banco (SQLSTATE {sqlstate}) em POST {API}/sync/push"
        ]
        async with engine.connect() as conn:
            assert await conn.scalar(select(func.count()).select_from(SyncOperation)) == 0
            statuses = (await conn.execute(text("SELECT DISTINCT status FROM tickets"))).all()
            assert [row[0] for row in statuses] == ["assigned"]
            moved = await conn.scalar(
                text(
                    "SELECT (SELECT count(*) FROM ticket_events WHERE to_value = 'en_route')"
                    " + (SELECT count(*) FROM ticket_activities WHERE en_route_at IS NOT NULL)"
                )
            )
            assert moved == 0

    # O app reenvia o mesmo lote (a fila ficou): sem o impasse, as duas entram (nada "duplicate").
    monkeypatch.setattr(tickets_svc, "transition_ticket", real)
    res = await push(client, th, *batch)
    assert [x["status"] for x in res["results"]] == ["applied", "applied"]
    assert {x["ticket"]["status"] for x in res["results"]} == {"en_route"}

    # Outro erro do banco (comando cancelado, 57014): só a operação dele volta recusada.
    monkeypatch.setattr(tickets_svc, "transition_ticket", collide)
    collision["sqlstate"] = "57014"
    res = await push(
        client, th, *(op(t["id"], "transition", {"to_status": "in_progress"}) for t in (one, two))
    )
    assert [x["status"] for x in res["results"]] == ["applied", "rejected"]
    assert res["results"][1]["error"] == sync.UNEXPECTED
    assert [x["ticket"]["status"] for x in res["results"]] == ["in_progress", "en_route"]


async def test_operation_recorded_by_another_send_is_duplicate(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """O primeiro envio (que o app abandonou) gravou a operação: o reenvio não aplica de novo."""
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    client_op_id = "op-reenvio-0001"
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        db.add(
            SyncOperation(
                user_id=world.tech.user.id,
                client_op_id=client_op_id,
                op_type="transition",
                ticket_id=uuid.UUID(t["id"]),
                status="applied",
            )
        )
        await db.commit()
    again = op(t["id"], "transition", {"to_status": "en_route"}, client_op_id=client_op_id)
    res = await push(client, world.tech.headers, again)
    assert res["results"][0]["status"] == "duplicate"
    assert res["results"][0]["ticket"]["status"] == "assigned"  # nada foi reaplicado


async def test_results_share_the_final_ticket(client: AsyncClient, world: World) -> None:
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    res = await push(
        client,
        world.tech.headers,
        op(t["id"], "transition", {"to_status": "en_route"}),
        op(t["id"], "transition", {"to_status": "in_progress"}),
        op(t["id"], "comment", {"body": "não faz parte do app"}),
    )
    assert [r["status"] for r in res["results"]] == ["applied", "applied", "rejected"]
    versions = {r["ticket"]["version"] for r in res["results"]}
    statuses = {r["ticket"]["status"] for r in res["results"]}
    assert len(versions) == 1 and statuses == {"in_progress"}


async def test_change_already_done_by_the_office_is_applied(
    client: AsyncClient, world: World
) -> None:
    """O técnico esqueceu de iniciar, a central iniciou por ele; o que ele fez offline chega
    depois e não vira "recusado"."""
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    await transition(client, world.analyst.headers, t, "in_progress")
    res = await push(
        client, world.tech.headers, op(t["id"], "transition", {"to_status": "in_progress"})
    )
    assert res["results"][0]["status"] == "applied"
    assert res["results"][0]["error"] is None
    events = (
        await client.get(f"{API}/tickets/{t['id']}/events", headers=world.analyst.headers)
    ).json()
    starts = [e for e in events if e["to_value"] == "in_progress"]
    assert len(starts) == 1  # nenhum evento repetido


async def test_offline_action_keeps_the_device_time_as_evidence(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    async with engine.begin() as conn:  # aberta de manhã
        await conn.execute(
            text("UPDATE tickets SET created_at = created_at - interval '3 hours' WHERE id = :i"),
            {"i": uuid.UUID(t["id"])},
        )
    pressed = datetime.now(UTC) - timedelta(minutes=90)
    res = await push(
        client,
        world.tech.headers,
        op(
            t["id"],
            "transition",
            {"to_status": "in_progress"},
            client_timestamp=pressed.isoformat(),
        ),
    )
    assert res["results"][0]["status"] == "applied"
    # O horário da OS é o do servidor; a hora do botão fica como evidência.
    arrived = datetime.fromisoformat(res["results"][0]["ticket"]["arrived_at"])
    assert datetime.now(UTC) - arrived < timedelta(minutes=5)
    events = (
        await client.get(f"{API}/tickets/{t['id']}/events", headers=world.analyst.headers)
    ).json()
    start = next(
        e for e in events if e["event_type"] == "status_changed" and e["to_value"] == "in_progress"
    )
    assert datetime.fromisoformat(start["data"]["declared_at"]) == pressed
    assert 5300 < start["data"]["sync_delay_s"] < 5500
    day = (await client.get(f"{API}/activities/day", headers=world.analyst.headers)).json()
    item = next(a for a in day["activities"] if a["ticket"]["id"] == t["id"])
    assert datetime.fromisoformat(item["arrived_declared_at"]) == pressed

    # Relógio do aparelho no futuro: ignorado.
    other = await create(client, world, title="Outra", assignee_id=str(world.tech.user.id))
    future = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    await push(
        client,
        world.tech.headers,
        op(other["id"], "transition", {"to_status": "en_route"}, client_timestamp=future),
    )
    events = (
        await client.get(f"{API}/tickets/{other['id']}/events", headers=world.analyst.headers)
    ).json()
    going = next(e for e in events if e["to_value"] == "en_route")
    assert "declared_at" not in (going["data"] or {})


async def test_pull_revokes_the_visit_the_helper_left(client: AsyncClient, world: World) -> None:
    helper = world.tech_other
    t = await create(
        client,
        world,
        assignee_id=str(world.tech.user.id),
        helper_ids=[str(helper.user.id)],
    )
    first = (await client.get(f"{API}/sync/pull", headers=helper.headers)).json()
    assert t["id"] in {x["id"] for x in first["tickets"]}
    current = (await client.get(f"{API}/tickets/{t['id']}", headers=world.analyst.headers)).json()
    r = await client.patch(
        f"{API}/tickets/{t['id']}",
        json={"helper_ids": [], "expected_version": current["version"]},
        headers=world.analyst.headers,
    )
    assert r.status_code == 200, r.text
    delta = (
        await client.get(
            f"{API}/sync/pull", params={"since": first["server_time"]}, headers=helper.headers
        )
    ).json()
    assert t["id"] in delta["revoked_ticket_ids"]
    # O responsável continua com a OS.
    mine = (
        await client.get(
            f"{API}/sync/pull", params={"since": first["server_time"]}, headers=world.tech.headers
        )
    ).json()
    assert t["id"] not in mine["revoked_ticket_ids"]


async def test_pull_pages_through_a_mass_update(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mais OS com o mesmo updated_at do que cabe na página: o cursor avança mesmo assim."""
    monkeypatch.setattr(sync, "PULL_LIMIT", 2)
    ids = {
        (await create(client, world, title=f"Lote {n}", assignee_id=str(world.tech.user.id)))["id"]
        for n in range(3)
    }
    async with engine.begin() as conn:  # atualização em massa: o mesmo instante para todas
        await conn.execute(text("UPDATE tickets SET updated_at = now() - interval '1 hour'"))
    page = (await client.get(f"{API}/sync/pull", headers=world.tech.headers)).json()
    assert page["has_more"] is True
    assert {x["id"] for x in page["tickets"]} == ids
    rest = (
        await client.get(
            f"{API}/sync/pull", params={"since": page["server_time"]}, headers=world.tech.headers
        )
    ).json()
    assert rest["tickets"] == [] and rest["has_more"] is False


class AndroidOnlyPush:
    """Provedor de teste: entrega o push só nos aparelhos Android."""

    def delivers(self, platform: DevicePlatform) -> bool:
        return platform == DevicePlatform.ANDROID

    async def send(self, tokens: list[str], title: str, body: str, data: dict[str, str]) -> None:
        return None


async def test_device_registration_says_whether_push_is_live(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O app só deixa de avisar sozinho (notificação local) quando o servidor entrega o push."""
    th = world.tech.headers
    android = {"platform": "android", "token": "token-de-teste-0001", "app_version": "0.1.0"}
    r = await client.post(f"{API}/devices", json=android, headers=th)
    assert r.status_code == 200, r.text
    assert r.json() == {"push": "simulated"}  # LogPushProvider: nenhum aparelho recebe

    # O app registra de novo a cada abertura: o mesmo token não vira outro aparelho.
    r = await client.post(f"{API}/devices", json=android, headers=th)
    assert r.status_code == 200, r.text
    same_token = DeviceToken.token == android["token"]
    async with engine.connect() as conn:
        rows = await conn.scalar(select(func.count()).select_from(DeviceToken).where(same_token))
    assert rows == 1

    monkeypatch.setattr(sync_routes, "get_provider", AndroidOnlyPush)
    r = await client.post(f"{API}/devices", json=android, headers=th)
    assert r.json() == {"push": "live"}
    ios = {"platform": "ios", "token": "token-de-teste-0002", "app_version": "0.1.0"}
    r = await client.post(f"{API}/devices", json=ios, headers=th)
    assert r.status_code == 200 and r.json() == {"push": "simulated"}

    # Sair da conta tira só o aparelho do próprio técnico.
    other = {"platform": "android", "token": "token-de-teste-0003"}
    r = await client.post(f"{API}/devices", json=other, headers=world.tech_other.headers)
    assert r.status_code == 200, r.text
    assert (await client.delete(f"{API}/devices/{other['token']}", headers=th)).status_code == 404
    assert (await client.delete(f"{API}/devices/{android['token']}", headers=th)).status_code == 204
