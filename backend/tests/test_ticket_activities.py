"""Atividades da OS (Elo por pontos, Etapa 2): a máquina pelo fluxo da OS (API e sync), a invariante
I depois de cada passo, a correção de quem atendeu, a agenda, a improdutiva, os horários corrigidos,
a hora do aparelho que chega depois ("já aplicada"), a rota e a falha da montagem pelo histórico (a
montagem de verdade tem os testes dela; aqui ela é trocada por um dublê). Dados fictícios.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.enums import ActivityResult, ActivitySource, ArrivalSource, TicketStatus
from app.db.errors import constraint_name
from app.main import _JOBS, integrity_message
from app.models import Ticket, User
from app.schemas.ticket import CommentCreate, TicketUpdate
from app.services import ticket_activities, ticket_activities_history
from app.services import tickets as tickets_svc
from app.services.push import _push_targets
from app.services.ticket_activities import Facts, Row
from tests.conftest import World, requires_db
from tests.test_access import set_access
from tests.test_api import create, transition
from tests.test_b1_sync import op, push
from tests.test_offers import capture, make_technician, open_offer, send

API = settings.API_PREFIX
R = ActivityResult
OPEN = {s.value for s in ticket_activities.OPEN_STATES}
OPEN_PHRASE = "Esta OS já tem uma atividade em aberto. Tente de novo"


def at(**delta: float) -> str:
    return (datetime.now(UTC) + timedelta(**delta)).isoformat()


def iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # Como a sessão da API: sem autoflush.
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def rows(engine: AsyncEngine, ticket_id: object) -> list[dict[str, Any]]:
    """As atividades da OS direto do banco, em ordem de seq."""
    async with engine.connect() as conn:
        found = await conn.execute(
            text("SELECT * FROM ticket_activities WHERE ticket_id = :t ORDER BY seq"),
            {"t": uuid.UUID(str(ticket_id))},
        )
        return [dict(r) for r in found.mappings()]


async def invariant(engine: AsyncEngine, ticket_id: object) -> None:
    """Invariante I: OS aberta com responsável T tem exatamente uma atividade em aberto, de T; fora
    disso, nenhuma."""
    tid = uuid.UUID(str(ticket_id))
    async with engine.connect() as conn:
        status, assignee = (
            await conn.execute(
                text("SELECT status, assignee_id FROM tickets WHERE id = :t"), {"t": tid}
            )
        ).one()
        opens = [
            r[0]
            for r in await conn.execute(
                text(
                    "SELECT technician_id FROM ticket_activities"
                    " WHERE ticket_id = :t AND result = 'open'"
                ),
                {"t": tid},
            )
        ]
    if status in OPEN and assignee is not None:
        assert opens == [assignee], (status, assignee, opens)
    else:
        assert opens == [], (status, assignee, opens)


async def sql(engine: AsyncEngine, statement: str, **params: object) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(statement), params)


async def opened_hours_ago(engine: AsyncEngine, ticket_id: object, hours: int = 3) -> None:
    """A OS aberta horas atrás (a hora do aparelho só vale depois da abertura)."""
    await sql(
        engine,
        "UPDATE tickets SET created_at = created_at - make_interval(hours => :h) WHERE id = :t",
        h=hours,
        t=uuid.UUID(str(ticket_id)),
    )


async def shift_back(engine: AsyncEngine, ticket_id: object, minutes: int) -> None:
    """Tudo o que já aconteceu na OS (histórico, atividades, chegada e agenda) fica `minutes` mais
    cedo: o passo seguinte acontece `minutes` depois."""
    tid = uuid.UUID(str(ticket_id))
    iv = "make_interval(mins => :m)"
    await sql(
        engine,
        f"UPDATE ticket_events SET created_at = created_at - {iv} WHERE ticket_id = :t",
        m=minutes,
        t=tid,
    )
    await sql(
        engine,
        "UPDATE ticket_activities SET"
        f" opened_at = opened_at - {iv}, en_route_at = en_route_at - {iv},"
        f" arrived_at = arrived_at - {iv}, finished_at = finished_at - {iv},"
        f" scheduled_start = scheduled_start - {iv}, scheduled_end = scheduled_end - {iv},"
        f" scheduled_set_at = scheduled_set_at - {iv} WHERE ticket_id = :t",
        m=minutes,
        t=tid,
    )
    await sql(
        engine,
        "UPDATE tickets SET"
        f" arrived_at = arrived_at - {iv}, work_started_at = work_started_at - {iv},"
        f" scheduled_start = scheduled_start - {iv}, scheduled_end = scheduled_end - {iv},"
        f" resolved_at = resolved_at - {iv} WHERE id = :t",
        m=minutes,
        t=tid,
    )


async def get(client: AsyncClient, world: World, ticket: dict) -> dict:
    r = await client.get(f"{API}/tickets/{ticket['id']}", headers=world.analyst.headers)
    assert r.status_code == 200, r.text
    return r.json()


async def assign(
    client: AsyncClient, headers: dict, ticket: dict, user_id: object, **extra: object
) -> dict:
    r = await client.post(
        f"{API}/tickets/{ticket['id']}/assign",
        json={
            "assignee_id": str(user_id) if user_id else None,
            "expected_version": ticket["version"],
            **extra,
        },
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


async def patch(client: AsyncClient, headers: dict, ticket: dict, **body: object) -> dict:
    r = await client.patch(
        f"{API}/tickets/{ticket['id']}",
        json={"expected_version": ticket["version"], **body},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


async def reason(client: AsyncClient, world: World) -> dict:
    r = await client.post(
        f"{API}/unproductive-reasons",
        json={"name": "Cliente ausente", "responsibility": "customer"},
        headers=world.analyst.headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


async def unproductive(client: AsyncClient, headers: dict, ticket: dict, reason_id: str) -> dict:
    r = await client.post(
        f"{API}/tickets/{ticket['id']}/unproductive",
        json={"reason_id": reason_id, "expected_version": ticket["version"]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


async def put_times(client: AsyncClient, world: World, ticket: dict, **body: object) -> dict:
    r = await client.put(
        f"{API}/tickets/{ticket['id']}/times",
        json={
            "reason": "Técnico esqueceu de marcar",
            "expected_version": ticket["version"],
            **body,
        },
        headers=world.analyst.headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ fluxo


@requires_db
async def test_create_with_and_without_technician(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Sem técnico, nenhuma atividade; com técnico, a 1ª em aberto (nativa, seq 1) com os
    auxiliares sem ele; a agenda futura entra com o carimbo da abertura e a do passado também, com o
    carimbo de agora (depois do próprio início)."""
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    bare = await create(client, world)
    assert await rows(engine, bare["id"]) == []
    await invariant(engine, bare["id"])

    planned = await create(
        client,
        world,
        title="Com agenda",
        assignee_id=str(alfa),
        helper_ids=[str(beta)],
        scheduled_start=at(days=2),
    )
    [a] = await rows(engine, planned["id"])
    assert (a["seq"], a["source"], a["result"], a["technician_id"]) == (1, "native", "open", alfa)
    assert a["helper_ids"] == [beta]
    assert a["scheduled_start"] == iso(planned["scheduled_start"])
    assert a["scheduled_end"] == iso(planned["scheduled_end"]) if planned["scheduled_end"] else True
    assert a["scheduled_set_at"] == a["opened_at"]
    assert a["finished_at"] is None and a["arrived_at"] is None
    await invariant(engine, planned["id"])

    late = await create(
        client,
        world,
        title="Agenda no passado",
        assignee_id=str(alfa),
        scheduled_start=at(hours=-3),
        allow_conflict=True,
    )
    [b] = await rows(engine, late["id"])
    assert b["scheduled_start"] == iso(late["scheduled_start"])
    assert b["scheduled_set_at"] == b["opened_at"] > b["scheduled_start"]
    await invariant(engine, late["id"])

    # Sem correção de horário, `times_corrected` é NULL de verdade (não o JSON `null`): a
    # conferência da publicação e a Etapa 3 consultam com IS NULL.
    async with engine.connect() as conn:
        kinds = (
            await conn.execute(
                text(
                    "SELECT count(*) FILTER (WHERE times_corrected IS NULL),"
                    " count(*) FILTER (WHERE jsonb_typeof(times_corrected) = 'null')"
                    " FROM ticket_activities WHERE ticket_id IN (:a, :b)"
                ),
                {"a": uuid.UUID(planned["id"]), "b": uuid.UUID(late["id"])},
            )
        ).one()
    assert tuple(kinds) == (2, 0)


@requires_db
async def test_assign_swap_field_close(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Atribuir abre a atividade; trocar antes da visita leva a agenda futura; saída e chegada pelo
    app; pausa e retomada não mexem na chegada; concluir fecha a aberta; fechar não muda nada."""
    an, th = world.analyst.headers, world.tech.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    t = await create(client, world, scheduled_start=at(days=1))
    assert await rows(engine, t["id"]) == []

    t = await assign(client, an, t, alfa)
    [a1] = await rows(engine, t["id"])
    assert (a1["technician_id"], a1["result"]) == (alfa, "open")
    assert a1["scheduled_start"] == iso(t["scheduled_start"])
    await invariant(engine, t["id"])

    t = await assign(client, an, t, beta)
    a1, a2 = await rows(engine, t["id"])
    assert (a1["result"], a1["technician_id"]) == ("reassigned", alfa)
    assert a1["finished_at"] is not None and a1["scheduled_start"] == iso(t["scheduled_start"])
    assert (a2["seq"], a2["result"], a2["technician_id"]) == (2, "open", beta)
    assert a2["scheduled_start"] == iso(t["scheduled_start"])
    assert a2["scheduled_set_at"] == a2["opened_at"]
    await invariant(engine, t["id"])

    t = await assign(client, an, t, alfa)
    t = await transition(client, th, t, "en_route")
    a3 = (await rows(engine, t["id"]))[-1]
    assert (a3["seq"], a3["technician_id"]) == (3, alfa)
    assert a3["en_route_at"] is not None and a3["en_route_declared_at"] is None
    await invariant(engine, t["id"])

    t = await transition(client, th, t, "in_progress")
    a3 = (await rows(engine, t["id"]))[-1]
    assert a3["arrived_at"] == iso(t["arrived_at"])
    assert (a3["arrival_source"], a3["arrived_declared_at"]) == ("app", None)
    await invariant(engine, t["id"])

    t = await transition(client, an, t, "on_hold_customer")
    t = await transition(client, th, t, "in_progress")
    again = (await rows(engine, t["id"]))[-1]
    assert again["arrived_at"] == a3["arrived_at"] and again["result"] == "open"
    await invariant(engine, t["id"])

    t = await transition(client, th, t, "resolved", resolution_notes="Cabo trocado")
    done = (await rows(engine, t["id"]))[-1]
    assert done["result"] == "completed" and done["finished_at"] == iso(t["resolved_at"])
    await invariant(engine, t["id"])

    t = await transition(client, an, t, "closed")
    assert (await rows(engine, t["id"]))[-1] == done
    assert len(await rows(engine, t["id"])) == 3
    await invariant(engine, t["id"])


@requires_db
async def test_swap_after_overdue_schedule_leaves_it_behind(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Trocar o técnico depois da agenda vencida: a atividade nova nasce sem ela."""
    an = world.analyst.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    t = await create(
        client, world, assignee_id=str(alfa), scheduled_start=at(hours=-2), allow_conflict=True
    )
    t = await assign(client, an, t, beta, allow_conflict=True)
    a1, a2 = await rows(engine, t["id"])
    assert (a1["technician_id"], a1["result"]) == (alfa, "reassigned")
    assert a1["scheduled_start"] == iso(t["scheduled_start"])
    assert (a2["technician_id"], a2["result"]) == (beta, "open")
    assert (a2["scheduled_start"], a2["scheduled_set_at"]) == (None, None)
    await invariant(engine, t["id"])


@requires_db
async def test_arrival_offline_and_by_the_central(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Saída e chegada sem internet (a hora do aparelho fica, com a distância até a loja) e a
    chegada marcada pela central."""
    await sql(
        engine,
        "UPDATE locations SET latitude = -23.55, longitude = -46.63 WHERE id = :i",
        i=uuid.UUID(world.location_id),
    )
    th = world.tech.headers
    alfa = world.tech.user.id
    t = await create(client, world, assignee_id=str(alfa))
    await opened_hours_ago(engine, t["id"])
    going, there = (
        datetime.now(UTC) - timedelta(minutes=100),
        datetime.now(UTC) - timedelta(minutes=90),
    )
    gps = {"latitude": -23.551, "longitude": -46.631}
    res = await push(
        client,
        th,
        op(t["id"], "transition", {"to_status": "en_route"}, client_timestamp=going.isoformat()),
        op(
            t["id"],
            "transition",
            {"to_status": "in_progress", **gps},
            client_timestamp=there.isoformat(),
        ),
    )
    assert [r["status"] for r in res["results"]] == ["applied", "applied"]
    [a] = await rows(engine, t["id"])
    assert a["en_route_declared_at"] == going and a["arrived_declared_at"] == there
    assert a["arrival_source"] == "app_offline"
    assert isinstance(a["arrival_distance_m"], int) and 0 < a["arrival_distance_m"] < 1000
    await invariant(engine, t["id"])

    central = await create(client, world, title="Pela central", assignee_id=str(alfa))
    central = await transition(client, world.analyst.headers, central, "in_progress")
    [c] = await rows(engine, central["id"])
    assert (c["arrival_source"], c["arrived_declared_at"]) == ("central", None)
    assert c["arrived_at"] == iso(central["arrived_at"])


@requires_db
async def test_cancel_and_reopen(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """Cancelar fecha a aberta como cancelada; reabrir abre o retorno sem a agenda vencida."""
    an = world.analyst.headers
    alfa = world.tech.user.id
    t = await create(
        client, world, assignee_id=str(alfa), scheduled_start=at(hours=-1), allow_conflict=True
    )
    t = await transition(client, an, t, "cancelled", note="Cliente desistiu")
    [a1] = await rows(engine, t["id"])
    assert a1["result"] == "cancelled" and a1["finished_at"] is not None
    await invariant(engine, t["id"])

    t = await transition(client, an, t, "reopened", note="Cliente pediu de novo")
    a1, a2 = await rows(engine, t["id"])
    assert (a2["seq"], a2["result"], a2["technician_id"]) == (2, "open", alfa)
    assert (a2["scheduled_start"], a2["scheduled_set_at"]) == (None, None)
    await invariant(engine, t["id"])


@requires_db
async def test_unproductive_closes_and_opens(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """A improdutiva fecha a aberta (com o motivo) e abre outra do técnico: sem agenda quando a OS
    a tira; com a agenda nova quando a central já tinha remarcado para outro dia (fica)."""
    th, an = world.tech.headers, world.analyst.headers
    alfa = world.tech.user.id
    why = await reason(client, world)

    t = await create(client, world, assignee_id=str(alfa), scheduled_start=at(hours=1))
    t = await transition(client, th, t, "en_route")
    t = await transition(client, th, t, "in_progress")
    t = await unproductive(client, th, t, why["id"])
    a1, a2 = await rows(engine, t["id"])
    assert (a1["result"], a1["reason"], a1["reason_id"]) == (
        "unproductive",
        "Cliente ausente",
        uuid.UUID(why["id"]),
    )
    assert a1["finished_declared_at"] is None
    assert (a2["result"], a2["technician_id"], a2["scheduled_start"]) == ("open", alfa, None)
    assert t["status"] == "assigned"
    await invariant(engine, t["id"])

    kept = await create(client, world, title="Remarcada", assignee_id=str(alfa))
    kept = await transition(client, th, kept, "en_route")
    kept = await transition(client, th, kept, "in_progress")
    kept = await patch(client, an, kept, scheduled_start=at(days=1, hours=2))
    [k1] = await rows(engine, kept["id"])
    assert k1["scheduled_start"] is None  # a visita em campo não troca de agenda
    kept = await unproductive(client, th, kept, why["id"])
    k1, k2 = await rows(engine, kept["id"])
    assert k1["result"] == "unproductive"
    assert kept["status"] == "scheduled"
    assert k2["result"] == "open" and k2["scheduled_start"] == iso(kept["scheduled_start"])
    await invariant(engine, kept["id"])


@requires_db
async def test_schedule_rules(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """Agendar e remarcar antes do horário trocam no lugar (o carimbo muda com o início); só o fim
    mudando não mexe no carimbo; "Desmarcar" tira a agenda; a agenda gravada depois do próprio
    início fica com o carimbo de agora; remarcar depois do horário fecha como remarcada e abre
    outra; a "Nova visita" (em campo → agendado) também."""
    an, th = world.analyst.headers, world.tech.headers
    alfa = world.tech.user.id
    t = await create(client, world, assignee_id=str(alfa))
    [a] = await rows(engine, t["id"])
    assert a["scheduled_start"] is None

    t = await transition(client, an, t, "scheduled", scheduled_start=at(days=1))
    [a] = await rows(engine, t["id"])
    assert a["scheduled_start"] == iso(t["scheduled_start"]) and a["scheduled_set_at"] is not None
    first_stamp = a["scheduled_set_at"]

    t = await patch(client, an, t, scheduled_start=at(days=2))
    [a] = await rows(engine, t["id"])
    assert a["scheduled_start"] == iso(t["scheduled_start"]) and a["scheduled_set_at"] > first_stamp
    stamp = a["scheduled_set_at"]

    longer = iso(t["scheduled_start"]) + timedelta(hours=3)
    t = await patch(client, an, t, scheduled_end=longer.isoformat())
    [a] = await rows(engine, t["id"])
    assert a["scheduled_end"] == longer and a["scheduled_set_at"] == stamp
    await invariant(engine, t["id"])

    t = await transition(client, an, t, "assigned")  # "Desmarcar"
    [a] = await rows(engine, t["id"])
    assert (a["scheduled_start"], a["scheduled_end"], a["scheduled_set_at"]) == (None, None, None)
    assert a["result"] == "open"

    t = await patch(client, an, t, scheduled_start=at(minutes=-30))
    [a] = await rows(engine, t["id"])
    assert a["scheduled_start"] == iso(t["scheduled_start"])
    assert a["scheduled_set_at"] > a["scheduled_start"]

    t = await patch(client, an, t, scheduled_start=at(days=1))
    a1, a2 = await rows(engine, t["id"])
    assert a1["result"] == "rescheduled" and a1["scheduled_start"] < a1["finished_at"]
    assert (a2["result"], a2["scheduled_start"]) == ("open", iso(t["scheduled_start"]))
    assert a2["scheduled_set_at"] == a2["opened_at"]
    await invariant(engine, t["id"])

    t = await transition(client, th, t, "en_route")
    t = await transition(client, th, t, "in_progress")
    t = await transition(client, an, t, "scheduled", scheduled_start=at(days=3))  # "Nova visita"
    a1, a2, a3 = await rows(engine, t["id"])
    assert a2["result"] == "rescheduled" and a2["arrived_at"] is not None
    assert (a3["result"], a3["scheduled_start"]) == ("open", iso(t["scheduled_start"]))
    assert a3["arrived_at"] is None
    await invariant(engine, t["id"])


@requires_db
async def test_helpers_take_and_offer(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Os auxiliares da aberta acompanham a OS; o analista que assume a OS abre a dele; a oferta
    aceita abre a do técnico. A aba diz o papel de agora do responsável (`technician_role`): o
    analista, "analyst" (a aba não leva à ficha de técnico); o técnico, "technician"."""
    an = world.analyst.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    gama = await make_technician(engine, "Tecnico Gama")
    t = await create(client, world, assignee_id=str(alfa), helper_ids=[str(beta)])
    t = await patch(client, an, t, helper_ids=[str(gama.user.id)])
    [a] = await rows(engine, t["id"])
    assert a["helper_ids"] == [gama.user.id]
    await invariant(engine, t["id"])

    taken = await create(client, world, title="Assumida")
    r = await client.post(f"{API}/tickets/{taken['id']}/take", headers=an)
    assert r.status_code == 200, r.text
    [b] = await rows(engine, taken["id"])
    assert (b["technician_id"], b["result"]) == (world.analyst.user.id, "open")
    await invariant(engine, taken["id"])
    [listed] = (await client.get(f"{API}/tickets/{taken['id']}/activities", headers=an)).json()
    assert listed["technician"] == {"id": str(world.analyst.user.id), "name": "Analista"}
    assert listed["technician_role"] == "analyst"

    offered = await create(client, world, title="Ofertada")
    [offer] = await send(client, world.supervisor.headers, offered["id"], [world.tech])
    await open_offer(client, world.tech, offer["id"])
    r = await client.post(f"{API}/me/offers/{offer['id']}/accept", headers=world.tech.headers)
    assert r.status_code == 200, r.text
    [c] = await rows(engine, offered["id"])
    assert (c["technician_id"], c["result"]) == (alfa, "open")
    await invariant(engine, offered["id"])
    [listed] = (await client.get(f"{API}/tickets/{offered['id']}/activities", headers=an)).json()
    assert (listed["technician"]["id"], listed["technician_role"]) == (str(alfa), "technician")


# ------------------------------------------------------------------ R1: o responsável muda


@requires_db
async def test_r1_group_removed_and_cancelled(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Trocar só o grupo não mexe; tirar o técnico em campo fecha como técnico trocado e não deixa
    aberta; na OS cancelada, a troca não mexe."""
    an, th = world.analyst.headers, world.tech.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    t = await create(client, world, assignee_id=str(alfa))
    before = await rows(engine, t["id"])
    t = await assign(client, an, t, alfa, team_id=world.team_net_id)
    assert t["team"]["id"] == world.team_net_id
    assert await rows(engine, t["id"]) == before

    t = await transition(client, th, t, "en_route")
    t = await assign(client, an, t, None)
    [a] = await rows(engine, t["id"])
    assert a["result"] == "reassigned" and t["status"] == "new"
    await invariant(engine, t["id"])

    gone = await create(client, world, title="Cancelada", assignee_id=str(alfa))
    gone = await transition(client, an, gone, "cancelled", note="Duplicada")
    snapshot = await rows(engine, gone["id"])
    gone = await assign(client, an, gone, beta)
    assert gone["assignee"]["id"] == str(beta)
    assert await rows(engine, gone["id"]) == snapshot
    await invariant(engine, gone["id"])


@requires_db
async def test_r1_correct_who_attended(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Corrigir o técnico de uma OS fechada: a concluída passa para ele (fora dos auxiliares), com
    quem era, quando e quem corrigiu; vale para um técnico sem acesso ao app e Inativo, sem push de
    "Nova OS atribuída". Com a OS aberta, o mesmo técnico continua recusado."""
    an, th = world.analyst.headers, world.tech.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    delta = await make_technician(engine, "Tecnico Delta", active=False)
    await sql(
        engine,
        "UPDATE users SET operational_status = 'inactive', operational_reason = 'Férias'"
        " WHERE id = :i",
        i=delta.user.id,
    )
    t = await create(client, world, assignee_id=str(alfa), helper_ids=[str(beta)])
    t = await transition(client, th, t, "en_route")
    t = await transition(client, th, t, "in_progress")
    t = await transition(client, th, t, "resolved", resolution_notes="Feito")
    t = await transition(client, an, t, "closed")
    [done] = await rows(engine, t["id"])
    assert (done["result"], done["technician_id"], done["helper_ids"]) == (
        "completed",
        alfa,
        [beta],
    )

    open_os = await create(client, world, title="Aberta")
    r = await client.post(
        f"{API}/tickets/{open_os['id']}/assign",
        json={"assignee_id": str(delta.user.id), "expected_version": open_os["version"]},
        headers=an,
    )
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "Tecnico Delta está sem acesso ao app: libere o acesso em Técnicos"

    published = capture(monkeypatch)
    t = await assign(client, an, t, beta)
    [done] = await rows(engine, t["id"])
    assert (done["technician_id"], done["helper_ids"]) == (beta, [])
    assert (done["corrected_from_id"], done["corrected_by_id"]) == (alfa, world.analyst.user.id)
    assert done["corrected_at"] is not None and done["result"] == "completed"
    assert t["status"] == "closed"

    t = await assign(client, an, t, delta.user.id)
    [done] = await rows(engine, t["id"])
    assert (done["technician_id"], done["corrected_from_id"]) == (delta.user.id, beta)
    assigned = [e for e in published if e["type"] == "ticket.assigned"]
    assert len(assigned) == 2
    assert all(e["data"]["correction"] is True for e in assigned)
    assert all(_push_targets(e) == [] for e in assigned)
    events = (await client.get(f"{API}/tickets/{t['id']}/events", headers=an)).json()
    corrections = [
        e for e in events if e["event_type"] == "assigned" and e["data"].get("correction")
    ]
    assert len(corrections) == 2
    await invariant(engine, t["id"])

    # Na OS aberta, a atribuição continua avisando o técnico (sem `correction`).
    published.clear()
    open_os = await assign(client, an, open_os, alfa)
    [event] = [e for e in published if e["type"] == "ticket.assigned"]
    assert "correction" not in event["data"]
    assert [target[0] for target in _push_targets(event)] == [str(alfa)]


@requires_db
async def test_r1_keeps_who_it_was(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """R1 numa OS fechada por Tecnico Alfa, pelo /assign e pelo PATCH: tirar o técnico deixa a
    concluída sem técnico, com "era" Alfa; pôr Beta depois guarda o "era" Alfa, e devolver para Alfa
    o apaga. A correção direta Alfa → Beta guarda Alfa, e Beta → Alfa depois guarda Beta."""
    an, th = world.analyst.headers, world.tech.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id

    async def by_assign(t: dict, user_id: uuid.UUID | None) -> dict:
        return await assign(client, an, t, user_id)

    async def by_patch(t: dict, user_id: uuid.UUID | None) -> dict:
        return await patch(client, an, t, assignee_id=str(user_id) if user_id else None)

    # (os passos depois da conclusão de Alfa, (o técnico da concluída, o "era") no fim)
    cases = (
        ((None, beta), (beta, alfa)),
        ((None, alfa), (alfa, None)),
        ((beta,), (beta, alfa)),
        ((beta, alfa), (alfa, beta)),
    )
    for path, move in (("assign", by_assign), ("PATCH", by_patch)):
        for steps, expected in cases:
            t = await create(client, world, title=f"Fechada ({path})", assignee_id=str(alfa))
            t = await transition(client, th, t, "en_route")
            t = await transition(client, th, t, "in_progress")
            t = await transition(client, th, t, "resolved", resolution_notes="Feito")
            t = await transition(client, an, t, "closed")
            for step in steps:
                t = await move(t, step)
                if step is None:
                    [done] = await rows(engine, t["id"])
                    assert (done["technician_id"], done["corrected_from_id"]) == (None, alfa)
                    assert t["assignee"] is None
            [done] = await rows(engine, t["id"])
            assert (done["technician_id"], done["corrected_from_id"]) == expected, (path, steps)
            assert done["corrected_by_id"] == world.analyst.user.id
            assert (done["result"], t["status"]) == ("completed", "closed")
            assert t["assignee"]["id"] == str(expected[0])
            await invariant(engine, t["id"])


@requires_db
async def test_patch_technician_and_schedule_together(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """PATCH com Beta e agenda nova: a atividade de Alfa fecha como técnico trocado com a agenda
    antiga (vencida, futura ou "agora"), nenhuma atividade nova de Alfa, e a de Beta fica com a
    agenda nova."""
    an = world.analyst.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    for days, start in ((3, at(hours=-2)), (4, at(days=1)), (5, at())):
        t = await create(
            client, world, assignee_id=str(alfa), scheduled_start=start, allow_conflict=True
        )
        [mine] = await rows(engine, t["id"])
        assert mine["scheduled_start"] == iso(t["scheduled_start"])
        t = await patch(
            client,
            an,
            t,
            assignee_id=str(beta),
            scheduled_start=at(days=days),
            allow_conflict=True,
        )
        a1, a2 = await rows(engine, t["id"])
        assert (a1["technician_id"], a1["result"]) == (alfa, "reassigned"), start
        assert a1["scheduled_start"] == mine["scheduled_start"], start
        assert (a2["technician_id"], a2["result"]) == (beta, "open"), start
        assert a2["scheduled_start"] == iso(t["scheduled_start"]), start
        await invariant(engine, t["id"])


@requires_db
async def test_patch_overdue_reschedule_with_new_helpers(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """PATCH com a agenda vencida remarcada e auxiliares novos: a remarcada fica com os auxiliares
    antigos e a nova com os novos."""
    an = world.analyst.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    gama = await make_technician(engine, "Tecnico Gama")
    t = await create(
        client,
        world,
        assignee_id=str(alfa),
        helper_ids=[str(beta)],
        scheduled_start=at(hours=-2),
        allow_conflict=True,
    )
    t = await patch(
        client,
        an,
        t,
        scheduled_start=at(days=1),
        helper_ids=[str(gama.user.id)],
        allow_conflict=True,
    )
    a1, a2 = await rows(engine, t["id"])
    assert (a1["result"], a1["helper_ids"]) == ("rescheduled", [beta])
    assert (a2["result"], a2["helper_ids"]) == ("open", [gama.user.id])
    assert a2["scheduled_start"] == iso(t["scheduled_start"])
    await invariant(engine, t["id"])


# ------------------------------------------------------------------ R4: improdutiva tardia


@requires_db
async def test_r4_offline_unproductive_after_new_visit(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Chegada 10:00, improdutiva sem internet 10:30, "Nova visita" 10:45 para amanhã e sync 11:00:
    a atividade 1 fica improdutiva (o fim do servidor fica, a hora do aparelho entra) e a 2 segue
    aberta para amanhã."""
    an, th = world.analyst.headers, world.tech.headers
    why = await reason(client, world)
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    await opened_hours_ago(engine, t["id"])
    t = await transition(client, th, t, "in_progress")
    await shift_back(engine, t["id"], 60)
    t = await get(client, world, t)
    t = await transition(client, an, t, "scheduled", scheduled_start=at(days=1))
    pressed = datetime.now(UTC) - timedelta(minutes=15)
    res = await push(
        client,
        th,
        op(t["id"], "unproductive", {"reason_id": why["id"]}, client_timestamp=pressed.isoformat()),
    )
    assert res["results"][0]["status"] == "applied", res
    assert res["results"][0]["ticket"]["status"] == "scheduled"
    a1, a2 = await rows(engine, t["id"])
    assert (a1["result"], a1["reason"], a1["finished_declared_at"]) == (
        "unproductive",
        "Cliente ausente",
        pressed,
    )
    assert a1["finished_at"] is not None and a1["finished_at"] > pressed
    assert a2["result"] == "open" and a2["scheduled_start"] == iso(t["scheduled_start"])
    await invariant(engine, t["id"])


@requires_db
async def test_r4_online_unproductive_after_new_visit_other_day(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """O mesmo, online, com a remarcação para outro dia: a improdutiva é da visita anterior."""
    an, th = world.analyst.headers, world.tech.headers
    why = await reason(client, world)
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    await opened_hours_ago(engine, t["id"])
    t = await transition(client, th, t, "in_progress")
    await shift_back(engine, t["id"], 60)
    t = await get(client, world, t)
    t = await transition(client, an, t, "scheduled", scheduled_start=at(days=2))
    t = await unproductive(client, th, t, why["id"])
    a1, a2 = await rows(engine, t["id"])
    assert (a1["result"], a1["finished_declared_at"]) == ("unproductive", None)
    assert a2["result"] == "open" and a2["scheduled_start"] == iso(t["scheduled_start"])
    assert t["status"] == "scheduled"
    await invariant(engine, t["id"])


@requires_db
async def test_r4_online_same_day_after_the_new_time(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Online, remarcação no mesmo dia e a improdutiva depois da hora nova: ela fecha a aberta."""
    an, th = world.analyst.headers, world.tech.headers
    why = await reason(client, world)
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    await opened_hours_ago(engine, t["id"])
    t = await transition(client, th, t, "in_progress")
    await shift_back(engine, t["id"], 60)
    t = await get(client, world, t)
    t = await transition(client, an, t, "scheduled", scheduled_start=at(minutes=30))
    await shift_back(engine, t["id"], 60)  # a hora nova (30 min depois da remarcação) já passou
    t = await get(client, world, t)
    t = await unproductive(client, th, t, why["id"])
    a1, a2, a3 = await rows(engine, t["id"])
    assert a1["result"] == "rescheduled"
    assert a2["result"] == "unproductive" and a2["reason"] == "Cliente ausente"
    assert (a3["result"], a3["scheduled_start"]) == ("open", None)
    assert t["status"] == "assigned"
    await invariant(engine, t["id"])


# ------------------------------------------------------------------ sync "já aplicada"


@requires_db
async def test_device_time_after_the_central_did_it(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """ "Iniciar" sem internet às 09:00, a central põe em atendimento às 09:20, sync às 09:40: a
    chegada fica 09:20, com a hora do aparelho 09:00 e "Pelo app sem internet" (a OS e o histórico
    não mudam). Com a hora do aparelho depois da gravada, nada muda."""
    await sql(
        engine,
        "UPDATE locations SET latitude = -23.55, longitude = -46.63 WHERE id = :i",
        i=uuid.UUID(world.location_id),
    )
    an, th = world.analyst.headers, world.tech.headers
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    await opened_hours_ago(engine, t["id"])
    t = await transition(client, an, t, "in_progress")
    [a] = await rows(engine, t["id"])
    assert (a["arrival_source"], a["arrival_distance_m"]) == ("central", None)
    events_before = len((await client.get(f"{API}/tickets/{t['id']}/events", headers=an)).json())
    pressed = a["arrived_at"] - timedelta(minutes=20)
    payload = {"to_status": "in_progress", "latitude": -23.551, "longitude": -46.631}
    res = await push(
        client, th, op(t["id"], "transition", payload, client_timestamp=pressed.isoformat())
    )
    assert res["results"][0]["status"] == "applied", res
    [b] = await rows(engine, t["id"])
    assert b["arrived_at"] == a["arrived_at"] and b["arrived_declared_at"] == pressed
    assert b["arrival_source"] == "app_offline" and isinstance(b["arrival_distance_m"], int)
    after = (await client.get(f"{API}/tickets/{t['id']}", headers=an)).json()
    assert after["arrived_at"] == t["arrived_at"] and after["version"] == t["version"]
    events = (await client.get(f"{API}/tickets/{t['id']}/events", headers=an)).json()
    assert len(events) == events_before

    later = await create(client, world, title="Depois", assignee_id=str(world.tech.user.id))
    await opened_hours_ago(engine, later["id"])
    later = await transition(client, an, later, "in_progress")
    await shift_back(engine, later["id"], 40)
    pressed = datetime.now(UTC) - timedelta(minutes=20)
    res = await push(
        client,
        th,
        op(
            later["id"],
            "transition",
            {"to_status": "in_progress"},
            client_timestamp=pressed.isoformat(),
        ),
    )
    assert res["results"][0]["status"] == "applied", res
    [c] = await rows(engine, later["id"])
    assert (c["arrival_source"], c["arrived_declared_at"]) == ("central", None)


# ------------------------------------------------------------------ R6: corrigir horários


@requires_db
async def test_times_corrected(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """A chegada sem internet corrigida: a hora do aparelho sai e o par antigo/novo fica (a fonte
    não muda); a 2ª correção do mesmo campo mantém o antigo original. Só a conclusão corrigida: a
    chegada e a hora do aparelho dela ficam."""
    th = world.tech.headers
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    await opened_hours_ago(engine, t["id"])
    pressed = datetime.now(UTC) - timedelta(minutes=5)
    await push(
        client,
        th,
        op(t["id"], "transition", {"to_status": "en_route"}),
        op(
            t["id"],
            "transition",
            {"to_status": "in_progress"},
            client_timestamp=pressed.isoformat(),
        ),
    )
    await shift_back(engine, t["id"], 120)
    t = await get(client, world, t)
    t = await transition(client, th, t, "resolved", resolution_notes="Feito")
    [a] = await rows(engine, t["id"])
    assert a["arrived_declared_at"] == pressed and a["arrival_source"] == "app_offline"
    original = a["arrived_at"]

    first = datetime.now(UTC) - timedelta(minutes=60)
    t = await put_times(client, world, t, arrived_at=first.isoformat())
    [a] = await rows(engine, t["id"])
    assert a["arrived_at"] == first and a["arrived_declared_at"] is None
    assert a["arrival_source"] == "app_offline"
    assert a["times_corrected"] == {"arrival": [original.isoformat(), first.isoformat()]}
    assert a["times_corrected_by_id"] == world.analyst.user.id and a["times_corrected_at"]

    second = datetime.now(UTC) - timedelta(minutes=50)
    t = await put_times(client, world, t, arrived_at=second.isoformat())
    [a] = await rows(engine, t["id"])
    assert a["times_corrected"] == {"arrival": [original.isoformat(), second.isoformat()]}

    done = await create(client, world, title="Só a conclusão", assignee_id=str(world.tech.user.id))
    await opened_hours_ago(engine, done["id"])
    await push(
        client,
        th,
        op(
            done["id"],
            "transition",
            {"to_status": "in_progress"},
            client_timestamp=pressed.isoformat(),
        ),
    )
    await shift_back(engine, done["id"], 120)
    done = await get(client, world, done)
    done = await transition(client, th, done, "resolved", resolution_notes="Feito")
    [b] = await rows(engine, done["id"])
    finished = datetime.now(UTC) - timedelta(minutes=30)
    done = await put_times(client, world, done, resolved_at=finished.isoformat())
    [c] = await rows(engine, done["id"])
    assert c["finished_at"] == finished
    assert (c["arrived_at"], c["arrived_declared_at"]) == (
        b["arrived_at"],
        b["arrived_declared_at"],
    )
    assert c["times_corrected"] == {
        "finished": [b["finished_at"].isoformat(), finished.isoformat()]
    }


# ------------------------------------------------------------------ portal, comentário, restrição


@requires_db
async def test_portal_cancel_and_requester_comment(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """O cancelamento pelo portal passa pelo gancho (sem técnico, nada abre); o retorno do
    solicitante numa OS em "Aguardando cliente" (pelo serviço) volta para Atribuído com a
    invariante mantida."""
    req = world.requester.headers
    r = await client.post(
        f"{API}/portal/requests",
        json={"location_id": world.location_id, "title": "Impressora parada"},
        headers=req,
    )
    assert r.status_code == 201, r.text
    request_id = r.json()["id"]
    r = await client.post(
        f"{API}/portal/requests/{request_id}/cancel", json={"reason": "Resolvido"}, headers=req
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "cancelled"
    assert await rows(engine, request_id) == []
    await invariant(engine, request_id)

    an, th = world.analyst.headers, world.tech.headers
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    t = await transition(client, th, t, "en_route")
    t = await transition(client, th, t, "in_progress")
    t = await transition(client, an, t, "on_hold_customer")
    async with _maker(engine)() as db:
        ticket = await tickets_svc.get_ticket(db, uuid.UUID(t["id"]))
        requester = await db.get(User, world.requester.user.id)
        assert requester is not None
        await tickets_svc.add_comment(db, ticket, CommentCreate(body="Pode vir amanhã"), requester)
        await db.commit()
        assert ticket.status == TicketStatus.ASSIGNED
    a1, a2 = await rows(engine, t["id"])
    assert a1["result"] == "rescheduled" and a1["arrived_at"] is not None
    assert (a2["result"], a2["technician_id"]) == ("open", world.tech.user.id)
    await invariant(engine, t["id"])


@requires_db
async def test_open_activity_constraint_message(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Duas atividades em aberto na mesma OS: o banco recusa (uq_ticket_activities_open) e a API
    responde 409 com a frase."""
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    t = await create(client, world, assignee_id=str(alfa))
    async with engine.connect() as conn:
        with pytest.raises(IntegrityError) as caught:
            await conn.execute(
                text(
                    "INSERT INTO ticket_activities (id, ticket_id, seq, source, result, opened_at)"
                    " VALUES (:i, :t, 2, 'native', 'open', now())"
                ),
                {"i": uuid.uuid4(), "t": uuid.UUID(t["id"])},
            )
    assert constraint_name(caught.value) == "uq_ticket_activities_open"
    assert integrity_message(caught.value) == OPEN_PHRASE

    real = ticket_activities.load_rows

    async def blind(db: AsyncSession, ticket_id: uuid.UUID) -> list[Row]:
        """A máquina não vê a aberta (como se tivesse fechado) e abre outra."""
        found = await real(db, ticket_id)
        for row in found:
            if row.is_open:
                row.result, row.finished_at = R.REASSIGNED, datetime.now(UTC)
                row.saved = row.values()
        return found

    monkeypatch.setattr(ticket_activities, "load_rows", blind)
    r = await client.post(
        f"{API}/tickets/{t['id']}/assign",
        json={"assignee_id": str(beta), "expected_version": t["version"]},
        headers=world.analyst.headers,
    )
    assert r.status_code == 409 and r.json()["detail"] == OPEN_PHRASE


# ------------------------------------------------------------------ concorrência


async def _waiting(engine: AsyncEngine) -> None:
    """Até alguém deste banco esperar uma trava (pg_locks com granted falso)."""
    async with engine.connect() as conn:
        while True:
            found = await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
                    " WHERE NOT l.granted AND a.datname = current_database()"
                )
            )
            if found:
                return
            await asyncio.sleep(0.05)


@requires_db
async def test_offer_accept_waits_for_the_write_on_the_same_os(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """A central muda a agenda (com a linha da OS travada pelo `prepare`) e o técnico aceita a
    oferta ao mesmo tempo: o aceite espera, sem impasse, e a atividade dele nasce com a agenda
    nova."""
    t = await create(client, world, title="Ofertada")
    [offer] = await send(client, world.supervisor.headers, t["id"], [world.tech])
    await open_offer(client, world.tech, offer["id"])
    start = datetime.now(UTC) + timedelta(days=1)
    async with _maker(engine)() as db:
        ticket = await tickets_svc.get_ticket(db, uuid.UUID(t["id"]))
        sup = await db.get(User, world.supervisor.user.id)
        assert sup is not None
        body = TicketUpdate(scheduled_start=start, expected_version=ticket.version)
        await tickets_svc.update_ticket(db, ticket, body, sup)
        accept = asyncio.create_task(
            client.post(f"{API}/me/offers/{offer['id']}/accept", headers=world.tech.headers)
        )
        await asyncio.wait_for(_waiting(engine), 10)
        assert not accept.done()
        await db.commit()
    r = await asyncio.wait_for(accept, 10)
    assert r.status_code == 200, r.text
    [a] = await rows(engine, t["id"])
    assert (a["technician_id"], a["result"]) == (world.tech.user.id, "open")
    assert a["scheduled_start"] == start
    await invariant(engine, t["id"])


# ------------------------------------------------------------------ rota


@requires_db
async def test_route_guard_queue_and_order(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """A aba Atividades: a gestão lê na ordem de seq, com nomes, auxiliares e o resultado; técnico e
    cliente, 403; o analista só da própria fila, 403 QUEUE_FORBIDDEN na OS de outra fila."""
    an = world.analyst.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    t = await create(client, world, assignee_id=str(alfa), helper_ids=[str(beta)])
    t = await assign(client, an, t, beta)
    t = await assign(client, an, t, alfa)
    r = await client.get(f"{API}/tickets/{t['id']}/activities", headers=an)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [(a["seq"], a["result"]) for a in body] == [
        (1, "reassigned"),
        (2, "reassigned"),
        (3, "open"),
    ]
    assert body[0]["technician"] == {"id": str(alfa), "name": "Tecnico"}
    assert body[0]["technician_role"] == "technician"
    assert body[0]["helpers"] == [{"id": str(beta), "name": "Redes"}]
    assert body[1]["technician"]["id"] == str(beta) and body[1]["helpers"] == []
    assert set(body[0]) == set(ticket_activities.TicketActivityOut.model_fields)
    assert body[0]["source"] == "native" and body[0]["technician_name"] is None

    for actor in (world.tech, world.requester):
        r = await client.get(f"{API}/tickets/{t['id']}/activities", headers=actor.headers)
        assert r.status_code == 403, r.text

    await set_access(client, world.admin.headers, world.analyst.user.id, scope="own", unowned=False)
    r = await client.get(f"{API}/tickets/{t['id']}/activities", headers=an)
    assert r.status_code == 403 and r.json()["code"] == "QUEUE_FORBIDDEN"


async def _mark(engine: AsyncEngine, ticket_id: object) -> None:
    await sql(
        engine,
        "INSERT INTO ticket_activity_backfill (ticket_id, created_at) VALUES (:t, now())",
        t=uuid.UUID(str(ticket_id)),
    )


async def _mark_row(engine: AsyncEngine, ticket_id: object) -> tuple[Any, Any] | None:
    async with engine.connect() as conn:
        found = await conn.execute(
            text("SELECT failed_at, error FROM ticket_activity_backfill WHERE ticket_id = :t"),
            {"t": uuid.UUID(str(ticket_id))},
        )
        row = found.first()
        return None if row is None else (row[0], row[1])


@requires_db
async def test_marked_ticket_builds_on_read(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OS marcada: o GET das atividades monta na hora (com a OS travada) e grava; a marca some e a
    leitura seguinte não monta de novo. A do Field Control só com o nome (colaborador sem cadastro)
    vem sem `technician` e sem `technician_role`."""
    t = await create(client, world)
    await _mark(engine, t["id"])
    calls: list[uuid.UUID] = []

    async def build(db: AsyncSession, ticket: Ticket, now: datetime) -> None:
        calls.append(ticket.id)
        row = Row(
            ticket_id=ticket.id,
            seq=1,
            opened_at=now - timedelta(days=3),
            technician_id=world.tech.user.id,
            source=ActivitySource.FIELDCONTROL,
            external_ref="TASK-1",
            arrived_at=now - timedelta(days=3),
            arrival_source=ArrivalSource.FIELDCONTROL,
            finished_at=now - timedelta(days=2),
            result=R.COMPLETED,
        )
        named = Row(
            ticket_id=ticket.id,
            seq=2,
            opened_at=now - timedelta(days=2),
            technician_name="Tecnico Fora do Cadastro",
            source=ActivitySource.FIELDCONTROL,
            external_ref="TASK-2",
            finished_at=now - timedelta(days=1),
            result=R.UNFINISHED,
        )
        await ticket_activities.save_rows(db, [row, named], now)

    monkeypatch.setattr(ticket_activities_history, "build_activities", build)
    async with _maker(engine)() as db:
        assert await ticket_activities_history.counts(db) == (1, 0, 1)
        assert await ticket_activities_history.mark_state(db, uuid.UUID(t["id"])) == "pending"
    r = await client.get(f"{API}/tickets/{t['id']}/activities", headers=world.analyst.headers)
    assert r.status_code == 200, r.text
    a, b = r.json()
    assert (a["source"], a["external_ref"], a["result"]) == ("fieldcontrol", "TASK-1", "completed")
    assert a["arrival_source"] == "fieldcontrol"
    assert (a["technician"]["id"], a["technician_role"]) == (str(world.tech.user.id), "technician")
    assert (b["technician"], b["technician_name"], b["technician_role"]) == (
        None,
        "Tecnico Fora do Cadastro",
        None,
    )
    assert await _mark_row(engine, t["id"]) is None
    r = await client.get(f"{API}/tickets/{t['id']}/activities", headers=world.analyst.headers)
    assert r.status_code == 200 and len(r.json()) == 2
    assert calls == [uuid.UUID(t["id"])]
    async with _maker(engine)() as db:
        assert await ticket_activities_history.counts(db) == (0, 0, 1)


@requires_db
async def test_failed_build_does_not_block_the_operation(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A montagem que falha (dublê que levanta erro) numa OS marcada: a operação segue pela API e
    pelo sync ("applied"), a marca fica com a falha (só o tipo do erro), os ganchos não mexem nas
    atividades dela, o `prepare` não tenta de novo, e retry_failed limpa."""
    th = world.tech.headers
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    before = await rows(engine, t["id"])
    await _mark(engine, t["id"])
    attempts: list[uuid.UUID] = []

    async def boom(db: AsyncSession, ticket: Ticket, now: datetime) -> None:
        attempts.append(ticket.id)
        await db.execute(text("SELECT 1"))
        raise RuntimeError("dado que não pode ir para a marca")

    monkeypatch.setattr(ticket_activities_history, "build_activities", boom)
    t = await transition(client, th, t, "en_route")
    failed_at, error = await _mark_row(engine, t["id"]) or (None, None)
    assert failed_at is not None and error == "RuntimeError"
    assert await rows(engine, t["id"]) == before

    res = await push(client, th, op(t["id"], "transition", {"to_status": "in_progress"}))
    assert res["results"][0]["status"] == "applied", res
    assert res["results"][0]["ticket"]["status"] == "in_progress"
    assert await rows(engine, t["id"]) == before
    assert attempts == [uuid.UUID(t["id"])]  # o prepare não tentou de novo
    assert await _mark_row(engine, t["id"]) == (failed_at, error)

    r = await client.get(f"{API}/tickets/{t['id']}/activities", headers=world.analyst.headers)
    assert r.status_code == 200 and [a["result"] for a in r.json()] == ["open"]

    async with _maker(engine)() as db:
        assert await ticket_activities_history.counts(db) == (0, 1, 1)
        assert await ticket_activities_history.mark_state(db, uuid.UUID(t["id"])) == "failed"
        assert await ticket_activities_history.retry_failed(db) == 1
        await db.commit()
    assert await _mark_row(engine, t["id"]) == (None, None)
    async with _maker(engine)() as db:
        assert await ticket_activities_history.counts(db) == (1, 0, 1)


@requires_db
async def test_every_write_path_builds_before_touching_the_os(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Todo caminho que grava na OS monta pelo histórico como 1º passo (dublê que anota): na hora da
    montagem, a OS ainda não foi mexida na sessão e não há evento novo dela; a marca some. (O
    resultado igual ao do lote seguido da operação é dos testes da montagem de verdade.)"""
    an, th, sup = world.analyst.headers, world.tech.headers, world.supervisor.headers
    alfa = world.tech.user.id
    built: list[tuple[uuid.UUID, bool, int]] = []

    async def build(db: AsyncSession, ticket: Ticket, now: datetime) -> None:
        pending = [o for o in db.new if getattr(o, "ticket_id", None) == ticket.id]
        built.append((ticket.id, db.is_modified(ticket), len(pending)))

    monkeypatch.setattr(ticket_activities_history, "build_activities", build)
    why = await reason(client, world)

    async def check(ticket: dict, path: str) -> None:
        assert built and built[-1] == (uuid.UUID(ticket["id"]), False, 0), path
        assert await _mark_row(engine, ticket["id"]) is None, path
        built.clear()

    t = await create(client, world, assignee_id=str(alfa))
    await _mark(engine, t["id"])
    t = await patch(client, an, t, title="Impressora atolando de novo")
    await check(t, "PATCH")

    await _mark(engine, t["id"])
    t = await assign(client, an, t, world.tech_other.user.id)
    await check(t, "assign")

    await _mark(engine, t["id"])
    t = await assign(client, an, t, alfa)
    await check(t, "assign de volta")

    await _mark(engine, t["id"])
    t = await transition(client, th, t, "en_route")
    await check(t, "transition")

    await _mark(engine, t["id"])
    res = await push(client, th, op(t["id"], "transition", {"to_status": "en_route"}))
    assert res["results"][0]["status"] == "applied", res
    await check(t, "sync já aplicada")

    await _mark(engine, t["id"])
    res = await push(client, th, op(t["id"], "transition", {"to_status": "in_progress"}))
    assert res["results"][0]["status"] == "applied", res
    await check(t, "sync")
    t = await get(client, world, t)

    await _mark(engine, t["id"])
    t = await unproductive(client, th, t, why["id"])
    await check(t, "improdutiva")

    await _mark(engine, t["id"])
    r = await client.post(
        f"{API}/tickets/{t['id']}/comments", json={"body": "Cliente avisado"}, headers=an
    )
    assert r.status_code == 201, r.text
    await check(t, "acompanhamento")

    t = await get(client, world, t)
    t = await transition(client, th, t, "in_progress")
    t = await transition(client, th, t, "resolved", resolution_notes="Feito")
    assert built == []  # sem marca, nada a montar
    await _mark(engine, t["id"])
    t = await put_times(client, world, t, resolved_at=t["resolved_at"])
    await check(t, "corrigir horários")

    await _mark(engine, t["id"])
    r = await client.get(f"{API}/tickets/{t['id']}/activities", headers=an)
    assert r.status_code == 200, r.text
    await check(t, "GET das atividades")

    await _mark(engine, t["id"])
    async with _maker(engine)() as db:
        later = datetime.now(UTC) + timedelta(days=settings.AUTO_CLOSE_RESOLVED_DAYS + 1)
        assert await tickets_svc.auto_close_resolved(db, later) == 1
        await db.commit()
    await check(t, "fechamento automático")

    taken = await create(client, world, title="Assumida")
    await _mark(engine, taken["id"])
    r = await client.post(f"{API}/tickets/{taken['id']}/take", headers=an)
    assert r.status_code == 200, r.text
    await check(taken, "take")

    offered = await create(client, world, title="Ofertada")
    [offer] = await send(client, sup, offered["id"], [world.tech])
    await open_offer(client, world.tech, offer["id"])
    await _mark(engine, offered["id"])
    r = await client.post(f"{API}/me/offers/{offer['id']}/accept", headers=th)
    assert r.status_code == 200, r.text
    await check(offered, "aceite da oferta")

    req = world.requester.headers
    r = await client.post(
        f"{API}/portal/requests",
        json={"location_id": world.location_id, "title": "Pedido do portal"},
        headers=req,
    )
    assert r.status_code == 201, r.text
    request = r.json()
    await _mark(engine, request["id"])
    r = await client.post(
        f"{API}/portal/requests/{request['id']}/cancel", json={"reason": "Resolvido"}, headers=req
    )
    assert r.status_code == 200, r.text
    await check(request, "cancelamento pelo portal")


# ------------------------------------------------------------------ outros


@requires_db
async def test_assignable_with_all(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """`/users/assignable?all=true` traz também quem está sem acesso ao app (`app_access` falso)."""
    delta = await make_technician(engine, "Tecnico Delta", active=False)
    an = world.analyst.headers
    usual = {p["id"]: p for p in (await client.get(f"{API}/users/assignable", headers=an)).json()}
    assert str(delta.user.id) not in usual
    assert all(p["app_access"] is True for p in usual.values())
    every = {
        p["id"]: p
        for p in (
            await client.get(f"{API}/users/assignable", params={"all": "true"}, headers=an)
        ).json()
    }
    assert every[str(delta.user.id)]["app_access"] is False
    assert set(usual) < set(every)


def test_history_job_runs_last() -> None:
    """O job "Atividades do histórico" é a última rotina (os blocos fazem commit em sessões
    próprias)."""
    name, job = _JOBS[-1]
    assert name == "Atividades do histórico" and job is ticket_activities_history.run_job


def test_machine_times_and_device_time() -> None:
    """A máquina pura: R6 acha a atividade pelo valor antigo, senão a de menor chegada (nativa) ou
    a concluída de maior seq (Field Control); a hora do aparelho que chega depois só preenche o
    campo vazio, se for anterior à gravada."""
    tid, alfa = uuid.uuid4(), uuid.uuid4()
    base = datetime(2026, 10, 5, 13, 0, tzinfo=UTC)

    def visit(seq: int, arrived: datetime, result: ActivityResult) -> Row:
        return Row(
            ticket_id=tid,
            seq=seq,
            opened_at=arrived,
            technician_id=alfa,
            arrived_at=arrived,
            arrival_source=ArrivalSource.APP,
            finished_at=arrived + timedelta(hours=1),
            result=result,
        )

    def native() -> list[Row]:
        return [visit(1, base, R.RESCHEDULED), visit(2, base + timedelta(days=1), R.COMPLETED)]

    new = base + timedelta(minutes=10)
    changes = {"arrived_at": [(base - timedelta(hours=1)).isoformat(), new.isoformat()]}
    found = native()
    ticket_activities.times_corrected(found, changes, base, legacy=False)
    assert [r.arrived_at for r in found] == [new, base + timedelta(days=1)]
    found = native()
    ticket_activities.times_corrected(found, changes, base, legacy=True)
    assert [r.arrived_at for r in found] == [base, new]
    found = native()
    exact = {"arrived_at": [(base + timedelta(days=1)).isoformat(), new.isoformat()]}
    ticket_activities.times_corrected(found, exact, base, legacy=False)
    assert found[1].arrived_at == new and found[1].times_corrected == {
        "arrival": [(base + timedelta(days=1)).isoformat(), new.isoformat()]
    }

    found = native()
    ticket_activities.fill_declared(found, TicketStatus.IN_PROGRESS, alfa, base + timedelta(days=2))
    assert found[1].arrived_declared_at is None  # depois da gravada: nada
    ticket_activities.fill_declared(found, TicketStatus.IN_PROGRESS, alfa, base, distance_m=40)
    assert (found[1].arrived_declared_at, found[1].arrival_source) == (
        base,
        ArrivalSource.APP_OFFLINE,
    )
    assert found[1].arrival_distance_m == 40 and found[0].arrived_declared_at is None

    facts = Facts(ticket_id=tid, status=TicketStatus.ASSIGNED, assignee_id=alfa)
    rows_ = [Row(ticket_id=tid, seq=1, opened_at=base, technician_id=alfa)]
    ticket_activities.repair(rows_, facts, base)
    assert len(rows_) == 1
    ticket_activities.status_changed(
        rows_,
        facts,
        TicketStatus.ASSIGNED,
        TicketStatus.ON_HOLD_CUSTOMER,
        base,
        by_technician=False,
    )
    assert len(rows_) == 1 and rows_[0].is_open


def test_machine_r1_who_it_was() -> None:
    """A máquina pura da R1 na OS fechada: o efeito "corrigida" leva o técnico da concluída antes e
    o novo (nulo quando a central tira o técnico); o "era" é o técnico dela antes, fica o que ela
    já tinha quando estava sem técnico e some quando ela volta para quem era. Quem passa a
    responsável sai dos auxiliares."""
    tid, alfa, beta, analyst = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    base = datetime(2026, 10, 5, 13, 0, tzinfo=UTC)
    done = Row(
        ticket_id=tid,
        seq=1,
        opened_at=base,
        technician_id=alfa,
        helper_ids=[beta],
        arrived_at=base,
        arrival_source=ArrivalSource.APP,
        finished_at=base + timedelta(hours=1),
        result=R.COMPLETED,
    )
    rows_ = [done]
    facts = Facts(ticket_id=tid, status=TicketStatus.CLOSED, assignee_id=None)

    def correct(new_id: uuid.UUID | None) -> list[tuple[uuid.UUID | None, uuid.UUID | None]]:
        effects = ticket_activities.assignee_changed(rows_, facts, new_id, base, actor_id=analyst)
        corrected = [
            effect
            for effect in effects
            if isinstance(effect, ticket_activities.Corrected) and effect.row is done
        ]
        assert len(corrected) == len(effects)  # só o efeito "corrigida", na concluída
        return [(effect.old_id, effect.new_id) for effect in corrected]

    assert correct(None) == [(alfa, None)]
    assert (done.technician_id, done.corrected_from_id) == (None, alfa)
    assert correct(None) == []
    assert correct(beta) == [(None, beta)]
    assert (done.technician_id, done.corrected_from_id, done.helper_ids) == (beta, alfa, [])
    assert correct(alfa) == [(beta, alfa)]
    assert (done.technician_id, done.corrected_from_id) == (alfa, beta)
    assert correct(None) == [(alfa, None)]
    assert correct(alfa) == [(None, alfa)]
    assert (done.technician_id, done.corrected_from_id, done.corrected_by_id) == (
        alfa,
        None,
        analyst,
    )
    assert len(rows_) == 1 and done.result == R.COMPLETED
