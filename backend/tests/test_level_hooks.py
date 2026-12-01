"""Elo por pontos (Etapa 2): os efeitos das atividades no livro (services/level_hooks.py), a
recategorização ao aprovar faixas, o selo e o "desde" pelo livro e o elo de 12 meses arquivado.

As atividades vêm do fluxo da OS pela API (criar, sair, chegar, concluir: os ganchos gravam) ou,
quando o teste é só do efeito, direto no banco. O elo fica ativo pelo documento (`_activate` de
test_level_ledger, como a ativação grava) ou pela ativação de verdade. Concorrência pelo método da
regra geral: a 2ª conexão segura a trava e o teste confere em pg_locks que o outro lado espera antes
de soltar. Dados fictícios.
"""

import asyncio
import copy
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app import main as app_main
from app.core.config import settings
from app.core.enums import (
    ActivityResult,
    ActivitySource,
    ArrivalSource,
    LevelTier,
    UserRole,
)
from app.models import Ticket, TicketActivity, User
from app.schemas.technician_level import LevelSummary, MyLevel
from app.schemas.ticket import TicketTransition
from app.services import level_hooks, level_ledger, level_rules, technician_levels
from app.services import tickets as tickets_svc
from app.services.errors import CodedError, WorkflowError
from tests.conftest import Actor, World, requires_db
from tests.test_api import create, transition
from tests.test_b1_sync import op, push
from tests.test_level_ledger import REASON, _activate, _maker, _ticket
from tests.test_level_rules import _approve, _get, _put
from tests.test_offers import make_technician

API = settings.API_PREFIX
T = LevelTier
NOTES = "Rolete trocado"
ARCHIVED = {
    "detail": "O elo de 12 meses foi arquivado: a categoria vem dos pontos",
    "code": "LEVEL_ARCHIVED",
}
TOGETHER = {
    "detail": "Com o elo ativo, aprove junto: Faixas de pontos e Bônus de abertura",
    "code": "LEVEL_RULES_TOGETHER",
}


# ------------------------------------------------------------------ apoio


async def sql(engine: AsyncEngine, statement: str, **params: object) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(statement), params)


async def entries(engine: AsyncEngine, technician_id: object | None = None) -> list[dict[str, Any]]:
    """Os lançamentos do livro (de um técnico ou de todos), em ordem de técnico e seq."""
    statement = "SELECT * FROM technician_level_entries"
    params: dict[str, object] = {}
    if technician_id is not None:
        statement += " WHERE technician_id = :t"
        params["t"] = uuid.UUID(str(technician_id))
    async with engine.connect() as conn:
        found = await conn.execute(text(statement + " ORDER BY technician_id, seq"), params)
        return [dict(row) for row in found.mappings()]


async def activities(engine: AsyncEngine, ticket_id: object) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        found = await conn.execute(
            text("SELECT * FROM ticket_activities WHERE ticket_id = :t ORDER BY seq"),
            {"t": uuid.UUID(str(ticket_id))},
        )
        return [dict(row) for row in found.mappings()]


async def activate(engine: AsyncEngine, **values: Any) -> dict[str, Any]:
    """As regras aprovadas e o elo ativo pelo documento (o que a ativação grava)."""
    async with _maker(engine)() as db:
        return await _activate(db, **values)


async def opened(engine: AsyncEngine, *openings: tuple[object, int]) -> None:
    """Aberturas no livro: (técnico, atendimentos)."""
    async with _maker(engine)() as db:
        for technician_id, count in openings:
            user = await db.get(User, uuid.UUID(str(technician_id)))
            assert user is not None
            await level_ledger.open_balance(db, user, count, None)
        await db.commit()


async def in_progress(client: AsyncClient, world: World, tech: Actor) -> dict:
    """OS do técnico, com a saída e a chegada pelo app (a atividade em aberto com chegada)."""
    t = await create(client, world, assignee_id=str(tech.user.id))
    t = await transition(client, tech.headers, t, "en_route")
    return await transition(client, tech.headers, t, "in_progress")


async def resolve(client: AsyncClient, tech: Actor, t: dict) -> dict:
    return await transition(client, tech.headers, t, "resolved", resolution_notes=NOTES)


async def resolve_raw(client: AsyncClient, tech: Actor, t: dict) -> Response:
    return await client.post(
        f"{API}/tickets/{t['id']}/transition",
        json={
            "to_status": "resolved",
            "expected_version": t["version"],
            "resolution_notes": NOTES,
        },
        headers=tech.headers,
    )


async def assign(client: AsyncClient, headers: dict, t: dict, user_id: object) -> dict:
    r = await client.post(
        f"{API}/tickets/{t['id']}/assign",
        json={"assignee_id": str(user_id), "expected_version": t["version"]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


async def waiting(engine: AsyncEngine) -> None:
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


@contextmanager
def statements(engine: AsyncEngine) -> Iterator[list[str]]:
    """Os comandos SQL que vão ao banco dentro do bloco."""
    seen: list[str] = []

    def listen(*args: Any) -> None:
        seen.append(args[2])

    event.listen(engine.sync_engine, "before_cursor_execute", listen)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", listen)


async def done_activity(
    db: AsyncSession, ticket: Ticket, technician_id: uuid.UUID | None, *, arrived: bool = True
) -> TicketActivity:
    """Uma atividade concluída da OS, direto no banco (o teste é só do efeito)."""
    now = datetime.now(UTC)
    activity = TicketActivity(
        ticket_id=ticket.id,
        seq=1,
        source=ActivitySource.NATIVE,
        technician_id=technician_id,
        helper_ids=[],
        arrived_at=now - timedelta(hours=2) if arrived else None,
        arrival_source=ArrivalSource.APP if arrived else None,
        finished_at=now - timedelta(hours=1),
        result=ActivityResult.COMPLETED,
        opened_at=now - timedelta(hours=3),
    )
    db.add(activity)
    await db.flush()
    return activity


def kinds(rows: list[dict[str, Any]]) -> list[str]:
    return [row["kind"] for row in rows]


# ------------------------------------------------------------------ elo inativo


@requires_db
async def test_inactive_effects_take_the_shared_lock_read_and_leave(
    engine: AsyncEngine, world: World
) -> None:
    """Em produção o elo fica inativo até a Etapa 6: inativo, cada efeito só pega a trava
    compartilhada das regras, lê o documento e sai (nada no livro, nenhum outro comando)."""
    async with _maker(engine)() as db:
        await _activate(db, active=False)
        tech = await db.get(User, world.tech.user.id)
        other = await db.get(User, world.tech_other.user.id)
        sup = await db.get(User, world.supervisor.user.id)
        assert tech and other and sup
        ticket = await _ticket(db, world)
        activity = await done_activity(db, ticket, tech.id)
        now = datetime.now(UTC)
        calls = (
            lambda: level_hooks.on_completed(db, ticket, activity, now),
            lambda: level_hooks.on_corrected(db, ticket, activity, tech.id, other.id, sup, now),
        )
        for call in calls:
            with statements(engine) as seen:
                await call()
            assert len(seen) == 2, seen
            assert "pg_advisory_xact_lock_shared" in seen[0]
            assert "FROM system_settings" in seen[1]
        await db.commit()
    assert await entries(engine) == []


# ------------------------------------------------------------------ ganho por conclusão


@requires_db
async def test_gain_needs_the_rule_an_arrival_and_a_technician(
    engine: AsyncEngine, world: World
) -> None:
    """Ganho nulo ou 0: nada; sem chegada: nada (fica para a fila da Etapa 3); responsável que não
    é técnico: nada. Nenhum desses abre saldo."""
    now = datetime.now(UTC)
    for gain in (None, 0):
        async with _maker(engine)() as db:
            await _activate(db, completion_gain=gain)
            tech = await db.get(User, world.tech.user.id)
            assert tech is not None
            ticket = await _ticket(db, world)
            activity = await done_activity(db, ticket, tech.id)
            await level_hooks.on_completed(db, ticket, activity, now)
            await db.commit()
    async with _maker(engine)() as db:
        await _activate(db)
        ticket = await _ticket(db, world)
        no_arrival = await done_activity(db, ticket, world.tech.user.id, arrived=False)
        await level_hooks.on_completed(db, ticket, no_arrival, now)
        office = await _ticket(db, world)
        analyst = await done_activity(db, office, world.analyst.user.id)
        await level_hooks.on_completed(db, office, analyst, now)
        await db.commit()
    assert await entries(engine) == []


@requires_db
async def test_completion_gains_once(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """Elo ativo: concluir lança o ganho aprovado para o técnico da atividade, com a ocorrência
    "completion:{atividade}:{técnico}", o motivo, o Sistema como autor, a OS e a atividade. O mesmo
    efeito de novo não duplica. Técnico sem abertura (cadastrado depois) abre Bronze e ganha."""
    alfa = world.tech
    await activate(engine)
    await opened(engine, (alfa.user.id, 73))
    t = await resolve(client, alfa, await in_progress(client, world, alfa))
    [act] = await activities(engine, t["id"])
    opening, gain = await entries(engine, alfa.user.id)
    assert (opening["kind"], opening["balance_after"]) == ("opening", 1001)
    assert (gain["kind"], gain["points"], gain["balance_after"]) == ("completion", 7, 1008)
    assert gain["occurrence"] == f"completion:{act['id']}:{alfa.user.id}"
    assert gain["reason"] == "Atendimento concluído: OS-000001 · atividade 1"
    assert (gain["created_by_id"], gain["ticket_id"]) == (None, uuid.UUID(t["id"]))
    assert gain["activity_id"] == act["id"]

    async with _maker(engine)() as db:
        ticket = await db.get(Ticket, uuid.UUID(t["id"]))
        activity = await db.get(TicketActivity, act["id"])
        assert ticket and activity
        await level_hooks.on_completed(db, ticket, activity, datetime.now(UTC))
        await db.commit()
    assert kinds(await entries(engine, alfa.user.id)) == ["opening", "completion"]

    gama = await make_technician(engine, "Tecnico Gama")
    await resolve(client, gama, await in_progress(client, world, gama))
    first, second = await entries(engine, gama.user.id)
    assert (first["kind"], first["opening_count"], first["points"]) == ("opening", 0, 200)
    assert (first["tier_after"], first["created_by_id"]) == ("bronze", None)
    assert (second["kind"], second["points"], second["balance_after"]) == ("completion", 7, 207)


@requires_db
async def test_two_completions_at_once_open_the_balance_once(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Duas conclusões ao mesmo tempo de um técnico sem abertura: a 2ª espera a trava do técnico
    (pg_locks) e lê a abertura da 1ª. Uma abertura e dois ganhos."""
    gama = await make_technician(engine, "Tecnico Gama")
    await activate(engine)
    one = await in_progress(client, world, gama)
    two = await in_progress(client, world, gama)
    async with _maker(engine)() as db:
        ticket = await tickets_svc.get_ticket(db, uuid.UUID(one["id"]))
        actor = await db.get(User, gama.user.id)
        assert actor is not None
        body = TicketTransition(
            to_status="resolved", expected_version=ticket.version, resolution_notes=NOTES
        )
        await tickets_svc.transition_ticket(db, ticket, body, actor)
        task = asyncio.create_task(resolve_raw(client, gama, two))
        await asyncio.wait_for(waiting(engine), 10)
        assert not task.done()
        await db.commit()
    r = await asyncio.wait_for(task, 10)
    assert r.status_code == 200, r.text
    rows = await entries(engine, gama.user.id)
    assert kinds(rows) == ["opening", "completion", "completion"]
    assert [row["balance_after"] for row in rows] == [200, 207, 214]


@requires_db
async def test_effect_failure_does_not_block_the_completion(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`post` forçado a dar IntegrityError (o gatilho do livro: um erro de verdade do banco, que
    aborta a transação) ou CodedError: a OS conclui pela API e pelo sync ("applied"), a atividade
    fica concluída e nada entra no livro (o SAVEPOINT do efeito desfaz também a abertura)."""
    alfa = world.tech
    await activate(engine)

    async def integrity(db: AsyncSession, *args: Any, **kwargs: Any) -> None:
        await db.execute(text("UPDATE technician_level_entries SET reason = reason"))

    async def coded(db: AsyncSession, *args: Any, **kwargs: Any) -> None:
        raise CodedError("Falha de teste", "LEVEL_TEST", 422)

    for broken in (integrity, coded):
        monkeypatch.setattr(level_ledger, "post", broken)
        by_api = await resolve(client, alfa, await in_progress(client, world, alfa))
        assert by_api["status"] == "resolved"
        by_app = await in_progress(client, world, alfa)
        res = await push(
            client,
            alfa.headers,
            op(by_app["id"], "transition", {"to_status": "resolved", "resolution_notes": NOTES}),
        )
        assert res["results"][0]["status"] == "applied", res
        for t in (by_api, by_app):
            assert [a["result"] for a in await activities(engine, t["id"])] == ["completed"]
        assert await entries(engine) == []


# ------------------------------------------------------------------ correção do técnico


@requires_db
async def test_correction_moves_the_gain(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Corrigir o técnico de uma OS concluída: o estorno do ganho de A (com o motivo e quem
    corrigiu) e o ganho de B com os pontos da regra; de volta para A, a geração seguinte dele, no
    lugar; para a gestão, só o estorno. A concluída antes da ativação não mexe no livro."""
    alfa, beta = world.tech, world.tech_other
    sup = world.supervisor.headers
    await activate(engine, active=False)
    before = await resolve(client, alfa, await in_progress(client, world, alfa))
    await activate(engine)
    await opened(engine, (alfa.user.id, 73), (beta.user.id, 0))
    await assign(client, sup, before, beta.user.id)
    assert kinds(await entries(engine, alfa.user.id)) == ["opening"]
    assert kinds(await entries(engine, beta.user.id)) == ["opening"]

    t = await resolve(client, alfa, await in_progress(client, world, alfa))
    [act] = await activities(engine, t["id"])
    t = await assign(client, sup, t, beta.user.id)
    opening, gain, undo = await entries(engine, alfa.user.id)
    assert (undo["kind"], undo["points"], undo["reverses_id"]) == ("reversal", -7, gain["id"])
    assert undo["reason"] == "Correção do técnico da atividade 1 da OS-000002"
    assert (undo["created_by_id"], undo["balance_after"]) == (world.supervisor.user.id, 1001)
    assert undo["activity_id"] == act["id"]
    rows = await entries(engine, beta.user.id)
    assert kinds(rows) == ["opening", "completion"]
    assert rows[1]["occurrence"] == f"completion:{act['id']}:{beta.user.id}"
    assert (rows[1]["points"], rows[1]["balance_after"], rows[1]["generation"]) == (7, 207, 0)

    t = await assign(client, sup, t, alfa.user.id)
    back = (await entries(engine, alfa.user.id))[-1]
    assert (back["kind"], back["points"], back["generation"]) == ("completion", 7, 1)
    assert back["occurrence"] == f"completion:{act['id']}:{alfa.user.id}"
    assert back["balance_after"] == 1008
    assert kinds(await entries(engine, beta.user.id)) == ["opening", "completion", "reversal"]

    await assign(client, sup, t, world.supervisor.user.id)
    assert (await entries(engine, alfa.user.id))[-1]["kind"] == "reversal"
    assert await entries(engine, world.supervisor.user.id) == []


@requires_db
async def test_correction_from_a_former_technician(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Quem deixou de ser técnico tem o ganho estornado mesmo assim (o estorno não confere o
    papel), e o técnico certo ganha."""
    alfa, beta = world.tech, world.tech_other
    await activate(engine)
    await opened(engine, (alfa.user.id, 0), (beta.user.id, 0))
    t = await resolve(client, alfa, await in_progress(client, world, alfa))
    await sql(engine, "UPDATE users SET role = 'analyst' WHERE id = :u", u=alfa.user.id)
    await assign(client, world.supervisor.headers, t, beta.user.id)
    assert kinds(await entries(engine, alfa.user.id)) == ["opening", "completion", "reversal"]
    rows = await entries(engine, beta.user.id)
    assert kinds(rows) == ["opening", "completion"] and rows[1]["points"] == 7


# ------------------------------------------------------------------ abertura de quem chega depois


@requires_db
async def test_late_opening_counts_the_frozen_record(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A abertura de quem chega depois conta o registro congelado da ativação, sem recontar o
    histórico de agora: a concluída de antes da ativação corrigida para um técnico cadastrado
    depois não entra na abertura dele (0) e a de Tecnico Alfa não muda. Analista que vira técnico
    abre com 0."""
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)
    alfa = world.tech
    sup = world.supervisor.headers
    rules = await _put(client, sup, await _get(client, sup), completion_gain=7)
    rules = await _put(
        client,
        sup,
        rules,
        on_time_gain=3,
        late={"mode": "deduct", "points": 4},
        min_balance="negative",
        arrival_tolerance=15,
        arrival_time="server",
    )
    await _approve(client, sup, rules, *level_rules.RULE_KEYS)
    first = await resolve(client, alfa, await in_progress(client, world, alfa))
    seen = (await client.get(f"{API}/level-opening", headers=sup)).json()
    r = await client.post(
        f"{API}/level-opening/activate", json={"fingerprint": seen["fingerprint"]}, headers=sup
    )
    assert r.status_code == 200, r.text
    assert [(e["kind"], e["opening_count"]) for e in await entries(engine, alfa.user.id)] == [
        ("opening", 1)
    ]

    gama = await make_technician(engine, "Tecnico Gama")
    await assign(client, sup, first, gama.user.id)
    assert await entries(engine, gama.user.id) == []
    await resolve(client, gama, await in_progress(client, world, gama))
    rows = await entries(engine, gama.user.id)
    assert [(e["kind"], e["opening_count"], e["points"]) for e in rows] == [
        ("opening", 0, 200),
        ("completion", None, 7),
    ]
    assert [(e["kind"], e["opening_count"]) for e in await entries(engine, alfa.user.id)] == [
        ("opening", 1)
    ]

    analyst = world.analyst.user.id
    await sql(engine, "UPDATE users SET role = 'technician' WHERE id = :u", u=analyst)
    async with _maker(engine)() as db:
        user = await db.get(User, analyst)
        assert user is not None
        await level_rules.lock_shared(db)
        await level_ledger.lock(db, user.id)
        await level_hooks.ensure_opening(db, user)
        await level_hooks.ensure_opening(db, user)
        await db.commit()
    rows = await entries(engine, analyst)
    assert [(e["kind"], e["opening_count"], e["points"]) for e in rows] == [("opening", 0, 200)]


# ------------------------------------------------------------------ recategorização


@requires_db
async def test_recategorization_on_approval(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Com o elo ativo: aprovar só as faixas ou só o bônus dá 422 LEVEL_RULES_TOGETHER, sem gravar
    nem recategorizar; as duas juntas aprovam e recategorizam quem mudou de faixa (0 pontos, a
    versão na ocorrência, quem aprovou); quem não muda e quem não é mais técnico ficam como estão;
    um técnico novo abre pelas faixas novas com o bônus; o bônus mudado sozinho aprova."""
    alfa, beta = world.tech, world.tech_other
    sup = world.supervisor.headers
    former = await make_technician(engine, "Tecnico Antigo")
    rules = await _put(
        client,
        sup,
        await _get(client, sup),
        completion_gain=7,
        on_time_gain=3,
        late={"mode": "deduct", "points": 4},
        min_balance="negative",
        arrival_tolerance=15,
        arrival_time="server",
    )
    await _approve(client, sup, rules, *level_rules.RULE_KEYS)
    await sql(
        engine,
        "UPDATE system_settings SET value = value || jsonb_build_object('activated_at', :at)"
        " WHERE key = 'level.rules'",
        at="2026-11-30T12:00:00+00:00",
    )
    await opened(engine, (alfa.user.id, 73), (beta.user.id, 0), (former.user.id, 73))
    await sql(engine, "UPDATE users SET role = 'analyst' WHERE id = :u", u=former.user.id)

    bands = {"bronze": 150, "silver": 1100, "gold": 1401, "diamond": 1850}
    saved = await _put(client, sup, await _get(client, sup), points_bands=bands)
    for keys in (["points_bands"], ["opening_bonus"]):
        body = {"version": saved["version"], "keys": keys, "confirmers": {"profiles": [], "people": []}}
        r = await client.post(f"{API}/level-rules/approve", json=body, headers=sup)
        assert (r.status_code, r.json()) == (422, TOGETHER), keys
    assert (await _get(client, sup))["version"] == saved["version"]
    assert "recategorization" not in kinds(await entries(engine))

    both = await _approve(client, sup, saved, "points_bands", "opening_bonus")
    version = both["version"]
    opening, moved = await entries(engine, alfa.user.id)
    assert (moved["kind"], moved["points"], moved["balance_after"]) == ("recategorization", 0, 1001)
    assert (moved["tier_before"], moved["tier_after"]) == ("silver", "bronze")
    assert moved["occurrence"] == f"recategorization:{version}:{alfa.user.id}"
    assert moved["reason"] == (
        "Faixas de pontos aprovadas: Bronze 150 a 1.099 · Prata 1.100 a 1.400 · Ouro 1.401 a 1.849"
        " · Diamante 1.850 ou mais"
    )
    assert moved["created_by_id"] == world.supervisor.user.id
    assert kinds(await entries(engine, beta.user.id)) == ["opening"]
    assert kinds(await entries(engine, former.user.id)) == ["opening"]

    delta = await make_technician(engine, "Tecnico Delta")
    await resolve(client, delta, await in_progress(client, world, delta))
    rows = await entries(engine, delta.user.id)
    assert [(e["kind"], e["points"], e["tier_after"]) for e in rows] == [
        ("opening", 250, "bronze"),
        ("completion", 7, "bronze"),
    ]

    bonus = await _put(client, sup, both, opening_bonus=120)
    ok = await _approve(client, sup, bonus, "opening_bonus")
    assert ok["items"]["opening_bonus"]["state"] == "approved"
    assert kinds(await entries(engine, alfa.user.id)) == ["opening", "recategorization"]


# ------------------------------------------------------------------ selo, Meu elo e detalhe


@requires_db
async def test_badge_and_since_come_from_the_ledger(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Com o elo ativo, o selo é a categoria do livro, desde a última troca de categoria (numa
    consulta para todos), nunca em risco; sem lançamento, Bronze."""
    alfa, beta = world.tech, world.tech_other
    gama = await make_technician(engine, "Tecnico Gama")
    doc = await activate(engine)
    await opened(engine, (alfa.user.id, 73), (beta.user.id, 0), (gama.user.id, 151))
    newer = copy.deepcopy(doc)
    newer["items"]["points_bands"]["approved"]["value"] = {
        "bronze": 100,
        "silver": 1100,
        "gold": 1401,
        "diamond": 1850,
    }
    async with _maker(engine)() as db:
        actor = await db.get(User, world.supervisor.user.id)
        await level_hooks.recategorize(db, newer, 99, actor)
        await db.commit()
    by_tech = {e["technician_id"]: e for e in await entries(engine) if e["seq"] == 1}
    moved = (await entries(engine, alfa.user.id))[-1]
    assert moved["kind"] == "recategorization"
    assert kinds(await entries(engine, gama.user.id)) == ["opening"]

    ids = [alfa.user.id, beta.user.id, gama.user.id]
    async with _maker(engine)() as db:
        with statements(engine) as seen:
            since = await level_ledger.tier_since(db, ids)
        assert len(seen) == 1
        assert since == {
            alfa.user.id: moved["created_at"],
            beta.user.id: by_tech[beta.user.id]["created_at"],
            gama.user.id: by_tech[gama.user.id]["created_at"],
        }
        badges = await technician_levels.summaries(db, [*ids, world.analyst.user.id])
    assert badges == {
        alfa.user.id: LevelSummary(tier=T.BRONZE, since=moved["created_at"], at_risk=False),
        beta.user.id: LevelSummary(tier=T.BRONZE, since=since[beta.user.id], at_risk=False),
        gama.user.id: LevelSummary(tier=T.DIAMOND, since=since[gama.user.id], at_risk=False),
    }
    r = await client.get(f"{API}/technicians", headers=world.supervisor.headers)
    assert r.status_code == 200, r.text
    listed = {row["id"]: row["level"] for row in r.json()["items"]}
    assert listed[str(gama.user.id)]["tier"] == "diamond"
    assert listed[str(alfa.user.id)]["at_risk"] is False


@requires_db
async def test_my_level_and_detail_when_archived(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """/me/level com o elo ativo: as chaves do MyLevel, sem "points" nem "balance", a categoria do
    livro, as métricas dos 12 meses lidas e a frase nova. O detalhe da central traz `archived` e
    `points` (null sem abertura, com os motivos de verdade). Nada é gravado no elo de 12 meses."""
    alfa, beta = world.tech, world.tech_other
    await activate(engine)
    await opened(engine, (alfa.user.id, 73))
    await resolve(client, alfa, await in_progress(client, world, alfa))
    opening = (await entries(engine, alfa.user.id))[0]

    r = await client.get(f"{API}/me/level", headers=alfa.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == set(MyLevel.model_fields)
    assert "points" not in r.text and "balance" not in r.text
    assert (body["tier"], body["at_risk"], body["next"]) == ("silver", None, None)
    assert datetime.fromisoformat(body["since"]) == opening["created_at"]
    assert body["rules"] == ["A categoria muda conforme os atendimentos."]
    assert (body["criteria"], body["tiers"], body["occurrences"]) == ([], [], [])
    assert body["occurrences_total"] == 0
    assert (body["metrics"]["services"], body["metrics"]["as_assignee"]) == (1, 1)

    sup = world.supervisor.headers
    r = await client.get(f"{API}/technicians/{alfa.user.id}/level", headers=sup)
    assert r.status_code == 200, r.text
    detail = r.json()
    assert (detail["archived"], detail["tier"], detail["computed_tier"]) == (True, "silver", "silver")
    assert (detail["waived"], detail["technician_reasons"]) == (0, 0)
    assert (detail["occurrences"], detail["criteria"]) == ([], [])
    points = detail["points"]
    assert (points["balance"], points["tier"], points["opening_count"]) == (1008, "silver", 73)
    assert datetime.fromisoformat(points["opened_at"]) == opening["created_at"]
    assert datetime.fromisoformat(points["since"]) == opening["created_at"]

    r = await client.get(f"{API}/technicians/{beta.user.id}/level", headers=sup)
    detail = r.json()
    assert (detail["archived"], detail["points"], detail["tier"]) == (True, None, "bronze")
    assert detail["technician_reasons"] == 0
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM technician_levels")) == 0


@requires_db
async def test_twelve_month_level_is_archived(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Com o elo ativo: a rotina devolve 0, ensure_computed, mark_stale e refresh_one não gravam,
    o recálculo de todos e as desconsiderações dão 409 LEVEL_ARCHIVED, e a lista de Técnicos lê
    o selo do livro."""
    await activate(engine)
    tech = world.tech.user.id
    async with _maker(engine)() as db:
        assert await app_main._refresh_levels(db) == 0
        assert await technician_levels.ensure_computed(db) is False
        await technician_levels.mark_stale(db)
        await technician_levels.refresh_one(db, tech)
        await db.commit()
    sup = world.supervisor.headers
    r = await client.post(f"{API}/technicians/levels/refresh", headers=sup)
    assert (r.status_code, r.json()) == (409, ARCHIVED)
    waiver = {"kind": "late", "ref_id": str(uuid.uuid4()), "note": "Cliente atrasou a entrada"}
    r = await client.post(f"{API}/technicians/{tech}/level/waivers", json=waiver, headers=sup)
    assert (r.status_code, r.json()) == (409, ARCHIVED)
    r = await client.delete(f"{API}/technicians/{tech}/level/waivers/{uuid.uuid4()}", headers=sup)
    assert (r.status_code, r.json()) == (409, ARCHIVED)
    r = await client.get(f"{API}/technicians", headers=sup)
    assert r.status_code == 200, r.text
    assert {row["level"]["tier"] for row in r.json()["items"]} == {"bronze"}
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM technician_levels")) == 0


# ------------------------------------------------------------------ travas


@requires_db
async def test_post_waits_for_the_exclusive_rules_lock(engine: AsyncEngine, world: World) -> None:
    """Todo lançamento pega a trava compartilhada das regras antes de lê-las: com a exclusiva
    (salvar, aprovar, revisar, ativar) numa 2ª conexão, ele espera (pg_locks) e segue depois."""
    await activate(engine)
    await opened(engine, (world.tech.user.id, 0))

    async def adjust() -> int:
        async with _maker(engine)() as db:
            tech = await db.get(User, world.tech.user.id)
            actor = await db.get(User, world.supervisor.user.id)
            assert tech and actor
            entry = await level_ledger.adjust(
                db, tech, points=5, reason=REASON, actor=actor, request_id=uuid.uuid4()
            )
            await db.commit()
            return entry.balance_after

    async with engine.connect() as holder:
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('level-rules', 0))")
        )
        task = asyncio.create_task(adjust())
        await asyncio.wait_for(waiting(engine), 10)
        assert not task.done()
        await holder.rollback()
    assert await asyncio.wait_for(task, 10) == 205


@requires_db
async def test_sync_batch_while_the_central_concludes(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Lote do app [concluir OS-000001, concluir OS-000002] com a central concluindo a OS-000002 ao
    mesmo tempo: o lote espera a linha da OS (pg_locks), nada de impasse, e um ganho só para cada
    conclusão (a 2ª do lote é a "já aplicada")."""
    alfa = world.tech
    await activate(engine)
    await opened(engine, (alfa.user.id, 0))
    one = await in_progress(client, world, alfa)
    two = await in_progress(client, world, alfa)
    async with _maker(engine)() as db:
        ticket = await tickets_svc.get_ticket(db, uuid.UUID(two["id"]))
        actor = await db.get(User, world.supervisor.user.id)
        assert actor is not None
        body = TicketTransition(
            to_status="resolved", expected_version=ticket.version, resolution_notes=NOTES
        )
        await tickets_svc.transition_ticket(db, ticket, body, actor)
        batch = [
            op(t["id"], "transition", {"to_status": "resolved", "resolution_notes": NOTES})
            for t in (one, two)
        ]
        task = asyncio.create_task(push(client, alfa.headers, *batch))
        await asyncio.wait_for(waiting(engine), 10)
        assert not task.done()
        await db.commit()
    res = await asyncio.wait_for(task, 10)
    assert [r["status"] for r in res["results"]] == ["applied", "applied"], res
    rows = await entries(engine, alfa.user.id)
    assert kinds(rows) == ["opening", "completion", "completion"]
    gained = {row["activity_id"] for row in rows if row["kind"] == "completion"}
    expected = {(await activities(engine, t["id"]))[0]["id"] for t in (one, two)}
    assert gained == expected


@requires_db
async def test_refused_operation_leaves_no_effect(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Operação do lote recusada depois do gancho (o ganho já tinha entrado no SAVEPOINT dela): o
    ganho sai junto, e a OS e a atividade ficam como estavam."""
    alfa = world.tech
    await activate(engine)
    await opened(engine, (alfa.user.id, 0))
    t = await in_progress(client, world, alfa)

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise WorkflowError("Falha de teste depois da conclusão")

    monkeypatch.setattr(tickets_svc, "close_offers_on_status", refuse)
    res = await push(
        client,
        alfa.headers,
        op(t["id"], "transition", {"to_status": "resolved", "resolution_notes": NOTES}),
    )
    assert res["results"][0]["status"] == "rejected", res
    assert kinds(await entries(engine, alfa.user.id)) == ["opening"]
    assert [a["result"] for a in await activities(engine, t["id"])] == ["open"]
    r = await client.get(f"{API}/tickets/{t['id']}", headers=world.analyst.headers)
    assert r.json()["status"] == "in_progress"


def test_occurrence_and_reasons() -> None:
    """As chaves e os textos dos lançamentos dos efeitos (sem banco)."""
    activity, technician = uuid.uuid4(), uuid.uuid4()
    assert level_hooks.completion_occurrence(activity, technician) == (
        f"completion:{activity}:{technician}"
    )
    assert level_hooks.COMPLETION_REASON.format(code="OS-000123", seq=2) == (
        "Atendimento concluído: OS-000123 · atividade 2"
    )
    assert level_hooks.CORRECTION_REASON.format(code="OS-000123", seq=2) == (
        "Correção do técnico da atividade 2 da OS-000123"
    )
    assert UserRole.TECHNICIAN in {UserRole.TECHNICIAN}
