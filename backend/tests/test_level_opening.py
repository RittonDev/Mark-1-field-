"""Elo por pontos (Etapa 2): a abertura pelo histórico (services/level_opening.py e /level-opening).

A classificação (as regras 1 a 5, a ordem dos duplicados, as revisões e as desatualizadas), as
divisas da categoria e da abertura, a impressão, os técnicos e a contagem de hoje, os nomes
repetidos, os atendimentos (filtros, máscara de fila, ordem e o registro congelado), a preparação do
histórico, as guardas e a ativação (recusas, o registro, os lotes e a concorrência). As atividades
concluídas entram direto no banco quando o teste é só da classificação, ou pelo fluxo da OS pela
API. A montagem pelo histórico (B1b) é trocada por um dublê, e as marcas entram à mão numa OS que o
teste não mexe depois. Concorrência pelo método da regra geral (2ª conexão segurando a trava e
pg_locks com granted falso antes de soltar). Dados fictícios.
"""

import asyncio
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import settings
from app.core.enums import (
    ActivityResult,
    ActivitySource,
    ArrivalSource,
    LevelTier,
    OpeningExceptionKind,
    OpeningRecordStatus,
    TicketStatus,
)
from app.models import Ticket, TicketActivity, User
from app.models.ticket import ticket_helpers
from app.schemas.level_rules import RULE_KEYS, RULE_LABELS
from app.schemas.ticket import TicketTransition
from app.services import level_ledger, level_opening, level_rules, ticket_activities_history
from app.services import tickets as tickets_svc
from tests.conftest import World, requires_db
from tests.test_access import set_access
from tests.test_api import transition
from tests.test_level_hooks import (
    activities,
    entries,
    in_progress,
    resolve,
    resolve_raw,
    sql,
    statements,
    waiting,
)
from tests.test_level_ledger import _maker
from tests.test_level_rules import FILLED as RULE_VALUES
from tests.test_level_rules import _approve, _get, _put, _set_items
from tests.test_offers import make_technician

API = settings.API_PREFIX
X = OpeningExceptionKind
ST = OpeningRecordStatus
FC = {"source": "fieldcontrol"}
REASON = "Conferido com a operação no grupo"
NOTES = "Rolete trocado"
LOCK_RULES = "SELECT pg_advisory_xact_lock(hashtextextended('level-rules', 0))"


# ------------------------------------------------------------------ apoio


def ago(hours: float) -> datetime:
    return datetime.now(UTC) - timedelta(hours=hours)


async def approve_rules(client: AsyncClient, world: World, **values: Any) -> dict:
    """As 13 regras aprovadas pela tela (o elo continua inativo)."""
    sup = world.supervisor.headers
    rules = await _put(client, sup, await _get(client, sup), **{**RULE_VALUES, **values})
    return await _approve(client, sup, rules, *RULE_KEYS)


async def new_ticket(
    db: AsyncSession,
    world: World,
    *,
    status: TicketStatus = TicketStatus.CLOSED,
    assignee: uuid.UUID | None = None,
    owner: uuid.UUID | None = None,
    legacy: dict | None = None,
    helpers: Sequence[uuid.UUID] = (),
) -> Ticket:
    """Uma OS direto no banco (concluída: resolvida e fechada uma hora atrás, com chegada se for
    deste sistema)."""
    concluded = status in (TicketStatus.RESOLVED, TicketStatus.CLOSED)
    ticket = Ticket(
        title="Visita na Loja Exemplo",
        customer_id=uuid.UUID(world.customer_id),
        location_id=uuid.UUID(world.location_id),
        status=status,
        assignee_id=assignee,
        owner_id=owner,
        legacy=legacy,
        resolved_at=ago(1) if concluded else None,
        closed_at=ago(1) if status == TicketStatus.CLOSED else None,
        cancelled_at=ago(1) if status == TicketStatus.CANCELLED else None,
        arrived_at=ago(3) if concluded and legacy is None else None,
    )
    db.add(ticket)
    await db.flush()
    if helpers:
        await db.execute(
            insert(ticket_helpers), [{"ticket_id": ticket.id, "user_id": h} for h in helpers]
        )
    return ticket


async def done(
    db: AsyncSession,
    ticket: Ticket,
    technician_id: uuid.UUID | None,
    *,
    seq: int = 1,
    hours: float = 2.0,
    arrived: bool = True,
    source: ActivitySource = ActivitySource.NATIVE,
    name: str | None = None,
    helpers: Sequence[uuid.UUID] = (),
) -> TicketActivity:
    """Uma atividade concluída `hours` atrás, direto no banco."""
    finished = ago(hours)
    fc = source == ActivitySource.FIELDCONTROL
    activity = TicketActivity(
        ticket_id=ticket.id,
        seq=seq,
        source=source,
        technician_id=technician_id,
        technician_name=name,
        helper_ids=list(helpers),
        arrived_at=finished - timedelta(minutes=30) if arrived else None,
        arrival_source=(ArrivalSource.FIELDCONTROL if fc else ArrivalSource.APP)
        if arrived
        else None,
        finished_at=finished,
        result=ActivityResult.COMPLETED,
        opened_at=finished - timedelta(hours=1),
    )
    db.add(activity)
    await db.flush()
    return activity


async def opening(client: AsyncClient, headers: dict) -> dict:
    r = await client.get(f"{API}/level-opening", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def records(client: AsyncClient, headers: dict, **params: Any) -> dict:
    r = await client.get(f"{API}/level-opening/records", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def review(
    client: AsyncClient,
    headers: dict,
    ids: Sequence[object],
    decision: str,
    *,
    seen: dict | None = None,
    expect: int = 200,
    **extra: Any,
) -> Response:
    body = {
        "activity_ids": [str(i) for i in ids],
        "decision": decision,
        "seen": seen if seen is not None else {str(i): None for i in ids},
        **extra,
    }
    if decision != "clear":
        body.setdefault("reason", REASON)
    r = await client.post(f"{API}/level-opening/reviews", json=body, headers=headers)
    assert r.status_code == expect, r.text
    return r


def line(body: dict, technician_id: object) -> dict:
    return next(t for t in body["technicians"] if t["technician"]["id"] == str(technician_id))


def sums_hold(body: dict) -> None:
    """Σ considerados dos técnicos = considerados da conciliação; recebidos = considerados +
    fora."""
    rec = body["reconciliation"]
    assert sum(t["counted"] for t in body["technicians"]) == rec["counted"]["total"]
    pending = sum(p["count"] for p in rec["pending"])
    assert rec["received"] == rec["counted"]["total"] + rec["excluded"] + pending


def by_activity(page: dict) -> dict[str, dict]:
    return {item["activity_id"]: item for item in page["items"]}


async def frozen(engine: AsyncEngine) -> dict[uuid.UUID, dict[str, Any]]:
    async with engine.connect() as conn:
        found = await conn.execute(text("SELECT * FROM level_opening_records"))
        return {row["activity_id"]: dict(row) for row in found.mappings()}


async def mark(engine: AsyncEngine, ticket_id: object, *, failed: bool = False) -> None:
    """A marca do histórico à mão (numa OS que o teste não mexe depois)."""
    await sql(
        engine,
        "INSERT INTO ticket_activity_backfill (ticket_id, created_at, failed_at, error)"
        " VALUES (:t, now(), CASE WHEN :f THEN now() END, CASE WHEN :f THEN 'RuntimeError' END)",
        t=uuid.UUID(str(ticket_id)),
        f=failed,
    )


async def activate_doc(conn: Any, world: World) -> None:
    """O que a ativação grava no documento (numa conexão que segura a trava)."""
    await conn.execute(
        text(
            "UPDATE system_settings SET value = value || jsonb_build_object("
            "'activated_at', CAST(:at AS text), 'activated_by',"
            " jsonb_build_object('id', CAST(:id AS text), 'name', 'Super'))"
            " WHERE key = 'level.rules'"
        ),
        {"at": datetime.now(UTC).isoformat(), "id": str(world.supervisor.user.id)},
    )


# ------------------------------------------------------------------ classificação


@requires_db
async def test_each_rule_and_the_duplicate_order(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Cada regra (sem técnico, não técnico, OS cancelada, nativa sem chegada, o mesmo técnico de
    novo) e a ordem dos duplicados: conta a 1ª que passou nas regras 1 a 4 (a do Field Control sem
    chegada conta); a revisão não muda quem é a 1ª. Improdutiva e fim no futuro não são
    recebidos."""
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    async with _maker(engine)() as db:
        one = await new_ticket(db, world, assignee=alfa)
        a1 = await done(db, one, alfa, seq=1, hours=10)
        a2 = await done(db, one, alfa, seq=2, hours=9)
        b3 = await done(db, one, beta, seq=3, hours=8)
        two = await new_ticket(db, world, assignee=alfa)
        a_no = await done(db, two, alfa, seq=1, hours=7, arrived=False)
        a_first = await done(db, two, alfa, seq=2, hours=6)
        a_again = await done(db, two, alfa, seq=3, hours=5)
        fc = await new_ticket(db, world, legacy=FC)
        nobody = await done(
            db, fc, None, hours=4, source=ActivitySource.FIELDCONTROL, name="Fulano Externo"
        )
        b_fc = await done(
            db, fc, beta, seq=2, hours=3.5, arrived=False, source=ActivitySource.FIELDCONTROL
        )
        office = await new_ticket(db, world)
        analyst = await done(db, office, world.analyst.user.id, hours=3)
        gone = await new_ticket(db, world, status=TicketStatus.CANCELLED)
        cancelled = await done(db, gone, alfa, hours=2)
        later = await new_ticket(db, world)
        await done(db, later, beta, hours=-2)  # fim no futuro: ainda não é recebido
        lost = await done(db, later, beta, seq=2, hours=1)
        lost.result = ActivityResult.UNPRODUCTIVE
        await db.commit()

    sup = world.supervisor.headers
    body = await opening(client, sup)
    page = await records(client, sup, status="all")
    kinds = {item["activity_id"]: item["kind"] for item in page["items"]}
    assert kinds == {
        str(a1.id): None,
        str(a2.id): "duplicate",
        str(b3.id): None,
        str(a_no.id): "no_arrival",
        str(a_first.id): None,
        str(a_again.id): "duplicate",
        str(nobody.id): "no_technician",
        str(b_fc.id): None,
        str(analyst.id): "not_technician",
        str(cancelled.id): "cancelled_ticket",
    }
    assert (line(body, alfa)["counted"], line(body, alfa)["pending"]) == (2, 4)
    assert (line(body, beta)["counted"], line(body, beta)["pending"]) == (2, 0)
    rec = body["reconciliation"]
    assert rec["received"] == 10
    assert rec["counted"] == {"total": 4, "by_default": 4, "by_review": 0}
    assert rec["pending"] == [
        {"kind": "no_technician", "count": 1},
        {"kind": "not_technician", "count": 1},
        {"kind": "cancelled_ticket", "count": 1},
        {"kind": "no_arrival", "count": 1},
        {"kind": "duplicate", "count": 2},
    ]
    sums_hold(body)
    assert body["context"]["tickets"] == 6
    assert body["context"]["tickets_with_completed"] == 5
    assert body["context"]["results"] == {"completed": 11, "unproductive": 1}

    # "Não contar" a 1ª não promove a 2ª: ela continua esperando a revisão.
    await review(client, sup, [a1.id], "exclude")
    statuses = {
        i["activity_id"]: i["status"] for i in (await records(client, sup, status="all"))["items"]
    }
    assert (statuses[str(a1.id)], statuses[str(a2.id)]) == ("excluded", "pending")
    after = await opening(client, sup)
    assert line(after, alfa)["counted"] == 1
    sums_hold(after)


@requires_db
async def test_tier_boundaries_and_opening_points(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """As divisas da abertura (51 · 101 · 151) na categoria e na abertura (início da faixa de pontos
    + bônus), e os totais por categoria."""
    plan = {50: None, 51: None, 100: None, 101: None, 150: None, 151: None}
    for count in plan:
        plan[count] = (await make_technician(engine, f"Tecnico {count}")).user.id
    async with _maker(engine)() as db:
        rows: list[dict[str, Any]] = []
        for i in range(max(plan)):
            ticket = await new_ticket(db, world)
            finished = ago(2 + i / 100)
            for count, technician_id in plan.items():
                if count > i:
                    rows.append(
                        {
                            "id": uuid.uuid4(),
                            "ticket_id": ticket.id,
                            "seq": len([c for c in plan if c > i and c <= count]),
                            "source": ActivitySource.NATIVE,
                            "technician_id": technician_id,
                            "arrived_at": finished - timedelta(minutes=30),
                            "arrival_source": ArrivalSource.APP,
                            "finished_at": finished,
                            "result": ActivityResult.COMPLETED,
                            "opened_at": finished - timedelta(hours=1),
                        }
                    )
        await db.execute(insert(TicketActivity.__table__), rows)
        await db.commit()
    body = await opening(client, world.supervisor.headers)
    expected = {
        50: ("bronze", 200),
        51: ("silver", 1001),
        100: ("silver", 1001),
        101: ("gold", 1501),
        150: ("gold", 1501),
        151: ("diamond", 1950),
    }
    for count, technician_id in plan.items():
        found = line(body, technician_id)
        assert found["counted"] == count
        assert (found["tier"], found["opening_points"]) == expected[count], count
    assert body["totals"] == {
        "technicians": 8,
        "tiers": [
            {"tier": "bronze", "technicians": 3, "opening_points": 200},
            {"tier": "silver", "technicians": 2, "opening_points": 1001},
            {"tier": "gold", "technicians": 2, "opening_points": 1501},
            {"tier": "diamond", "technicians": 1, "opening_points": 1950},
        ],
    }
    sums_hold(body)


@requires_db
async def test_fingerprint_is_stable_and_sensitive(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """A impressão: a mesma nas leituras seguidas; a contagem que muda sem mudar a categoria não a
    muda; a categoria que muda e o bônus que muda, sim."""
    sup = world.supervisor.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    small = {"count_bands": {"silver": 2, "gold": 3, "diamond": 4}}
    await _put(client, sup, await _get(client, sup), **small)
    async with _maker(engine)() as db:
        await done(db, await new_ticket(db, world), alfa)
        await db.commit()
    first = (await opening(client, sup))["fingerprint"]
    assert len(first) == 16 and int(first, 16) >= 0
    assert (await opening(client, sup))["fingerprint"] == first
    async with _maker(engine)() as db:
        await done(db, await new_ticket(db, world), beta)
        await db.commit()
    body = await opening(client, sup)
    assert (line(body, beta)["counted"], body["fingerprint"]) == (1, first)
    async with _maker(engine)() as db:
        await done(db, await new_ticket(db, world), alfa)
        await db.commit()
    body = await opening(client, sup)
    assert line(body, alfa)["tier"] == "silver"
    second = body["fingerprint"]
    assert second != first
    rules = await _get(client, sup)
    await _put(client, sup, rules, opening_bonus=120)
    assert (await opening(client, sup))["fingerprint"] not in (first, second)


@requires_db
async def test_every_technician_and_the_file_count(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Todos com papel técnico entram (inativo, bloqueado, sem acesso ao app, sem atendimento =
    Bronze), com o e-mail e a situação. "Na ficha" (a contagem de hoje) difere dos considerados
    quando esperado: a atividade do Field Control concluída por Beta antes da do responsável Alfa
    conta para Beta, e a OS em que Alfa foi auxiliar conta na ficha dele, não na abertura."""
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    idle = await make_technician(engine, "Tecnico Parado", active=False)
    await sql(
        engine,
        "UPDATE users SET operational_status = 'blocked' WHERE id = :u",
        u=world.tech_other.user.id,
    )
    await sql(
        engine, "UPDATE users SET operational_status = 'inactive' WHERE id = :u", u=idle.user.id
    )
    async with _maker(engine)() as db:
        fc = await new_ticket(db, world, assignee=alfa, legacy=FC)
        await done(db, fc, beta, hours=8, source=ActivitySource.FIELDCONTROL)
        await done(db, fc, alfa, seq=2, hours=6, source=ActivitySource.FIELDCONTROL)
        helped = await new_ticket(db, world, assignee=beta, helpers=[alfa])
        await done(db, helped, beta, hours=4, helpers=[alfa])
        await db.commit()
    body = await opening(client, world.supervisor.headers)
    found_alfa, found_beta = line(body, alfa), line(body, beta)
    assert (found_alfa["counted"], found_alfa["file_count"], found_alfa["helper"]) == (1, 2, 1)
    assert (found_beta["counted"], found_beta["file_count"], found_beta["helper"]) == (2, 1, 0)
    assert found_beta["operational_status"] == "blocked"
    parked = line(body, idle.user.id)
    assert (parked["counted"], parked["tier"], parked["opening_points"]) == (0, "bronze", 200)
    assert (parked["operational_status"], parked["email"]) == (
        "inactive",
        "tecnico.parado@teste.com.br",
    )
    assert {t["technician"]["id"] for t in body["technicians"]} == {
        str(alfa),
        str(beta),
        str(idle.user.id),
    }
    sums_hold(body)


# ------------------------------------------------------------------ revisões


@requires_db
async def test_reviews_count_exclude_and_clear(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Contar (a exceção para o técnico dela ou para o escolhido), não contar e voltar ao padrão;
    o técnico escolhido é obrigatório, com papel técnico, nas regras 1 e 2 e sobra nas outras;
    o motivo de 10 a 500; o que conta por padrão (inclusive revisado para não contar) não se
    "conta" de novo."""
    sup = world.supervisor.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    async with _maker(engine)() as db:
        nobody = await done(db, await new_ticket(db, world, legacy=FC), None, name="Fulano Externo")
        default = await done(db, await new_ticket(db, world), beta)
        gone = await done(
            db, await new_ticket(db, world, status=TicketStatus.CANCELLED), alfa, hours=3
        )
        await db.commit()

    for extra, message in (
        ({}, "Escolha o técnico que fez o atendimento"),
        ({"technician_id": str(world.analyst.user.id)}, "Escolha o técnico que fez o atendimento"),
    ):
        r = await review(client, sup, [nobody.id], "count", expect=422, **extra)
        assert (r.json()["code"], r.json()["detail"]) == ("LEVEL_OPENING_TECHNICIAN", message)
    extra_tech = (
        "Só sem técnico identificável, com responsável que não é técnico ou com nome repetido se "
        "escolhe o técnico"
    )
    r = await review(client, sup, [gone.id], "count", expect=422, technician_id=str(alfa))
    assert r.json() == {"detail": extra_tech, "code": "LEVEL_OPENING_TECHNICIAN"}
    r = await review(client, sup, [gone.id], "exclude", expect=422, technician_id=str(alfa))
    assert r.json()["detail"] == extra_tech
    for reason in ("curto", None, "x" * 501):
        r = await review(client, sup, [gone.id], "count", expect=422, reason=reason)
        assert r.json() == {
            "detail": "Escreva o motivo com 10 a 500 caracteres",
            "code": "LEVEL_REASON",
        }
    default_msg = {"detail": "Este atendimento já conta", "code": "LEVEL_OPENING_COUNT_DEFAULT"}
    r = await review(client, sup, [default.id], "count", expect=422)
    assert r.json() == default_msg
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM level_opening_reviews")) == 0

    assert (await review(client, sup, [nobody.id], "count", technician_id=str(alfa))).json() == {
        "updated": 1
    }
    await review(client, sup, [gone.id], "count")
    await review(client, sup, [default.id], "exclude")
    page = by_activity(await records(client, sup, status="all"))
    assert page[str(nobody.id)]["status"] == "included"
    assert page[str(nobody.id)]["credited"]["id"] == str(alfa)
    assert page[str(nobody.id)]["review"]["technician"]["id"] == str(alfa)
    assert page[str(nobody.id)]["review"]["by"] == {
        "id": str(world.supervisor.user.id),
        "name": "Super",
    }
    assert (page[str(gone.id)]["status"], page[str(gone.id)]["credited"]["id"]) == (
        "included",
        str(alfa),
    )
    assert page[str(default.id)]["status"] == "excluded"
    assert page[str(default.id)]["review"]["reason"] == REASON
    body = await opening(client, sup)
    assert (line(body, alfa)["counted"], line(body, beta)["counted"]) == (2, 0)
    assert body["reconciliation"]["counted"] == {"total": 2, "by_default": 0, "by_review": 2}
    sums_hold(body)

    # Revisado para não contar: "Contar" de novo continua 422; volta por "Voltar ao padrão".
    seen = {str(default.id): page[str(default.id)]["review"]["at"]}
    r = await review(client, sup, [default.id], "count", seen=seen, expect=422)
    assert r.json() == default_msg
    assert (await review(client, sup, [default.id], "clear", seen=seen)).json() == {"updated": 1}
    page = by_activity(await records(client, sup, status="all"))
    assert (page[str(default.id)]["status"], page[str(default.id)]["review"]) == ("counted", None)


@requires_db
async def test_reviews_duplicate_seen_queue_and_all_or_nothing(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """Contar para quem já tem atendimento considerado na OS pede `duplicate` (também com dois
    itens do pedido na mesma OS); duas revisões partindo da mesma tela: a 2ª dá 409 e a 1ª fica;
    OS de outra fila: 403 para o lote todo; o lote é tudo ou nada; atendimento inexistente: 404."""
    sup = world.supervisor.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    async with _maker(engine)() as db:
        shared = await new_ticket(db, world, owner=world.supervisor.user.id)
        await done(db, shared, alfa, hours=5)
        nobody = await done(db, shared, None, seq=2, hours=4, name="Fulano Externo")
        pair = await new_ticket(db, world, owner=world.supervisor.user.id)
        first = await done(db, pair, None, hours=3, name="Fulano Externo")
        second = await done(db, pair, None, seq=2, hours=2, name="Fulano Externo")
        other = await new_ticket(db, world, owner=world.admin.user.id)
        foreign = await done(db, other, beta, hours=1)
        await db.commit()

    duplicate = {
        "detail": "Este técnico já tem um atendimento contado nesta OS",
        "code": "LEVEL_OPENING_DUPLICATE",
    }
    r = await review(client, sup, [nobody.id], "count", technician_id=str(alfa), expect=422)
    assert r.json() == duplicate
    r = await review(
        client, sup, [first.id, second.id], "count", technician_id=str(beta), expect=422
    )
    assert r.json() == duplicate
    await review(
        client, sup, [first.id, second.id], "count", technician_id=str(beta), duplicate=True
    )
    await review(client, sup, [nobody.id], "count", technician_id=str(alfa), duplicate=True)
    body = await opening(client, sup)
    assert (line(body, alfa)["counted"], line(body, beta)["counted"]) == (2, 3)
    sums_hold(body)

    # Duas revisões partindo da mesma tela.
    await review(client, sup, [foreign.id], "exclude")
    r = await review(
        client, sup, [foreign.id], "exclude", reason="Outro motivo da revisão", expect=409
    )
    assert r.json() == {
        "detail": "Outra pessoa revisou estes atendimentos agora: confira de novo",
        "code": "LEVEL_OPENING_REVIEW_CHANGED",
    }
    page = by_activity(await records(client, sup, status="all"))
    assert page[str(foreign.id)]["review"]["reason"] == REASON

    # Tudo ou nada: um item que não vale derruba o pedido.
    async with engine.connect() as conn:
        before = await conn.scalar(text("SELECT count(*) FROM level_opening_reviews"))
    seen = {str(foreign.id): page[str(foreign.id)]["review"]["at"], str(first.id): None}
    r = await review(client, sup, [foreign.id, first.id], "clear", seen=seen, expect=409)
    r = await review(client, sup, [uuid.uuid4()], "exclude", expect=404)
    assert r.json()["detail"] == "Atendimento não encontrado"
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM level_opening_reviews")) == before

    # OS de outra fila (supervisor com "Somente a própria fila"): 403 para o lote todo.
    await set_access(
        client, world.admin.headers, world.supervisor.user.id, scope="own", unowned=False
    )
    seen = {
        str(first.id): page[str(first.id)]["review"]["at"],
        str(foreign.id): page[str(foreign.id)]["review"]["at"],
    }
    r = await review(client, sup, [first.id, foreign.id], "clear", seen=seen, expect=403)
    assert r.json()["code"] == "QUEUE_FORBIDDEN"
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM level_opening_reviews")) == before


@requires_db
async def test_stale_reviews_follow_the_situation_of_now(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A revisão que deixou de valer fica desatualizada e vale a situação de agora, também na
    ativação: R1 depois de "Contar para Tecnico Alfa"; o técnico escolhido vira analista; a OS de
    um "Contar" de duplicado é cancelada; a OS cancelada contada é reaberta."""
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)
    sup = world.supervisor.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    delta = (await make_technician(engine, "Tecnico Delta")).user.id
    await approve_rules(client, world)
    async with _maker(engine)() as db:
        corrected_os = await new_ticket(db, world)
        corrected = await done(db, corrected_os, None, name="Tecnico Alfa")
        demoted = await done(db, await new_ticket(db, world), None, hours=3, name="Fulano")
        dup_os = await new_ticket(db, world)
        await done(db, dup_os, beta, hours=5)
        dup = await done(db, dup_os, beta, seq=2, hours=4)
        back_os = await new_ticket(db, world, status=TicketStatus.CANCELLED)
        back = await done(db, back_os, beta, hours=6)
        await db.commit()
    await review(client, sup, [corrected.id], "count", technician_id=str(alfa))
    await review(client, sup, [demoted.id], "count", technician_id=str(delta))
    await review(client, sup, [dup.id], "count")
    await review(client, sup, [back.id], "count")
    page = by_activity(await records(client, sup, status="all"))
    assert {page[str(a.id)]["status"] for a in (corrected, demoted, dup, back)} == {"included"}

    r = await client.get(f"{API}/tickets/{corrected_os.id}", headers=sup)
    r = await client.post(
        f"{API}/tickets/{corrected_os.id}/assign",
        json={"assignee_id": str(beta), "expected_version": r.json()["version"]},
        headers=sup,
    )
    assert r.status_code == 200, r.text
    await sql(engine, "UPDATE users SET role = 'analyst' WHERE id = :u", u=delta)
    await sql(engine, "UPDATE tickets SET status = 'cancelled' WHERE id = :t", t=dup_os.id)
    await sql(engine, "UPDATE tickets SET status = 'reopened' WHERE id = :t", t=back_os.id)

    page = by_activity(await records(client, sup, status="all"))
    expected = {
        corrected.id: ("counted", None, str(beta)),
        demoted.id: ("pending", "no_technician", None),
        dup.id: ("pending", "cancelled_ticket", None),
        back.id: ("counted", None, str(beta)),
    }
    for activity_id, (status, kind, credited) in expected.items():
        item = page[str(activity_id)]
        assert (item["status"], item["kind"]) == (status, kind), activity_id
        assert (item["credited"]["id"] if item["credited"] else None) == credited
        assert item["review"]["stale"] is True
        assert item["review"]["decision"] == "count"
    body = await opening(client, sup)
    sums_hold(body)
    r = await client.post(
        f"{API}/level-opening/activate", json={"fingerprint": body["fingerprint"]}, headers=sup
    )
    assert r.status_code == 200, r.text
    stored = await frozen(engine)
    for activity_id, (status, kind, credited) in expected.items():
        row = stored[activity_id]
        assert (row["status"], row["kind"]) == (status, kind)
        assert (str(row["credited_id"]) if row["credited_id"] else None) == credited
    page = by_activity(await records(client, sup, status="all"))
    assert all(page[str(a.id)]["review"]["stale"] for a in (corrected, demoted, dup, back))


@requires_db
async def test_repeated_names(client: AsyncClient, world: World, engine: AsyncEngine) -> None:
    """ "Tecnico Alfa" e "Técnico Alfa" saem no mesmo grupo, com os considerados de cada cadastro;
    contar os do 1º para o 2º muda as duas categorias (até o que contava por padrão); para técnico
    de fora do grupo, 422."""
    sup = world.supervisor.headers
    plain = (await make_technician(engine, "Tecnico Alfa")).user.id
    accent = (await make_technician(engine, "Técnico Alfa")).user.id
    await _put(
        client, sup, await _get(client, sup), count_bands={"silver": 2, "gold": 3, "diamond": 4}
    )
    async with _maker(engine)() as db:
        one = await done(db, await new_ticket(db, world), plain, hours=3)
        two = await done(db, await new_ticket(db, world), plain, hours=2)
        await db.commit()
    body = await opening(client, sup)
    [group] = body["repeated_names"]
    assert group["name"] == "Tecnico Alfa"
    assert group["technicians"] == [
        {"technician": {"id": str(plain), "name": "Tecnico Alfa"}, "counted": 2},
        {"technician": {"id": str(accent), "name": "Técnico Alfa"}, "counted": 0},
    ]
    assert (line(body, plain)["tier"], line(body, accent)["tier"]) == ("silver", "bronze")
    r = await review(
        client, sup, [one.id], "count", technician_id=str(world.tech.user.id), expect=422
    )
    assert r.json() == {
        "detail": "Escolha outro cadastro com o mesmo nome",
        "code": "LEVEL_OPENING_TECHNICIAN",
    }
    r = await review(client, sup, [one.id], "count", technician_id=str(plain), expect=422)
    assert r.json()["detail"] == "Escolha outro cadastro com o mesmo nome"
    await review(client, sup, [one.id, two.id], "count", technician_id=str(accent))
    body = await opening(client, sup)
    assert (line(body, plain)["counted"], line(body, accent)["counted"]) == (0, 2)
    assert (line(body, plain)["tier"], line(body, accent)["tier"]) == ("bronze", "silver")
    assert [t["counted"] for t in body["repeated_names"][0]["technicians"]] == [0, 2]
    sums_hold(body)


# ------------------------------------------------------------------ atendimentos (registros)


@requires_db
async def test_records_filters_mask_order_and_frozen_record(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Os atendimentos: cada situação (com `reviewed`) e motivo, `kinds` sem o filtro de motivo, o
    técnico pela atividade e pelo creditado, a ordem (fim desc, seq), as páginas e os limites. O
    analista com "Somente a própria fila" vê a OS de outra fila mascarada, sem o motivo da revisão,
    com as mesmas contagens. Depois da ativação, a rota lê o registro congelado."""
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)
    sup = world.supervisor.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    analyst = world.analyst.user.id
    await approve_rules(client, world)
    async with _maker(engine)() as db:
        t1 = await new_ticket(db, world, owner=world.supervisor.user.id)
        a1 = await done(db, t1, alfa, hours=10)
        a2 = await done(db, t1, alfa, seq=2, hours=9)
        t2 = await new_ticket(db, world, owner=analyst)
        b1 = await done(db, t2, beta, hours=8)
        n2 = await done(db, t2, None, seq=2, hours=7, name="Fulano Externo")
        t3 = await new_ticket(db, world, owner=world.supervisor.user.id)
        office = await done(db, t3, analyst, hours=6)
        t4 = await new_ticket(db, world, owner=world.supervisor.user.id)
        same_a = await done(db, t4, alfa, hours=5)
        same_b = await done(db, t4, beta, seq=2, hours=5)
        same_b.finished_at = same_a.finished_at
        await db.commit()
    await review(client, sup, [a2.id], "exclude")
    await review(client, sup, [n2.id], "count", technician_id=str(alfa))

    all_ids = [same_a.id, same_b.id, office.id, n2.id, b1.id, a2.id, a1.id]
    page = await records(client, sup, status="all")
    assert [i["activity_id"] for i in page["items"]] == [str(i) for i in all_ids]
    assert page["total"] == 7 and page["page_size"] == 50
    assert page["kinds"] == [
        {"kind": "no_technician", "count": 1},
        {"kind": "not_technician", "count": 1},
        {"kind": "duplicate", "count": 1},
    ]
    assert [i["activity_id"] for i in (await records(client, sup))["items"]] == [str(office.id)]
    assert [i["activity_id"] for i in (await records(client, sup, status="reviewed"))["items"]] == [
        str(n2.id),
        str(a2.id),
    ]
    counted = await records(client, sup, status="counted")
    assert [i["activity_id"] for i in counted["items"]] == [
        str(same_a.id),
        str(same_b.id),
        str(b1.id),
        str(a1.id),
    ]
    assert counted["kinds"] == []
    assert [i["activity_id"] for i in (await records(client, sup, status="included"))["items"]] == [
        str(n2.id)
    ]
    assert [i["activity_id"] for i in (await records(client, sup, status="excluded"))["items"]] == [
        str(a2.id)
    ]
    dup = await records(client, sup, status="all", kind="duplicate")
    assert [i["activity_id"] for i in dup["items"]] == [str(a2.id)]
    assert dup["kinds"] == page["kinds"]
    mine = await records(client, sup, status="all", technician_id=str(alfa))
    assert [i["activity_id"] for i in mine["items"]] == [
        str(same_a.id),
        str(n2.id),
        str(a2.id),
        str(a1.id),
    ]
    second = await records(client, sup, status="all", page=2, page_size=3)
    assert [i["activity_id"] for i in second["items"]] == [str(i) for i in all_ids[3:6]]
    for size in (0, 5001):
        r = await client.get(
            f"{API}/level-opening/records", params={"page_size": size}, headers=sup
        )
        assert r.status_code == 422, size

    # O analista com "Somente a própria fila" (e com Configurações): a OS de outra fila mascarada.
    await set_access(
        client,
        world.admin.headers,
        analyst,
        items={"setup.settings": "view"},
        scope="own",
        unowned=False,
    )
    own = await records(client, world.analyst.headers, status="all")
    assert (own["total"], own["kinds"]) == (page["total"], page["kinds"])
    items = by_activity(own)
    hidden = items[str(a2.id)]
    assert hidden["ticket"] == {"id": None, "code": None, "hidden": True}
    assert hidden["review"]["reason"] is None
    assert hidden["review"]["decision"] == "exclude"
    assert hidden["review"]["by"]["id"] == str(world.supervisor.user.id)
    visible = items[str(n2.id)]
    assert visible["ticket"]["code"] == "OS-000002" and visible["ticket"]["hidden"] is False
    assert visible["review"]["reason"] == REASON
    assert visible["credited"]["id"] == str(alfa)

    # Ativado: o registro congelado (mudar o técnico da atividade não muda o que a rota devolve).
    body = await opening(client, sup)
    r = await client.post(
        f"{API}/level-opening/activate", json={"fingerprint": body["fingerprint"]}, headers=sup
    )
    assert r.status_code == 200, r.text
    before = await records(client, sup, status="all")
    await sql(
        engine, "UPDATE ticket_activities SET technician_id = :b WHERE id = :a", b=beta, a=a1.id
    )
    after = await records(client, sup, status="all")
    assert after == before
    assert by_activity(after)[str(a1.id)]["technician"]["id"] == str(alfa)
    assert by_activity(after)[str(n2.id)]["review"]["stale"] is False


# ------------------------------------------------------------------ preparação e guardas


@requires_db
async def test_preparation_hides_a_partial_simulation(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Com OS por montar, o GET não traz técnicos, totais, conciliação, contexto nem impressão, e
    atendimentos e revisões dão 422; preparar chama um bloco do histórico e devolve o progresso. Só
    com falhas, a simulação aparece (sem a OS que falhou, a de outra fila mascarada) e a ativação
    espera; "Tentar de novo" devolve a OS à fila. Com uma regra a validar, os valores de agora,
    `approved` falso e o `missing` de /level-rules."""
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)
    sup = world.supervisor.headers
    blocks: list[int] = []

    async def block(db: AsyncSession, *, size: int = 100) -> int:
        blocks.append(size)
        return 0

    monkeypatch.setattr(ticket_activities_history, "prepare_block", block)
    await approve_rules(client, world)
    async with _maker(engine)() as db:
        marked = await new_ticket(db, world, owner=world.admin.user.id)
        await done(db, await new_ticket(db, world), world.tech.user.id)
        await db.commit()
    await mark(engine, marked.id)

    body = await opening(client, sup)
    assert body["preparation"] == {"pending": 1, "total": 2, "failed": 0, "failed_tickets": []}
    assert (body["technicians"], body["fingerprint"], body["totals"]) == ([], None, None)
    assert (body["reconciliation"], body["context"]) == (None, None)
    assert body["rules"]["approved"] is True and body["repeated_names"] == []
    not_ready = {
        "detail": "O histórico ainda não está pronto: faltam 1 OS",
        "code": "LEVEL_HISTORY_NOT_READY",
    }
    r = await client.get(f"{API}/level-opening/records", headers=sup)
    assert (r.status_code, r.json()) == (422, not_ready)
    r = await review(client, sup, [uuid.uuid4()], "exclude", expect=422)
    assert r.json() == not_ready
    r = await client.post(f"{API}/level-opening/prepare", json={}, headers=sup)
    assert (r.status_code, r.json()) == (200, {"pending": 1, "total": 2, "failed": 0})
    assert blocks == [100]

    await sql(
        engine,
        "UPDATE ticket_activity_backfill SET failed_at = now(), error = 'RuntimeError'",
    )
    body = await opening(client, sup)
    assert body["preparation"]["failed"] == 1
    assert body["preparation"]["failed_tickets"] == [
        {"ticket": {"id": str(marked.id), "code": "OS-000001", "hidden": False}}
    ]
    assert body["fingerprint"] is not None and len(body["technicians"]) == 2
    sums_hold(body)
    assert (await records(client, sup, status="all"))["total"] == 1
    r = await client.post(
        f"{API}/level-opening/activate", json={"fingerprint": body["fingerprint"]}, headers=sup
    )
    assert (r.status_code, r.json()) == (422, not_ready)

    await set_access(
        client,
        world.admin.headers,
        world.analyst.user.id,
        items={"setup.settings": "view"},
        scope="own",
        unowned=False,
    )
    seen = await opening(client, world.analyst.headers)
    assert seen["preparation"]["failed_tickets"] == [
        {"ticket": {"id": None, "code": None, "hidden": True}}
    ]
    assert seen["can_edit"] is False

    r = await client.post(f"{API}/level-opening/prepare", json={"retry_failed": True}, headers=sup)
    assert (r.status_code, r.json()) == (200, {"pending": 1, "total": 2, "failed": 0})
    await sql(engine, "DELETE FROM ticket_activity_backfill")

    rules = await _put(client, sup, await _get(client, sup), opening_bonus=150)
    body = await opening(client, sup)
    assert body["rules"]["approved"] is False
    assert body["rules"]["missing"] == rules["missing"]
    assert (body["rules"]["opening_bonus"], body["rules"]["count_bands"]) == (
        150,
        {"silver": 51, "gold": 101, "diamond": 151},
    )
    assert line(body, world.tech.user.id)["opening_points"] == 250


@requires_db
async def test_guards(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lê com Configurações (e Técnicos, no serviço); prepara com Configurações em Editar; revisa
    e ativa com Configurações em Editar e Técnicos, só administrador ou supervisor. O supervisor
    sem Técnicos: 403 no GET, nos atendimentos, nas revisões e na ativação, sem gravar nada, e o
    preparar passa. Técnico e cliente: 403."""
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)

    async def block(db: AsyncSession, *, size: int = 100) -> int:
        return 0

    monkeypatch.setattr(ticket_activities_history, "prepare_block", block)
    await approve_rules(client, world)
    async with _maker(engine)() as db:
        activity = await done(db, await new_ticket(db, world), world.tech.user.id)
        await db.commit()
    sup = world.supervisor.headers
    body = await opening(client, sup)
    assert body["can_edit"] is True and body["activation_enabled"] is True
    calls = [
        ("GET", "/level-opening", None),
        ("GET", "/level-opening/records", None),
        (
            "POST",
            "/level-opening/reviews",
            {
                "activity_ids": [str(activity.id)],
                "decision": "exclude",
                "reason": REASON,
                "seen": {str(activity.id): None},
            },
        ),
        ("POST", "/level-opening/activate", {"fingerprint": body["fingerprint"]}),
    ]
    prepare = ("POST", "/level-opening/prepare", {})
    for actor in (world.tech, world.requester):
        for method, path, payload in [*calls, prepare]:
            r = await client.request(method, f"{API}{path}", json=payload, headers=actor.headers)
            assert r.status_code == 403, (actor.user.role, path)
    r = await client.get(f"{API}/level-opening", headers=world.analyst.headers)
    assert (r.status_code, r.json()["item"]) == (403, "setup.settings")
    await _set_items(client, world, world.analyst.user.id, {"setup.settings": "edit"})
    assert (await opening(client, world.analyst.headers))["can_edit"] is False
    for method, path, payload in [calls[2], prepare]:
        r = await client.request(
            method, f"{API}{path}", json=payload, headers=world.analyst.headers
        )
        assert r.status_code == 403 and r.json()["detail"] == "Sem permissão para esta ação"

    await _set_items(client, world, world.supervisor.user.id, {"base.technicians": "none"})
    for method, path, payload in calls:
        r = await client.request(method, f"{API}{path}", json=payload, headers=sup)
        assert r.status_code == 403, path
        assert (r.json()["code"], r.json()["item"]) == ("MODULE_FORBIDDEN", "base.technicians")
    r = await client.post(f"{API}/level-opening/prepare", json={}, headers=sup)
    assert r.status_code == 200, r.text
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM level_opening_reviews")) == 0
        assert await conn.scalar(text("SELECT count(*) FROM level_openings")) == 0
        assert await conn.scalar(text("SELECT count(*) FROM technician_level_entries")) == 0


# ------------------------------------------------------------------ ativação


@requires_db
async def test_activation_refusals(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chave desligada 422; regra pendente 422; histórico por preparar 422; impressão 409; livro com
    lançamento 409; já ativo 409. Nenhuma recusa grava."""
    sup = world.supervisor.headers
    url = f"{API}/level-opening/activate"
    async with _maker(engine)() as db:
        marked = await new_ticket(db, world)
        await done(db, await new_ticket(db, world), world.tech.user.id)
        await db.commit()
    body = await opening(client, sup)
    r = await client.post(url, json={"fingerprint": body["fingerprint"]}, headers=sup)
    assert (r.status_code, r.json()) == (
        422,
        {
            "detail": "A ativação do elo por pontos ainda não foi liberada neste servidor",
            "code": "LEVEL_ACTIVATION_DISABLED",
        },
    )
    assert body["activation_enabled"] is False
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)
    r = await client.post(url, json={"fingerprint": body["fingerprint"]}, headers=sup)
    labels = ", ".join(RULE_LABELS[key] for key in RULE_KEYS)
    assert (r.status_code, r.json()) == (
        422,
        {"detail": f"Falta aprovar as regras do elo: {labels}", "code": "LEVEL_RULES_PENDING"},
    )
    await approve_rules(client, world)
    body = await opening(client, sup)
    await mark(engine, marked.id, failed=True)
    r = await client.post(url, json={"fingerprint": body["fingerprint"]}, headers=sup)
    assert (r.status_code, r.json()["code"]) == (422, "LEVEL_HISTORY_NOT_READY")
    await sql(engine, "DELETE FROM ticket_activity_backfill")
    r = await client.post(url, json={"fingerprint": "0000000000000000"}, headers=sup)
    assert (r.status_code, r.json()) == (
        409,
        {
            "detail": "A simulação mudou: confira de novo antes de ativar",
            "code": "LEVEL_OPENING_CHANGED",
        },
    )
    async with _maker(engine)() as db:
        user = await db.get(User, world.tech_other.user.id)
        assert user is not None
        await level_ledger.open_balance(db, user, 0, None)
        await db.commit()
    r = await client.post(url, json={"fingerprint": body["fingerprint"]}, headers=sup)
    assert (r.status_code, r.json()) == (
        409,
        {
            "detail": "Já há lançamentos no livro de pontos: a ativação não roda",
            "code": "LEVEL_LEDGER_NOT_EMPTY",
        },
    )
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM level_openings")) == 0
        assert await conn.scalar(text("SELECT count(*) FROM level_opening_records")) == 0
    assert (await _get(client, sup))["active"] is False
    await sql(engine, "TRUNCATE technician_level_entries")
    r = await client.post(url, json={"fingerprint": body["fingerprint"]}, headers=sup)
    assert r.status_code == 200, r.text
    r = await client.post(url, json={"fingerprint": body["fingerprint"]}, headers=sup)
    assert (r.status_code, r.json()) == (
        409,
        {"detail": "O elo por pontos já está ativo", "code": "LEVEL_ALREADY_ACTIVE"},
    )
    r = await review(client, sup, [uuid.uuid4()], "exclude", expect=422)
    assert r.json() == {
        "detail": "A abertura já foi registrada: não muda mais aqui",
        "code": "LEVEL_OPENING_CLOSED",
    }


@requires_db
async def test_activation_records_everything(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ativação: uma abertura por técnico com os campos do lançamento, o registro (as regras, os
    totais e a lista da impressão) e um registro por recebido, em mais de um comando com o bloco
    reduzido; a resposta ativa; numa sessão nova, o documento com `activated_at` = o do registro =
    o corte, quem ativou, a versão + 1 e a linha "activate" com a nota. A abertura de quem chega
    depois e o estorno de uma abertura não mudam o que a página ativa mostra."""
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)
    monkeypatch.setattr(level_opening, "INSERT_CHUNK", 2)
    sup = world.supervisor.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    gama = (await make_technician(engine, "Tecnico Gama")).user.id
    rules = await approve_rules(client, world)
    async with _maker(engine)() as db:
        one = await new_ticket(db, world)
        await done(db, one, alfa, hours=6)
        await done(db, one, beta, seq=2, hours=5)
        await done(db, one, beta, seq=3, hours=4)
        await done(db, await new_ticket(db, world), alfa, hours=3)
        excluded = await done(db, await new_ticket(db, world), world.analyst.user.id, hours=2)
        await db.commit()
    await review(client, sup, [excluded.id], "exclude")
    before = await opening(client, sup)
    sums_hold(before)

    with statements(engine) as seen:
        r = await client.post(
            f"{API}/level-opening/activate",
            json={"fingerprint": before["fingerprint"]},
            headers=sup,
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["active"] is True
    assert body["activated_by"] == {"id": str(world.supervisor.user.id), "name": "Super"}
    assert body["preparation"] == {"pending": 0, "total": 0, "failed": 0, "failed_tickets": []}
    for key in (
        "technicians",
        "totals",
        "reconciliation",
        "context",
        "fingerprint",
        "repeated_names",
    ):
        assert body[key] == before[key], key
    assert body["rules"] == {**before["rules"], "approved": True}
    ledger_inserts = [s for s in seen if s.startswith("INSERT INTO technician_level_entries")]
    record_inserts = [s for s in seen if s.startswith("INSERT INTO level_opening_records")]
    assert len(ledger_inserts) >= 2 and len(record_inserts) >= 2

    counted = {alfa: 2, beta: 1, gama: 0}
    for technician_id, count in counted.items():
        [entry] = await entries(engine, technician_id)
        assert (entry["seq"], entry["kind"], entry["generation"]) == (1, "opening", 0)
        assert entry["occurrence"] == f"opening:{technician_id}"
        assert (entry["points"], entry["rule_points"]) == (200, None)
        assert (entry["balance_before"], entry["balance_after"]) == (0, 200)
        assert (entry["tier_before"], entry["tier_after"]) == (None, "bronze")
        assert entry["opening_count"] == count
        noun = "atendimento concluído" if count == 1 else "atendimentos concluídos"
        assert entry["reason"] == f"Abertura: {count} {noun}"
        assert entry["created_by_id"] == world.supervisor.user.id
        assert (entry["ticket_id"], entry["activity_id"], entry["reverses_id"]) == (
            None,
            None,
            None,
        )
    assert await entries(engine, world.analyst.user.id) == []

    async with engine.connect() as conn:
        stored = (await conn.execute(text("SELECT * FROM level_openings"))).mappings().one()
        doc = await conn.scalar(text("SELECT value FROM system_settings WHERE key = 'level.rules'"))
        history = (
            await conn.execute(
                text(
                    "SELECT action, note, changes FROM level_rule_changes ORDER BY created_at DESC"
                )
            )
        ).first()
    assert stored["activated_at"] == stored["cutoff_at"]
    assert datetime.fromisoformat(doc["activated_at"]) == stored["activated_at"]
    assert datetime.fromisoformat(body["cutoff"]) == stored["cutoff_at"]
    assert doc["activated_by"] == {"id": str(world.supervisor.user.id), "name": "Super"}
    assert doc["version"] == rules["version"] + 1
    assert stored["fingerprint"] == before["fingerprint"]
    assert {(t["technician_id"], t["counted"], t["tier"]) for t in stored["technicians"]} == {
        (t["technician"]["id"], t["counted"], t["tier"]) for t in before["technicians"]
    }
    assert stored["rules"]["count_bands"]["text"].startswith("Bronze 0 a 50")
    assert tuple(history) == (
        "activate",
        "Abertura de 3 técnicos: Bronze 3 · Prata 0 · Ouro 0 · Diamante 0",
        [],
    )
    records_rows = await frozen(engine)
    assert len(records_rows) == before["reconciliation"]["received"] == 5
    assert records_rows[excluded.id]["status"] == "excluded"
    assert {row["status"] for row in records_rows.values()} == {"counted", "pending", "excluded"}
    rules_now = await _get(client, sup)
    assert rules_now["active"] is True
    assert rules_now["activated_by"] == {"id": str(world.supervisor.user.id), "name": "Super"}
    r = await client.get(f"{API}/level-rules/history", headers=sup)
    assert r.json()[0]["action"] == "activate" and r.json()[0]["changes"] == []

    # A abertura de quem chega depois e o estorno de uma abertura não mudam a página ativa.
    delta = await make_technician(engine, "Tecnico Delta")
    await resolve(client, delta, await in_progress(client, world, delta))
    async with _maker(engine)() as db:
        actor = await db.get(User, world.supervisor.user.id)
        assert actor is not None
        [entry] = await entries(engine, gama)
        await level_ledger.reverse(db, entry["id"], reason=REASON, actor=actor)
        await db.commit()
    after = await opening(client, sup)
    assert after == body
    assert kinds_of(await entries(engine, delta.user.id)) == ["opening", "completion"]


def kinds_of(rows: list[dict[str, Any]]) -> list[str]:
    return [row["kind"] for row in rows]


# ------------------------------------------------------------------ concorrência


@requires_db
async def test_completion_waits_for_the_activation_and_gains(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """(a) A 2ª conexão segura a trava exclusiva das regras, grava `activated_at` e faz commit: a
    conclusão esperou (pg_locks), leu o elo ativo e ganhou, fora do registro."""
    alfa = world.tech
    await approve_rules(client, world)
    t = await in_progress(client, world, alfa)
    async with engine.connect() as holder:
        await holder.execute(text(LOCK_RULES))
        task = asyncio.create_task(resolve_raw(client, alfa, t))
        await asyncio.wait_for(waiting(engine), 10)
        assert not task.done()
        await activate_doc(holder, world)
        await holder.commit()
    r = await asyncio.wait_for(task, 10)
    assert r.status_code == 200, r.text
    rows = await entries(engine, alfa.user.id)
    assert [(e["kind"], e["opening_count"]) for e in rows] == [("opening", 0), ("completion", None)]
    assert await frozen(engine) == {}


@requires_db
async def test_activation_waits_for_the_completion_and_counts_it(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(b) A 2ª conexão conclui (com a linha da OS e a compartilhada das regras) e faz commit: a
    ativação esperou (pg_locks) e conta a atividade, sem lançamento de conclusão."""
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)
    alfa = world.tech
    sup = world.supervisor.headers
    await approve_rules(client, world)
    t = await in_progress(client, world, alfa)
    seen = await opening(client, sup)
    async with _maker(engine)() as db:
        ticket = await tickets_svc.get_ticket(db, uuid.UUID(t["id"]))
        actor = await db.get(User, alfa.user.id)
        assert actor is not None
        body = TicketTransition(
            to_status="resolved", expected_version=ticket.version, resolution_notes=NOTES
        )
        await tickets_svc.transition_ticket(db, ticket, body, actor)
        task = asyncio.create_task(
            client.post(
                f"{API}/level-opening/activate",
                json={"fingerprint": seen["fingerprint"]},
                headers=sup,
            )
        )
        await asyncio.wait_for(waiting(engine), 10)
        assert not task.done()
        await db.commit()
    r = await asyncio.wait_for(task, 10)
    assert r.status_code == 200, r.text
    [act] = await activities(engine, t["id"])
    row = (await frozen(engine))[act["id"]]
    assert (row["status"], row["credited_id"]) == ("counted", alfa.user.id)
    assert [(e["kind"], e["opening_count"]) for e in await entries(engine, alfa.user.id)] == [
        ("opening", 1)
    ]


@requires_db
async def test_completion_during_the_activation_counts_or_gains(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(c) OS com a atividade concluída no registro; a ativação parada depois da trava exclusiva;
    Tecnico Alfa conclui a mesma OS (a nova visita): nenhum impasse, e cada atividade conta ou
    ganha, nunca as duas nem nenhuma."""
    monkeypatch.setattr(settings, "LEVEL_ACTIVATION_ENABLED", True)
    alfa = world.tech
    sup = world.supervisor.headers
    await approve_rules(client, world)
    t = await resolve(client, alfa, await in_progress(client, world, alfa))
    t = await transition(client, world.analyst.headers, t, "reopened", note="Voltou a falhar")
    t = await transition(client, alfa.headers, t, "en_route")
    t = await transition(client, alfa.headers, t, "in_progress")
    seen = await opening(client, sup)
    reached, go = asyncio.Event(), asyncio.Event()
    original = level_opening.simulate

    async def paused(*args: Any, **kwargs: Any) -> level_opening.Simulation:
        reached.set()
        await go.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(level_opening, "simulate", paused)
    activation = asyncio.create_task(
        client.post(
            f"{API}/level-opening/activate", json={"fingerprint": seen["fingerprint"]}, headers=sup
        )
    )
    await asyncio.wait_for(reached.wait(), 10)
    completion = asyncio.create_task(resolve_raw(client, alfa, t))
    await asyncio.wait_for(waiting(engine), 10)
    assert not completion.done()
    go.set()
    r = await asyncio.wait_for(activation, 10)
    assert r.status_code == 200, r.text
    r = await asyncio.wait_for(completion, 10)
    assert r.status_code == 200, r.text
    first, second = await activities(engine, t["id"])
    assert (first["result"], second["result"]) == ("completed", "completed")
    recorded = set(await frozen(engine))
    gained = {
        e["activity_id"] for e in await entries(engine, alfa.user.id) if e["kind"] == "completion"
    }
    assert first["id"] in recorded and first["id"] not in gained
    assert second["id"] in gained and second["id"] not in recorded


@requires_db
async def test_review_that_waited_for_the_activation_is_refused(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """(d) A revisão que esperou a ativação (2ª conexão com a trava exclusiva, grava `activated_at`
    e faz commit) dá 422 LEVEL_OPENING_CLOSED e nada é gravado."""
    sup = world.supervisor.headers
    await approve_rules(client, world)
    async with _maker(engine)() as db:
        activity = await done(db, await new_ticket(db, world), world.tech.user.id)
        await db.commit()
    body = {
        "activity_ids": [str(activity.id)],
        "decision": "exclude",
        "reason": REASON,
        "seen": {str(activity.id): None},
    }
    async with engine.connect() as holder:
        await holder.execute(text(LOCK_RULES))
        task = asyncio.create_task(
            client.post(f"{API}/level-opening/reviews", json=body, headers=sup)
        )
        await asyncio.wait_for(waiting(engine), 10)
        assert not task.done()
        await activate_doc(holder, world)
        await holder.commit()
    r = await asyncio.wait_for(task, 10)
    assert (r.status_code, r.json()["code"]) == (422, "LEVEL_OPENING_CLOSED")
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM level_opening_reviews")) == 0


# ------------------------------------------------------------------ puras


def test_classify_and_settle_without_database() -> None:
    """A classificação e a situação final, sem banco."""
    from app.core.enums import UserRole

    ticket, other = uuid.uuid4(), uuid.uuid4()
    alfa = uuid.uuid4()
    at = datetime.now(UTC)

    def row(technician: uuid.UUID | None, **extra: Any) -> level_opening.Completed:
        values: dict[str, Any] = {
            "activity_id": uuid.uuid4(),
            "ticket_id": ticket,
            "number": 123,
            "seq": 1,
            "technician_id": technician,
            "technician_name": None,
            "technician_role": UserRole.TECHNICIAN if technician else None,
            "source": ActivitySource.NATIVE,
            "arrived_at": at,
            "finished_at": at,
            "ticket_status": TicketStatus.CLOSED,
            **extra,
        }
        return level_opening.Completed(**values)

    rows = [
        row(alfa, arrived_at=None),
        row(alfa),
        row(alfa),
        row(alfa, ticket_id=other),
        row(None),
        row(alfa, technician_role=UserRole.ANALYST),
        row(alfa, ticket_status=TicketStatus.CANCELLED),
        row(alfa, source=ActivitySource.FIELDCONTROL, arrived_at=None, ticket_id=uuid.uuid4()),
    ]
    assert level_opening.classify(rows) == [
        X.NO_ARRIVAL,
        None,
        X.DUPLICATE,
        None,
        X.NO_TECHNICIAN,
        X.NOT_TECHNICIAN,
        X.CANCELLED_TICKET,
        None,
    ]
    assert level_opening.settle(None, alfa, None, {alfa}) == (ST.COUNTED, alfa, False)
    assert level_opening.settle(X.DUPLICATE, alfa, None, {alfa}) == (ST.PENDING, None, False)
    assert level_opening.fingerprint(
        {"count_bands": {"silver": 51}, "points_bands": {"bronze": 100}, "opening_bonus": 100},
        [],
    ) == level_opening.fingerprint(
        {"opening_bonus": 100, "points_bands": {"bronze": 100}, "count_bands": {"silver": 51}},
        [],
    )
    assert level_opening.activation_note([]) == (
        "Abertura de 0 técnicos: Bronze 0 · Prata 0 · Ouro 0 · Diamante 0"
    )
    assert LevelTier.BRONZE in level_rules.TIERS
