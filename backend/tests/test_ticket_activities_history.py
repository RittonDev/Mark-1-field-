"""Atividades montadas pelo histórico (Elo por pontos, Etapa 2): o Field Control pelo importador de
verdade (o gabarito sai do JSON do export sintético), as nativas montadas de novo e comparadas com o
que os ganchos gravaram, a OS do Field Control com eventos nativos ("Corrigir horários" antes da
montagem inclusive) e com eventos no futuro, a montagem antes da operação (o mesmo resultado do lote
seguido da operação, em todo caminho de escrita), os blocos, o job, a concorrência, as falhas e a
montagem pura (sem banco). Dados fictícios.
"""

import asyncio
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import settings
from app.core.enums import (
    ActivityResult,
    ActivitySource,
    ArrivalSource,
    TicketEventType,
    TicketStatus,
    UserRole,
)
from app.core.security import create_access_token
from app.db.base import utcnow
from app.main import _JOBS
from app.models import User
from app.schemas.sync import SyncOperationIn
from app.schemas.ticket import (
    CommentCreate,
    TicketTimesIn,
    TicketTransition,
    TicketUnproductive,
    TicketUpdate,
)
from app.services import offers as offers_svc
from app.services import portal as portal_svc
from app.services import sync as sync_svc
from app.services import ticket_activities
from app.services import ticket_activities_history as history
from app.services import tickets as tickets_svc
from app.services.ticket_activities_history import Event, Person, Source, TicketState, Worklog
from tests.conftest import World, requires_db
from tests.test_api import create, transition
from tests.test_b1_sync import op, push
from tests.test_fieldcontrol_import import (  # noqa: F401 (export: fixture do export sintético)
    _emp,
    _order,
    _run,
    _write,
    export,
)
from tests.test_offers import make_technician, open_offer, send
from tests.test_ticket_activities import (
    _maker,
    _mark,
    _mark_row,
    _waiting,
    assign,
    get,
    invariant,
    opened_hours_ago,
    patch,
    reason,
    rows,
    shift_back,
    sql,
    unproductive,
)

API = settings.API_PREFIX
R = ActivityResult
S = TicketStatus
K = TicketEventType
C, U, X, OP, F = "completed", "unproductive", "cancelled", "open", "unfinished"
DAY = "2026-10-05"
DROP = {"id", "created_at", "updated_at"}


def _iso(hhmm: str, day: str = DAY) -> str:
    return f"{day}T{hhmm}:00Z"


def _at(hhmm: str, day: str = DAY) -> datetime:
    return datetime.fromisoformat(_iso(hhmm, day))


def _later(**delta: float) -> str:
    return (datetime.now(UTC).replace(microsecond=0) + timedelta(**delta)).isoformat()


def _strip(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k not in DROP} for row in found]


# ------------------------------------------------------------------ Field Control: o export


def _task(
    tid: str,
    status: str,
    emp: int | None,
    created: str,
    *,
    started: str | None = None,
    completed: str | None = None,
    scheduled: str | None = None,
    day: str = DAY,
    scheduling: dict | None = None,
) -> dict:
    """Uma task do Field Control com id e colaborador (`_emp`)."""
    return {
        "id": tid,
        "status": status,
        "position": 0,
        "createdAt": _iso(created, day),
        "startedAt": _iso(started, day) if started else None,
        "completedAt": _iso(completed, day) if completed else None,
        "statusDescription": None,
        "employee": _emp(emp) if emp is not None else None,
        "duration": 60,
        "scheduling": scheduling
        if scheduling is not None
        else ({"date": scheduled, "time": "10:00:00"} if scheduled else {}),
        "totalPausedDuration": 0,
    }


def _fc(ident: int, *tasks: dict, created: str = "08:00", day: str = DAY, **extra: Any) -> dict:
    return _order(
        f"o-{ident}",
        str(ident),
        createdAt=_iso(created, day),
        updatedAt=_iso("16:00", day),
        tasks=list(tasks),
        **extra,
    )


# Os casos do gabarito (contrato da Etapa 2, §11). _emp(1) = Técnico Um ("Alfa"), _emp(3) = Técnico
# Três ("Beta"), _emp(2) = o colaborador com o e-mail da Ana Gestora (escritório), _emp(9) = fora do
# export.
ORDERS = [
    _fc(101, _task("t101", "done", 1, "09:00", started="10:00", completed="11:00")),
    _fc(102, _task("t102", "done", 1, "09:00", completed="11:00")),
    _fc(103, _task("t103", "done", 1, "09:00", started="11:00", completed="11:00")),
    _fc(
        104,
        _task("t104", "reported", 1, "09:00", started="10:00", completed="10:30", scheduled=DAY),
    ),
    _fc(105, _task("t105", "reported", 1, "09:00", completed="10:30")),
    _fc(
        106,
        _task("t106a", "done", 1, "09:00", started="13:00", completed="15:00"),
        _task("t106b", "canceled", 3, "11:00", completed="12:00"),
    ),
    _fc(
        107,
        _task("t107a", "canceled", 1, "09:00"),
        _task("t107b", "done", 1, "10:00", started="10:30", completed="11:00"),
    ),
    _fc(
        108,
        _task("t108a", "canceled", 1, "08:00", completed="10:00"),
        _task("t108b", "scheduled", 3, "09:00", scheduled="2026-11-20"),
    ),
    _fc(
        109,
        _task("t109b", "scheduled", 3, "08:00", scheduled="2026-11-21"),
        _task("t109a", "canceled", 1, "09:00", completed="10:00"),
    ),
    _fc(110, _task("t110", "pending", 1, "09:00")),
    _fc(111, _task("t111", "on-route", 1, "09:00")),
    _fc(112, _task("t112", "in-progress", 1, "09:00", started="10:00")),
    _fc(113, _task("t113", "done", None, "09:00", started="10:00", completed="11:00")),
    _fc(
        114,
        _task("t114a", "done", 1, "08:00", started="09:00", completed="10:00"),
        _task("t114b", "done", 1, "10:30", started="11:00", completed="12:00"),
    ),
    _fc(
        115,
        _task("t115a", "done", 1, "09:00", started="10:00", completed="11:30"),
        _task("t115b", "done", 1, "09:30", started="11:00", completed="12:00"),
    ),
    _fc(
        116,
        _task("t116a", "done", 1, "09:00", started="10:00", completed="13:00"),
        _task("t116b", "done", 1, "09:30", started="11:00", completed="12:00"),
    ),
    _fc(
        117,
        _task("t117a", "done", 1, "09:00", started="10:00", completed="11:30"),
        _task("t117b", "done", 3, "09:30", started="11:00", completed="12:00"),
    ),
    _fc(
        118,
        _task("t118b", "done", 1, "08:30", completed="11:00"),
        _task("t118a", "in-progress", 1, "09:00", started="10:00"),
    ),
    _fc(
        119,
        _task("t119a", "done", 1, "09:00", started="10:00", completed="15:00"),
        _task("t119b", "reported", 1, "09:30", completed="11:00"),
    ),
    _fc(
        120,
        _task("t120", "done", 1, "09:00", started="10:00", completed="11:00"),
        status="canceled",
    ),
    _fc(121, _task("t121", "done", 2, "09:00", started="10:00", completed="11:00")),
    _fc(
        122,
        _task(
            "t122",
            "pending",
            1,
            "10:00",
            day="2026-01-10",
            scheduling={"date": "2026-01-15", "time": None},
        ),
        created="09:00",
        day="2026-01-10",
    ),
    _fc(123, _task("t123", "done", 1, "09:00", started="10:00", completed="11:00")),
    _fc(124, _task("t124", "done", 1, "09:00", started="10:00", completed="11:00")),
    # A cancelada no instante da criação de outra task (a âncora separada vai para a concluída
    # dela): a task sem colaborador (sem âncora própria) cancelada sem completedAt, criada junto
    # com a de Alfa; a de Alfa cancelada às 10:00 e a de Beta criada às 10:00 em ponto.
    _fc(
        125,
        _task("t125x", "canceled", None, "09:00"),
        _task("t125b", "done", 1, "09:00", started="10:00", completed="11:00"),
    ),
    _fc(
        126,
        _task("t126a", "canceled", 1, "09:00", completed="10:00"),
        _task("t126b", "done", 3, "10:00", started="10:30", completed="11:00"),
    ),
    _fc(
        127,
        _task("t127a", "pending", 3, "08:30"),
        _task("t127b", "reported", 1, "09:00", started="10:00", completed="10:30"),
    ),
    _fc(128, _task("t128", "pending", 9, "09:00")),
    # A 125 depois de uma concluída de Alfa: a 1ª task dele já foi da concluída anterior.
    _fc(
        129,
        _task("t129a", "done", 1, "08:00", started="08:30", completed="09:00"),
        _task("t129x", "canceled", None, "09:30"),
        _task("t129b", "done", 1, "09:30", started="10:00", completed="11:00"),
    ),
]
# Tasks sobrepostas do mesmo técnico: a âncora (external_ref) é ambígua; compara o conjunto.
AMBIGUOUS = {115, 116, 119}


def _expected(u: dict[str, uuid.UUID]) -> dict[int, list[tuple[Any, ...]]]:
    """Por OS, em ordem de seq: (técnico, resultado, chegada, fim, task, abertura, só o nome)."""
    a, b, ana = u["1"], u["3"], u["2"]
    return {
        101: [(a, C, _at("10:00"), _at("11:00"), "t101", _at("09:00"), None)],
        102: [(a, C, None, _at("11:00"), "t102", _at("09:00"), None)],
        103: [(a, C, _at("11:00"), _at("11:00"), "t103", _at("09:00"), None)],
        104: [
            (a, U, _at("10:00"), _at("10:30"), "t104", _at("09:00"), None),
            (a, OP, None, None, None, _at("10:30"), None),
        ],
        105: [
            (a, U, None, _at("10:30"), "t105", _at("09:00"), None),
            (a, OP, None, None, None, _at("10:30"), None),
        ],
        106: [
            (a, C, _at("13:00"), _at("15:00"), "t106a", _at("09:00"), None),
            (b, X, None, _at("12:00"), "t106b", _at("11:00"), None),
        ],
        107: [
            (a, X, None, _at("09:00"), "t107a", _at("09:00"), None),
            (a, C, _at("10:30"), _at("11:00"), "t107b", _at("10:00"), None),
        ],
        108: [
            (a, X, None, _at("10:00"), "t108a", _at("08:00"), None),
            (b, OP, None, None, "t108b", _at("09:00"), None),
        ],
        109: [
            (b, OP, None, None, "t109b", _at("08:00"), None),
            (a, X, None, _at("10:00"), "t109a", _at("09:00"), None),
        ],
        110: [(a, OP, None, None, "t110", _at("09:00"), None)],
        111: [(a, OP, None, None, "t111", _at("09:00"), None)],
        112: [(a, OP, _at("10:00"), None, "t112", _at("09:00"), None)],
        113: [(None, C, _at("10:00"), _at("11:00"), None, _at("10:00"), None)],
        114: [
            (a, C, _at("09:00"), _at("10:00"), "t114a", _at("08:00"), None),
            (a, C, _at("11:00"), _at("12:00"), "t114b", _at("10:30"), None),
        ],
        117: [
            (a, C, _at("10:00"), _at("11:30"), "t117a", _at("09:00"), None),
            (b, C, _at("11:00"), _at("12:00"), "t117b", _at("09:30"), None),
        ],
        118: [
            (a, C, None, _at("11:00"), "t118b", _at("08:30"), None),
            (a, OP, _at("10:00"), None, "t118a", _at("09:00"), None),
        ],
        120: [(a, C, _at("10:00"), _at("11:00"), "t120", _at("09:00"), None)],
        121: [(ana, C, _at("10:00"), _at("11:00"), "t121", _at("09:00"), None)],
        122: [
            (
                a,
                F,
                None,
                _at("11:00", "2026-01-15"),
                "t122",
                _at("10:00", "2026-01-10"),
                None,
            )
        ],
        123: [(a, C, _at("10:00"), _at("11:00"), "t123", _at("09:00"), None)],
        124: [
            (None, F, None, _at("11:00"), "t124", _at("09:00"), "Outro Nome"),
            (a, C, _at("10:00"), _at("11:00"), None, _at("10:00"), None),
        ],
        125: [
            (None, X, None, _at("09:00"), None, _at("09:00"), None),
            (a, C, _at("10:00"), _at("11:00"), "t125b", _at("09:00"), None),
        ],
        126: [
            (a, X, None, _at("10:00"), "t126a", _at("09:00"), None),
            (b, C, _at("10:30"), _at("11:00"), "t126b", _at("10:00"), None),
        ],
        127: [
            (b, F, None, _at("09:00"), "t127a", _at("08:30"), None),
            (a, U, _at("10:00"), _at("10:30"), "t127b", _at("09:00"), None),
            (a, OP, None, None, None, _at("10:30"), None),
        ],
        128: [(None, F, None, _at("09:00"), "t128", _at("09:00"), "Técnico 9")],
        129: [
            (a, C, _at("08:30"), _at("09:00"), "t129a", _at("08:00"), None),
            (None, X, None, _at("09:30"), None, _at("09:30"), None),
            (a, C, _at("10:00"), _at("11:00"), "t129b", _at("09:30"), None),
        ],
    }


def _ambiguous(u: dict[str, uuid.UUID]) -> dict[int, tuple[Counter, dict[Any, set]]]:
    """As sobrepostas do mesmo técnico: o multiconjunto (técnico, resultado, chegada, fim) e o
    conjunto de tasks por técnico."""
    a = u["1"]
    return {
        115: (
            Counter({(a, C, _at("10:00"), _at("11:30")): 1, (a, C, _at("11:00"), _at("12:00")): 1}),
            {a: {"t115a", "t115b"}},
        ),
        116: (
            Counter({(a, C, _at("10:00"), _at("13:00")): 1, (a, C, _at("11:00"), _at("12:00")): 1}),
            {a: {"t116a", "t116b"}},
        ),
        119: (
            Counter(
                {
                    (a, C, _at("10:00"), _at("15:00")): 1,
                    (a, U, None, _at("11:00")): 1,
                    (a, OP, None, None): 1,
                }
            ),
            {a: {"t119a", "t119b", None}},
        ),
    }


def _from_json(task: dict, u: dict[str, uuid.UUID]) -> tuple[Any, ...] | None:
    """O gabarito tirado do JSON (só os desfechos): técnico = o usuário de legacy_refs do
    colaborador; chegada = startedAt; fim = completedAt|startedAt|createdAt (canceled:
    completedAt|createdAt)."""
    emp = task.get("employee") or {}
    tech = u.get(str(emp.get("id"))) if emp else None

    def ts(key: str) -> datetime | None:
        value = task.get(key)
        return datetime.fromisoformat(value) if value else None

    status = task["status"]
    if status == "done":
        return (tech, C, ts("startedAt"), ts("completedAt") or ts("startedAt") or ts("createdAt"))
    if status == "reported":
        return (tech, U, ts("startedAt"), ts("completedAt") or ts("startedAt") or ts("createdAt"))
    if status == "canceled":
        return (tech, X, None, ts("completedAt") or ts("createdAt"))
    return None


async def _users(engine: AsyncEngine) -> dict[str, uuid.UUID]:
    async with engine.connect() as conn:
        found = await conn.execute(
            text("SELECT external_id, internal_id FROM legacy_refs WHERE kind = 'user'")
        )
        return {str(e): i for e, i in found.all()}


async def _ticket_id(engine: AsyncEngine, number: int) -> uuid.UUID:
    async with engine.connect() as conn:
        found = await conn.scalar(text("SELECT id FROM tickets WHERE number = :n"), {"n": number})
    assert found is not None, number
    return found


async def _counts(engine: AsyncEngine) -> tuple[int, int, int]:
    async with _maker(engine)() as db:
        return await history.counts(db)


async def _build_all(engine: AsyncEngine, *, size: int = 4) -> int:
    built = await history.prepare_batch(_maker(engine), size=size, budget_s=120)
    assert (await _counts(engine))[0] == 0
    return built


def _tuple(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row["technician_id"],
        row["result"],
        row["arrived_at"],
        row["finished_at"],
        row["external_ref"],
        row["opened_at"],
        row["technician_name"],
    )


@requires_db
async def test_fieldcontrol_history_matches_the_export(
    client: AsyncClient,
    world: World,
    engine: AsyncEngine,
    export: Path,  # noqa: F811
) -> None:
    """O importador de verdade marca cada OS que cria; o lote monta todas, e cada OS fica com as
    atividades do JSON: os desfechos (técnico, resultado, chegada e fim) de cada task e, pela
    situação da OS, a aberta ou as sem desfecho; a 2ª importação não marca nada, e a ordem nova só
    ela. Depois, "Corrigir horários" acha a atividade certa e atribuir a OS sem técnico abre a de
    quem entrou."""
    _write(export, "ordens_de_servico.json", ORDERS)
    report = await _run(engine, export, wipe=True)
    assert report.counts["tickets"]["activities_marked"] == len(ORDERS)
    assert await _counts(engine) == (len(ORDERS), 0, len(ORDERS))
    u = await _users(engine)
    alfa = u["1"]
    # "Só o nome": a atribuição sem o id (como antes da migração e4b6d8f0a2c3); na 123 o nome é o
    # do técnico (casa pelo nome), na 124 é outro (não casa).
    await sql(
        engine,
        "UPDATE ticket_events e SET data = e.data - 'technician_id' FROM tickets t"
        " WHERE t.id = e.ticket_id AND t.number IN (123, 124) AND e.event_type = 'assigned'",
    )
    await sql(
        engine,
        "UPDATE ticket_events e SET to_value = 'Outro Nome' FROM tickets t"
        " WHERE t.id = e.ticket_id AND t.number = 124 AND e.event_type = 'assigned'",
    )
    await sql(engine, "UPDATE users SET name = 'Técnico 1' WHERE id = :u", u=alfa)

    assert await _build_all(engine, size=4) == len(ORDERS)
    assert await _counts(engine) == (0, 0, len(ORDERS))
    async with engine.connect() as conn:
        broken = await conn.scalar(
            text(
                "SELECT count(*) FROM ticket_activities WHERE (result = 'open') <> (finished_at"
                " IS NULL) OR (arrived_at IS NULL) <> (arrival_source IS NULL)"
                " OR source <> 'fieldcontrol' OR scheduled_start IS NOT NULL"
                " OR helper_ids <> '{}'"
            )
        )
    assert broken == 0

    expected, ambiguous = _expected(u), _ambiguous(u)
    for order in ORDERS:
        number = int(order["identifier"])
        tid = await _ticket_id(engine, number)
        found = await rows(engine, tid)
        assert [r["seq"] for r in found] == list(range(1, len(found) + 1)), number
        # Gabarito do JSON: cada task com desfecho é uma atividade com o técnico, a chegada e o fim.
        terminals = Counter(
            t for t in (_from_json(task, u) for task in order["tasks"]) if t is not None
        )
        done = Counter(
            (r["technician_id"], r["result"], r["arrived_at"], r["finished_at"])
            for r in found
            if r["result"] in (C, U, X)
        )
        assert done == terminals, number
        for r in found:
            source = r["arrival_source"]
            assert source == (ArrivalSource.FIELDCONTROL.value if r["arrived_at"] else None)
        if number in AMBIGUOUS:
            outcomes, refs = ambiguous[number]
            got = Counter(
                (r["technician_id"], r["result"], r["arrived_at"], r["finished_at"]) for r in found
            )
            assert got == outcomes, number
            by_tech: dict[Any, set] = {}
            for r in found:
                by_tech.setdefault(r["technician_id"], set()).add(r["external_ref"])
            assert by_tech == refs, number
        else:
            assert [_tuple(r) for r in found] == expected[number], number
        await invariant(engine, tid)

    # A 2ª importação do mesmo export não marca nada; com uma ordem nova, só ela.
    again = await _run(engine, export, wipe=False)
    assert again.counts["tickets"]["activities_marked"] == 0
    assert await _counts(engine) == (0, 0, len(ORDERS))
    _write(
        export, "ordens_de_servico.json", [*ORDERS, _fc(140, _task("t140", "pending", 1, "09:00"))]
    )
    more = await _run(engine, export, wipe=False)
    assert more.counts["tickets"]["activities_marked"] == 1
    assert await _counts(engine) == (1, 0, len(ORDERS) + 1)
    async with _maker(engine)() as db:
        assert await history.mark_state(db, await _ticket_id(engine, 140)) == "pending"

    # "Corrigir horários" depois: a chegada da OS de uma visita e a conclusão da última de duas.
    admin = world.admin.headers
    for number, body in (
        (101, {"arrived_at": _iso("10:10")}),
        (114, {"resolved_at": _iso("11:55")}),
    ):
        tid = await _ticket_id(engine, number)
        detail = (await client.get(f"{API}/tickets/{tid}", headers=admin)).json()
        r = await client.put(
            f"{API}/tickets/{tid}/times",
            json={"reason": "Ajuste do horário", "expected_version": detail["version"], **body},
            headers=admin,
        )
        assert r.status_code == 200, r.text
    [one] = await rows(engine, await _ticket_id(engine, 101))
    assert one["arrived_at"] == _at("10:10") and one["arrival_source"] == "fieldcontrol"
    assert one["times_corrected"] == {
        "arrival": [_at("10:00").isoformat(), _at("10:10").isoformat()]
    }
    first, second = await rows(engine, await _ticket_id(engine, 114))
    assert first["finished_at"] == _at("10:00") and first["times_corrected"] is None
    assert second["finished_at"] == _at("11:55")
    assert second["times_corrected"] == {
        "finished": [_at("12:00").isoformat(), _at("11:55").isoformat()]
    }

    # OS-000128 sem técnico: atribuir abre a atividade de quem entrou (nativa).
    tid = await _ticket_id(engine, 128)
    detail = (await client.get(f"{API}/tickets/{tid}", headers=admin)).json()
    r = await client.post(
        f"{API}/tickets/{tid}/assign",
        json={"assignee_id": str(alfa), "expected_version": detail["version"]},
        headers=admin,
    )
    assert r.status_code == 200, r.text
    old, new = await rows(engine, tid)
    assert (old["result"], old["technician_name"]) == (F, "Técnico 9")
    assert (new["technician_id"], new["result"], new["source"]) == (alfa, OP, "native")
    await invariant(engine, tid)


# ------------------------------------------------------------------ montagem antes da operação


def _tech(user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(str(user_id), 'technician')}"}


async def _detail(client: AsyncClient, world: World, tid: uuid.UUID) -> dict:
    r = await client.get(f"{API}/tickets/{tid}", headers=world.admin.headers)
    assert r.status_code == 200, r.text
    return r.json()


@requires_db
async def test_fieldcontrol_marked_then_operation(
    client: AsyncClient,
    world: World,
    engine: AsyncEngine,
    export: Path,  # noqa: F811
) -> None:
    """OS do Field Control marcadas: a 1ª operação monta antes. Em atendimento e concluída pelo app:
    a atividade do Field Control fica concluída com a chegada dele (sem sem-desfecho nem nativa sem
    chegada). Fechada com âncora sem desfecho e reaberta: a âncora fica sem desfecho e o retorno é
    uma atividade nova. Trocar o técnico: a do antigo fica "Técnico trocado" e abre a do novo."""
    orders = [
        _fc(301, _task("t301", "in-progress", 1, "09:00", started="10:00")),
        _fc(
            302,
            _task("t302a", "in-progress", 3, "09:00", started="10:00"),
            _task("t302b", "done", 1, "10:30", started="10:45", completed="11:00"),
        ),
        _fc(303, _task("t303", "pending", 1, "09:00")),
    ]
    _write(export, "ordens_de_servico.json", orders)
    await _run(engine, export, wipe=True)
    u = await _users(engine)
    alfa, beta = u["1"], u["3"]
    admin = world.admin.headers

    tid = await _ticket_id(engine, 301)
    res = await push(
        client,
        _tech(alfa),
        op(str(tid), "transition", {"to_status": "resolved", "resolution_notes": "Feito"}),
    )
    assert res["results"][0]["status"] == "applied", res
    [a] = await rows(engine, tid)
    assert (a["result"], a["source"], a["external_ref"]) == (C, "fieldcontrol", "t301")
    assert (a["arrived_at"], a["arrival_source"]) == (_at("10:00"), "fieldcontrol")
    assert a["technician_id"] == alfa and a["finished_at"] > _at("11:00")
    assert await _mark_row(engine, tid) is None

    tid = await _ticket_id(engine, 302)
    t = await _detail(client, world, tid)
    t = await transition(client, admin, t, "reopened", note="Cliente pediu retorno")
    first, second, back = await rows(engine, tid)
    assert (first["technician_id"], first["result"], first["external_ref"]) == (beta, F, "t302a")
    assert (first["arrived_at"], first["finished_at"]) == (_at("10:00"), _at("10:30"))
    assert (second["technician_id"], second["result"]) == (alfa, C)
    assert second["arrived_at"] == _at("10:45")
    assert (back["technician_id"], back["result"], back["source"]) == (alfa, OP, "native")
    await invariant(engine, tid)

    gama = await make_technician(engine, "Tecnico Gama")
    tid = await _ticket_id(engine, 303)
    t = await _detail(client, world, tid)
    await assign(client, admin, t, gama.user.id)
    old, new = await rows(engine, tid)
    assert (old["technician_id"], old["result"], old["source"]) == (
        alfa,
        "reassigned",
        "fieldcontrol",
    )
    assert old["external_ref"] == "t303" and old["opened_at"] == _at("09:00")
    assert (new["technician_id"], new["result"], new["source"]) == (gama.user.id, OP, "native")
    await invariant(engine, tid)


@requires_db
async def test_fieldcontrol_with_native_events_before_the_mark(
    client: AsyncClient,
    world: World,
    engine: AsyncEngine,
    export: Path,  # noqa: F811
) -> None:
    """OS do Field Control reatribuída de Alfa para Beta e concluída pela API antes da marca: o
    Field Control monta com o estado de antes do 1º evento nativo e os nativos seguem na máquina:
    a de Alfa fica "Técnico trocado" e a de Beta concluída, com a chegada e o fim dos eventos."""
    _write(export, "ordens_de_servico.json", [_fc(304, _task("t304", "pending", 1, "09:00"))])
    await _run(engine, export, wipe=True)
    alfa = (await _users(engine))["1"]
    tid = await _ticket_id(engine, 304)
    await sql(engine, "DELETE FROM ticket_activity_backfill WHERE ticket_id = :t", t=tid)
    beta = await make_technician(engine, "Tecnico Beta")
    t = await _detail(client, world, tid)
    t = await assign(client, world.admin.headers, t, beta.user.id)
    for to in ("en_route", "in_progress"):
        t = await transition(client, beta.headers, t, to)
    t = await transition(client, beta.headers, t, "resolved", resolution_notes="Feito")
    async with engine.connect() as conn:
        moments = dict(
            (
                await conn.execute(
                    text(
                        "SELECT coalesce(to_value, '') || ':' || event_type, created_at"
                        " FROM ticket_events WHERE ticket_id = :t AND data->>'source' IS NULL"
                    ),
                    {"t": tid},
                )
            ).all()
        )
    swapped = moments[f"{beta.user.id}:assigned"]
    await sql(engine, "DELETE FROM ticket_activities WHERE ticket_id = :t", t=tid)
    await _mark(engine, tid)
    assert await _build_all(engine) == 1
    old, new = await rows(engine, tid)
    assert (old["technician_id"], old["result"], old["source"]) == (
        alfa,
        "reassigned",
        "fieldcontrol",
    )
    assert (old["external_ref"], old["opened_at"], old["finished_at"]) == (
        "t304",
        _at("09:00"),
        swapped,
    )
    assert (new["technician_id"], new["result"], new["source"]) == (beta.user.id, C, "native")
    assert new["opened_at"] == swapped
    assert new["en_route_at"] == moments["en_route:status_changed"]
    assert (new["arrived_at"], new["arrival_source"]) == (
        moments["in_progress:status_changed"],
        "app",
    )
    assert new["finished_at"] == moments["resolved:status_changed"]


async def _put_times(client: AsyncClient, world: World, tid: uuid.UUID, body: dict) -> None:
    """ "Corrigir horários" pela rota, com a versão de agora da OS."""
    detail = await _detail(client, world, tid)
    r = await client.put(
        f"{API}/tickets/{tid}/times",
        json={"reason": "Ajuste do horário", "expected_version": detail["version"], **body},
        headers=world.admin.headers,
    )
    assert r.status_code == 200, r.text


def _same_shape(found: list[dict[str, Any]], number: int) -> list[dict[str, Any]]:
    """As linhas de uma OS para comparar com as de outra OS do mesmo export: sem o id, a OS, os
    carimbos e a hora da correção, e com a task sem o número da OS."""
    out = []
    for row in _strip(found):
        kept = {k: v for k, v in row.items() if k not in ("ticket_id", "times_corrected_at")}
        if kept["external_ref"] is not None:
            kept["external_ref"] = kept["external_ref"].replace(str(number), "#")
        out.append(kept)
    return out


@requires_db
async def test_fieldcontrol_times_corrected_before_the_build(
    client: AsyncClient,
    world: World,
    engine: AsyncEngine,
    export: Path,  # noqa: F811
) -> None:
    """ "Corrigir horários" numa OS do Field Control antes da montagem (sem a marca, como antes da
    publicação, ou com a marca em falha): a montagem desfaz a correção também nos eventos do Field
    Control e o `times_corrected` aplica o par; cada OS fica igual à mesma correção feita depois do
    lote (o gancho): a chegada e a conclusão da concluída e a chegada da aberta."""
    orders = [
        *(
            _fc(n, _task(f"t{n}", "done", 1, "09:00", started="10:00", completed="11:00"))
            for n in (601, 602, 604, 611, 612, 614)
        ),
        *(_fc(n, _task(f"t{n}", "in-progress", 1, "09:00", started="10:00")) for n in (603, 613)),
    ]
    _write(export, "ordens_de_servico.json", orders)
    await _run(engine, export, wipe=True)
    alfa = (await _users(engine))["1"]
    ids = {n: await _ticket_id(engine, n) for n in (601, 602, 603, 604, 611, 612, 613, 614)}
    arrival, finish = {"arrived_at": _iso("10:10")}, {"resolved_at": _iso("10:50")}
    # (corrigida antes da montagem, a referência corrigida depois, o corpo)
    pairs = ((601, 611, arrival), (602, 612, finish), (603, 613, arrival), (604, 614, arrival))
    # Sem a marca (antes da publicação): a correção não monta nada; a migração marca depois.
    for before, _, body in pairs[:3]:
        tid = ids[before]
        await sql(engine, "DELETE FROM ticket_activity_backfill WHERE ticket_id = :t", t=tid)
        await _put_times(client, world, tid, body)
        assert await rows(engine, tid) == []
        await _mark(engine, tid)
    # A marca em falha (depois da publicação): a correção não mexe; `retry_failed` e o lote.
    await sql(
        engine,
        "UPDATE ticket_activity_backfill SET failed_at = now(), error = 'RuntimeError'"
        " WHERE ticket_id = :t",
        t=ids[604],
    )
    await _put_times(client, world, ids[604], arrival)
    assert await rows(engine, ids[604]) == []
    async with _maker(engine)() as db:
        assert await history.retry_failed(db) == 1
        await db.commit()
    assert await _build_all(engine) == len(orders)
    # As referências: montadas antes, corrigidas depois (a R6 do gancho).
    for _, after, body in pairs:
        await _put_times(client, world, ids[after], body)
    for before, after, _ in pairs:
        got, want = await rows(engine, ids[before]), await rows(engine, ids[after])
        assert _same_shape(got, before) == _same_shape(want, after), before
        assert all(r["times_corrected_at"] is not None for r in got), before
        await invariant(engine, ids[before])

    arrival_pair = {"arrival": [_at("10:00").isoformat(), _at("10:10").isoformat()]}
    for number in (601, 604):
        [one] = await rows(engine, ids[number])
        assert (one["technician_id"], one["result"], one["external_ref"]) == (alfa, C, f"t{number}")
        assert (one["arrived_at"], one["arrival_source"]) == (_at("10:10"), "fieldcontrol")
        assert one["finished_at"] == _at("11:00") and one["times_corrected"] == arrival_pair
    [one] = await rows(engine, ids[602])
    assert (one["arrived_at"], one["finished_at"]) == (_at("10:00"), _at("10:50"))
    assert one["times_corrected"] == {
        "finished": [_at("11:00").isoformat(), _at("10:50").isoformat()]
    }
    [one] = await rows(engine, ids[603])
    assert (one["technician_id"], one["result"], one["external_ref"]) == (alfa, OP, "t603")
    assert (one["arrived_at"], one["arrival_source"]) == (_at("10:10"), "fieldcontrol")
    assert one["times_corrected"] == arrival_pair


@requires_db
async def test_fieldcontrol_events_in_the_future_enter(
    client: AsyncClient,
    world: World,
    engine: AsyncEngine,
    export: Path,  # noqa: F811
) -> None:
    """O corte de hora (`created_at < now`) vale só para os eventos nativos: os do Field Control e
    os apontamentos dele entram todos, mesmo com a hora no futuro (o relógio do aparelho). A
    concluída existe, com a chegada pelo apontamento dela (sem ele, a concluída sem início levaria
    a chegada da task em atendimento)."""
    day = (datetime.now(UTC) + timedelta(days=3)).date().isoformat()
    orders = [
        _fc(701, _task("t701", "done", 1, "09:00", started="10:00", completed="11:00", day=day)),
        _fc(
            702,
            _task("t702b", "done", 1, "08:30", completed="11:00", day=day),
            _task("t702a", "in-progress", 1, "09:00", started="10:00", day=day),
        ),
    ]
    _write(export, "ordens_de_servico.json", orders)
    await _run(engine, export, wipe=True)
    alfa = (await _users(engine))["1"]
    assert await _build_all(engine) == len(orders)
    tid = await _ticket_id(engine, 701)
    assert [_tuple(r) for r in await rows(engine, tid)] == [
        (alfa, C, _at("10:00", day), _at("11:00", day), "t701", _at("09:00", day), None)
    ]
    await invariant(engine, tid)
    tid = await _ticket_id(engine, 702)
    assert [_tuple(r) for r in await rows(engine, tid)] == [
        (alfa, C, None, _at("11:00", day), "t702b", _at("08:30", day), None),
        (alfa, OP, _at("10:00", day), None, "t702a", _at("09:00", day), None),
    ]
    await invariant(engine, tid)


# ------------------------------------------------------------------ o mesmo que o lote e a operação


def _normalized(found: list[dict[str, Any]], lo: datetime, hi: datetime) -> list[dict[str, Any]]:
    """As linhas sem id e carimbos, com o "agora" das operações (entre `lo` e `hi`) trocado por
    um marcador: o lote seguido da operação e a operação sozinha rodam em horas diferentes."""
    out = []
    for row in _strip(found):
        out.append(
            {
                k: ("agora" if isinstance(v, datetime) and lo <= v <= hi else v)
                for k, v in row.items()
            }
        )
    return out


async def _rows_in(db: AsyncSession, ticket_id: uuid.UUID) -> list[dict[str, Any]]:
    found = await db.execute(
        text("SELECT * FROM ticket_activities WHERE ticket_id = :t ORDER BY seq"), {"t": ticket_id}
    )
    return [dict(r) for r in found.mappings()]


Operation = Callable[[AsyncSession], Awaitable[Any]]


async def _same_as_batch(
    engine: AsyncEngine, ticket_id: uuid.UUID, operation: Operation
) -> list[dict[str, Any]]:
    """A operação numa OS marcada (a montagem no `prepare` dela) dá o mesmo que o bloco do lote
    seguido da operação (na mesma transação, desfeita depois). Devolve as linhas gravadas."""
    maker = _maker(engine)
    lo = datetime.now(UTC)
    async with maker() as db:
        picked, built = await history._block(db, history.BLOCK_SIZE)
        assert picked >= 1 and built >= 1
        assert await history.mark_state(db, ticket_id) == "none"
        await operation(db)
        await db.flush()
        batch = await _rows_in(db, ticket_id)
        await db.rollback()
    assert await _mark_row(engine, ticket_id) == (None, None)
    async with maker() as db:
        await operation(db)
        await db.commit()
    hi = datetime.now(UTC)
    assert await _mark_row(engine, ticket_id) is None
    direct = await rows(engine, ticket_id)
    assert direct and _normalized(direct, lo, hi) == _normalized(batch, lo, hi)
    return direct


async def _remark(engine: AsyncEngine, ticket_id: Any) -> uuid.UUID:
    tid = uuid.UUID(str(ticket_id))
    await sql(engine, "DELETE FROM ticket_activities WHERE ticket_id = :t", t=tid)
    await _mark(engine, tid)
    return tid


async def _user(db: AsyncSession, user_id: uuid.UUID) -> User:
    found = await db.get(User, user_id)
    assert found is not None
    return found


@requires_db
async def test_fieldcontrol_first_operation_equals_batch_then_operation(
    client: AsyncClient,
    world: World,
    engine: AsyncEngine,
    export: Path,  # noqa: F811
) -> None:
    """Troca de técnico, remarcação, improdutiva e "Corrigir horários" como 1ª operação numa OS do
    Field Control marcada: o mesmo resultado do lote seguido da operação."""
    orders = [
        _fc(305, _task("t305", "pending", 1, "09:00")),
        _fc(306, _task("t306", "scheduled", 1, "09:00", scheduled="2026-12-20")),
        _fc(307, _task("t307", "in-progress", 1, "09:00", started="10:00")),
        _fc(308, _task("t308", "done", 1, "09:00", started="10:00", completed="11:00")),
    ]
    _write(export, "ordens_de_servico.json", orders)
    await _run(engine, export, wipe=True)
    admin_id = world.admin.user.id
    gama = await make_technician(engine, "Tecnico Gama")
    r = await client.post(
        f"{API}/unproductive-reasons",
        json={"name": "Loja fechada", "responsibility": "customer"},
        headers=world.admin.headers,
    )
    assert r.status_code == 201, r.text
    why = uuid.UUID(r.json()["id"])
    ids = {n: await _ticket_id(engine, n) for n in (305, 306, 307, 308)}

    async def swap(db: AsyncSession) -> None:
        ticket = await tickets_svc.get_ticket(db, ids[305])
        await tickets_svc.assign_ticket(
            db,
            ticket,
            assignee_id=gama.user.id,
            team_id=None,
            note=None,
            expected_version=ticket.version,
            actor=await _user(db, admin_id),
        )

    async def reschedule(db: AsyncSession) -> None:
        ticket = await tickets_svc.get_ticket(db, ids[306])
        body = TicketUpdate(
            scheduled_start=datetime(2026, 12, 22, 13, tzinfo=UTC), expected_version=ticket.version
        )
        await tickets_svc.update_ticket(db, ticket, body, await _user(db, admin_id))

    async def lost(db: AsyncSession) -> None:
        ticket = await tickets_svc.get_ticket(db, ids[307])
        body = TicketUnproductive(reason_id=why, expected_version=ticket.version)
        await tickets_svc.register_unproductive(db, ticket, body, await _user(db, admin_id))

    async def times(db: AsyncSession) -> None:
        ticket = await tickets_svc.get_ticket(db, ids[308])
        body = TicketTimesIn(
            resolved_at=_at("10:55"), reason="Ajuste do horário", expected_version=ticket.version
        )
        await tickets_svc.correct_times(db, ticket, body, await _user(db, admin_id))

    found = await _same_as_batch(engine, ids[305], swap)
    assert [(r["result"], r["source"]) for r in found] == [
        ("reassigned", "fieldcontrol"),
        (OP, "native"),
    ]
    found = await _same_as_batch(engine, ids[306], reschedule)
    assert [(r["result"], r["scheduled_start"]) for r in found] == [
        (OP, datetime(2026, 12, 22, 13, tzinfo=UTC))
    ]
    found = await _same_as_batch(engine, ids[307], lost)
    assert [r["result"] for r in found] == [U, OP] and found[0]["arrived_at"] == _at("10:00")
    found = await _same_as_batch(engine, ids[308], times)
    assert [(r["result"], r["finished_at"]) for r in found] == [(C, _at("10:55"))]


async def _base(client: AsyncClient, world: World) -> dict:
    """OS nativa com histórico: Alfa com agenda, saída e chegada pelo app e "Nova visita" da central
    (duas atividades: a remarcada e a aberta)."""
    th, an = world.tech.headers, world.analyst.headers
    t = await create(
        client, world, assignee_id=str(world.tech.user.id), scheduled_start=_later(days=1)
    )
    t = await transition(client, th, t, "en_route")
    t = await transition(client, th, t, "in_progress")
    return await transition(client, an, t, "scheduled", scheduled_start=_later(days=2))


PATHS = (
    "patch",
    "assign",
    "take",
    "transition",
    "unproductive",
    "times",
    "comment",
    "accept",
    "portal",
    "auto_close",
    "sync",
    "sync_applied",
    "get",
)


@requires_db
@pytest.mark.parametrize("path", PATHS)
async def test_every_write_path_equals_batch_then_operation(
    client: AsyncClient, world: World, engine: AsyncEngine, path: str
) -> None:
    """Todo caminho de escrita da §2.3 numa OS marcada: a operação dá o mesmo que o lote seguido
    dela (a marca some antes do 1º gancho: o teste do dublê em test_ticket_activities.py)."""
    an, th = world.analyst.headers, world.tech.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    analyst_id, requester_id = world.analyst.user.id, world.requester.user.id
    extra: dict[str, Any] = {}
    if path in ("patch", "assign", "transition", "sync", "get"):
        t = await _base(client, world)
    elif path == "unproductive":
        t = await transition(client, th, await _base(client, world), "en_route")
        extra["reason"] = uuid.UUID((await reason(client, world))["id"])
    elif path in ("times", "auto_close"):
        t = await create(client, world, assignee_id=str(alfa))
        await opened_hours_ago(engine, t["id"], 1)
        t = await transition(client, th, t, "in_progress")
        t = await transition(client, th, t, "resolved", resolution_notes="Feito")
    elif path == "comment":
        t = await create(client, world, assignee_id=str(alfa))
        for to in ("en_route", "in_progress"):
            t = await transition(client, th, t, to)
        t = await transition(client, an, t, "on_hold_customer")
    elif path in ("accept", "take"):
        t = await create(client, world, assignee_id=str(alfa))
        t = await assign(client, an, t, None)
        if path == "accept":
            [offer] = await send(client, world.supervisor.headers, t["id"], [world.tech_other])
            await open_offer(client, world.tech_other, offer["id"])
            extra["offer"] = uuid.UUID(offer["id"])
    elif path == "portal":
        r = await client.post(
            f"{API}/portal/requests",
            json={"location_id": world.location_id, "title": "Pedido do portal"},
            headers=world.requester.headers,
        )
        assert r.status_code == 201, r.text
        t = await get(client, world, r.json())
        t = await assign(client, an, t, alfa)
        t = await assign(client, an, t, None)
    else:  # sync_applied: a central já pôs em deslocamento pelo técnico
        t = await create(client, world, assignee_id=str(alfa))
        await opened_hours_ago(engine, t["id"], 1)
        t = await transition(client, an, t, "en_route")
    tid = await _remark(engine, t["id"])
    # As horas da operação, calculadas uma vez só, aqui fora: `_same_as_batch` roda a operação
    # duas vezes (o lote seguido dela e ela sozinha), e uma hora tirada do relógio lá dentro muda
    # de uma vez para a outra quando as duas caem em segundos diferentes.
    scheduled = _later(days=3)
    closing = utcnow() + timedelta(days=settings.AUTO_CLOSE_RESOLVED_DAYS + 1)
    sync_op = SyncOperationIn.model_validate(
        {
            "client_op_id": uuid.uuid4().hex,
            "type": "transition",
            "ticket_id": str(tid),
            "payload": {"to_status": "en_route"},
            "client_timestamp": _later(minutes=-10),
        }
    )
    async with engine.connect() as conn:
        arrived = await conn.scalar(
            text("SELECT arrived_at FROM tickets WHERE id = :t"), {"t": tid}
        )

    async def operation(db: AsyncSession) -> None:
        ticket = await tickets_svc.get_ticket(db, tid)
        version = ticket.version
        if path == "patch":
            body = TicketUpdate(scheduled_start=scheduled, expected_version=version)
            await tickets_svc.update_ticket(db, ticket, body, await _user(db, analyst_id))
        elif path == "assign":
            await tickets_svc.assign_ticket(
                db,
                ticket,
                assignee_id=beta,
                team_id=None,
                note=None,
                expected_version=version,
                actor=await _user(db, analyst_id),
            )
        elif path == "take":
            await tickets_svc.take_ticket(db, ticket, await _user(db, analyst_id))
        elif path == "transition":
            body = TicketTransition(to_status=S.EN_ROUTE, expected_version=version)
            await tickets_svc.transition_ticket(db, ticket, body, await _user(db, alfa))
        elif path == "unproductive":
            body = TicketUnproductive(reason_id=extra["reason"], expected_version=version)
            await tickets_svc.register_unproductive(db, ticket, body, await _user(db, alfa))
        elif path == "times":
            assert arrived is not None
            body = TicketTimesIn(
                arrived_at=arrived - timedelta(minutes=5),
                reason="Técnico esqueceu",
                expected_version=version,
            )
            await tickets_svc.correct_times(db, ticket, body, await _user(db, analyst_id))
        elif path == "comment":
            body = CommentCreate(body="Pode vir amanhã")
            await tickets_svc.add_comment(db, ticket, body, await _user(db, requester_id))
        elif path == "accept":
            await offers_svc.accept(db, extra["offer"], await _user(db, beta))
        elif path == "portal":
            await portal_svc.cancel_request(db, await _user(db, requester_id), ticket, "Resolvido")
        elif path == "auto_close":
            assert await tickets_svc.auto_close_resolved(db, closing) == 1
        elif path in ("sync", "sync_applied"):
            await sync_svc._apply(db, ticket, sync_op, await _user(db, alfa))
        else:
            await ticket_activities.build_pending(db, ticket)

    found = await _same_as_batch(engine, tid, operation)
    await invariant(engine, tid)
    if path == "sync_applied":
        assert found[-1]["en_route_declared_at"] is not None


# ------------------------------------------------------------------ nativas: montar de novo


async def _rebuilt_as_recorded(engine: AsyncEngine, ids: list[Any]) -> None:
    """Foto das atividades gravadas pelos ganchos, apaga e marca, o lote monta pelo histórico e
    as linhas são as mesmas (menos o id e os carimbos)."""
    recorded = {str(i): await rows(engine, i) for i in ids}
    for i in ids:
        await _remark(engine, i)
    assert await _build_all(engine, size=3) == len(ids)
    for i in ids:
        assert _strip(await rows(engine, i)) == _strip(recorded[str(i)]), i


@requires_db
async def test_native_flows_rebuild_as_recorded(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """OS feitas pela API (só fluxos com tudo nos eventos): montadas de novo pelo histórico, ficam
    iguais ao que os ganchos gravaram."""
    an, th, sup = world.analyst.headers, world.tech.headers, world.supervisor.headers
    alfa, beta = world.tech.user.id, world.tech_other.user.id
    gama = await make_technician(engine, "Tecnico Gama")
    why = (await reason(client, world))["id"]
    past = datetime.now(UTC).replace(microsecond=0)
    ids: list[Any] = []

    # Saída sem internet, chegada pela central, pausa, retomada, conclusão e fechamento.
    t = await create(client, world, assignee_id=str(alfa), scheduled_start=_later(days=1, hours=1))
    await opened_hours_ago(engine, t["id"])
    res = await push(
        client,
        th,
        op(t["id"], "transition", {"to_status": "en_route"}, client_timestamp=_later(minutes=-20)),
    )
    assert res["results"][0]["status"] == "applied", res
    t = await get(client, world, t)
    t = await transition(client, an, t, "in_progress")
    t = await transition(client, an, t, "on_hold_customer")
    t = await transition(client, th, t, "in_progress")
    t = await transition(client, th, t, "resolved", resolution_notes="Feito")
    t = await transition(client, an, t, "closed")
    ids.append(t["id"])

    # Trocar antes da visita (a agenda futura vai junto) e com a agenda vencida (não vai).
    t = await create(client, world, assignee_id=str(alfa), scheduled_start=_later(days=1, hours=2))
    ids.append((await assign(client, an, t, beta))["id"])
    t = await create(
        client,
        world,
        assignee_id=str(alfa),
        scheduled_start=(past - timedelta(hours=5)).isoformat(),
    )
    ids.append((await assign(client, an, t, beta))["id"])

    # Cancelar e reabrir.
    t = await create(client, world, assignee_id=str(alfa))
    t = await transition(client, an, t, "cancelled", note="Cliente desistiu")
    ids.append((await transition(client, an, t, "reopened", note="Voltou"))["id"])

    # Improdutiva em campo.
    t = await create(client, world, assignee_id=str(alfa), scheduled_start=_later(days=1, hours=3))
    t = await transition(client, th, t, "en_route")
    ids.append((await unproductive(client, th, t, why))["id"])

    # Remarcar a agenda vencida (remarcada + nova) e depois só o fim (no lugar).
    t = await create(
        client,
        world,
        assignee_id=str(alfa),
        scheduled_start=(past - timedelta(hours=8)).isoformat(),
    )
    t = await patch(client, an, t, scheduled_start=_later(days=1, hours=4))
    ids.append((await patch(client, an, t, scheduled_end=_later(days=1, hours=6)))["id"])

    # "Desmarcar".
    t = await create(client, world, assignee_id=str(alfa))
    t = await transition(client, an, t, "scheduled", scheduled_start=_later(days=1, hours=7))
    ids.append((await transition(client, an, t, "assigned"))["id"])

    # "Nova visita" (em campo → Agendado).
    t = await create(client, world, assignee_id=str(alfa))
    for to in ("en_route", "in_progress"):
        t = await transition(client, th, t, to)
    t = await transition(client, an, t, "scheduled", scheduled_start=_later(days=1, hours=9))
    ids.append(t["id"])

    # Auxiliares da criação e o que sai depois.
    t = await create(client, world, assignee_id=str(alfa), helper_ids=[str(beta)])
    ids.append((await patch(client, an, t, helper_ids=[]))["id"])

    # O analista assume (take) e a oferta aceita.
    t = await create(client, world, title="Assumida")
    r = await client.post(f"{API}/tickets/{t['id']}/take", headers=an)
    assert r.status_code == 200, r.text
    ids.append(t["id"])
    t = await create(client, world, title="Ofertada")
    [offer] = await send(client, sup, t["id"], [world.tech_other])
    await open_offer(client, world.tech_other, offer["id"])
    r = await client.post(f"{API}/me/offers/{offer['id']}/accept", headers=world.tech_other.headers)
    assert r.status_code == 200, r.text
    ids.append(t["id"])

    # PATCH com técnico e agenda vencida: Alfa "Técnico trocado" com a agenda vencida e a aberta
    # de Beta com a nova, sem "Remarcada".
    t = await create(
        client,
        world,
        assignee_id=str(alfa),
        scheduled_start=(past - timedelta(hours=11)).isoformat(),
    )
    t = await patch(client, an, t, assignee_id=str(beta), scheduled_start=_later(days=1, hours=10))
    assert [a["result"] for a in await rows(engine, t["id"])] == ["reassigned", OP]
    ids.append(t["id"])

    # A transição que assume a OS (Novo → Atribuído) e a de uma reaberta sem técnico (dois
    # status_changed no mesmo instante: reaberta → atribuída → em deslocamento).
    t = await create(client, world, title="Assumida na transição")
    ids.append((await transition(client, an, t, "assigned"))["id"])
    t = await create(client, world, title="Reaberta sem técnico")
    t = await transition(client, an, t, "cancelled", note="Engano")
    t = await transition(client, an, t, "reopened", note="Voltou")
    ids.append((await transition(client, an, t, "en_route"))["id"])

    # Criada com Alfa e agenda (sem fim), improdutiva, PATCH com agenda nova: a 1ª atividade fica
    # com a agenda da criação.
    t = await create(client, world, assignee_id=str(alfa), scheduled_start=_later(days=1, hours=12))
    t = await unproductive(client, th, t, why)
    ids.append((await patch(client, an, t, scheduled_start=_later(days=1, hours=13)))["id"])

    # Beta incluído por helpers_changed, promovido e depois trocado por Gama.
    t = await create(client, world, assignee_id=str(alfa))
    t = await patch(client, an, t, helper_ids=[str(beta)])
    t = await assign(client, an, t, beta)
    t = await assign(client, an, t, gama.user.id)
    assert [a["helper_ids"] for a in await rows(engine, t["id"])] == [[beta], [], []]
    ids.append(t["id"])

    await _rebuilt_as_recorded(engine, ids)
    for i in ids:
        await invariant(engine, i)


@requires_db
async def test_native_times_corrected_across_a_swap(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """ "Corrigir horários" que passa da troca de técnico (OS com agenda, a troca só com o
    `assigned`): a chegada corrigida para antes da troca continua na atividade de Beta, ao vivo e
    na montagem (a correção é desfeita antes de ordenar)."""
    an, bh = world.analyst.headers, world.tech_other.headers
    t = await create(
        client, world, assignee_id=str(world.tech.user.id), scheduled_start=_later(days=1)
    )
    await opened_hours_ago(engine, t["id"])
    await shift_back(engine, t["id"], 60)
    t = await get(client, world, t)
    t = await assign(client, an, t, world.tech_other.user.id)
    await shift_back(engine, t["id"], 30)
    t = await get(client, world, t)
    t = await transition(client, bh, t, "in_progress")
    t = await transition(client, bh, t, "resolved", resolution_notes="Feito")
    async with engine.connect() as conn:
        swapped = await conn.scalar(
            text(
                "SELECT created_at FROM ticket_events WHERE ticket_id = :t"
                " AND event_type = 'assigned' AND from_value IS NOT NULL"
            ),
            {"t": uuid.UUID(t["id"])},
        )
    r = await client.put(
        f"{API}/tickets/{t['id']}/times",
        json={
            "reason": "Técnico esqueceu",
            "expected_version": t["version"],
            "arrived_at": (swapped - timedelta(minutes=10)).isoformat(),
        },
        headers=an,
    )
    assert r.status_code == 200, r.text
    alfa_row, beta_row = await rows(engine, t["id"])
    assert alfa_row["arrived_at"] is None
    assert beta_row["arrived_at"] == swapped - timedelta(minutes=10)
    await _rebuilt_as_recorded(engine, [t["id"]])


@requires_db
async def test_native_unproductive_script(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """O roteiro da R4: chegada, improdutiva sem internet, "Nova visita" para amanhã e o sync
    depois: a atividade 1 fica improdutiva e a 2 segue aberta para amanhã; o mesmo online, com a
    remarcação para outro dia. Montadas de novo, iguais."""
    th, an = world.tech.headers, world.analyst.headers
    why = (await reason(client, world))["id"]
    ids = []
    for hours, offline in ((1, True), (4, False)):
        t = await create(client, world, assignee_id=str(world.tech.user.id))
        await opened_hours_ago(engine, t["id"])
        t = await transition(client, th, t, "in_progress")
        await shift_back(engine, t["id"], 60)
        t = await get(client, world, t)
        t = await transition(
            client, an, t, "scheduled", scheduled_start=_later(days=1, hours=hours)
        )
        stamp = {"client_timestamp": _later(minutes=-30)} if offline else {}
        res = await push(client, th, op(t["id"], "unproductive", {"reason_id": why}, **stamp))
        assert res["results"][0]["status"] == "applied", res
        first, second = await rows(engine, t["id"])
        assert (first["result"], second["result"]) == (U, OP)
        assert second["scheduled_start"] is not None
        ids.append(t["id"])
    await _rebuilt_as_recorded(engine, ids)


# ------------------------------------------------------------------ concorrência e falhas


@requires_db
async def test_two_sessions_on_the_same_marked_ticket(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Duas sessões na mesma OS marcada, a 1ª segurando a trava: a 2ª espera (pg_locks) e não
    monta de novo."""
    t = await _base(client, world)
    tid = await _remark(engine, t["id"])
    builds: list[uuid.UUID] = []
    real = history.build_activities

    async def counted(db: AsyncSession, ticket: Any, now: datetime) -> None:
        builds.append(ticket.id)
        await real(db, ticket, now)

    monkeypatch.setattr(history, "build_activities", counted)
    maker = _maker(engine)

    async def second() -> None:
        async with maker() as db:
            ticket = await tickets_svc.get_ticket(db, tid)
            await ticket_activities.prepare(db, ticket, utcnow())
            await db.commit()

    async with maker() as db:
        ticket = await tickets_svc.get_ticket(db, tid)
        await ticket_activities.prepare(db, ticket, utcnow())
        built = await _rows_in(db, tid)
        waiting = asyncio.create_task(second())
        await asyncio.wait_for(_waiting(engine), 10)
        assert not waiting.done()
        await db.commit()
    await asyncio.wait_for(waiting, 10)
    assert builds == [tid] and [a["result"] for a in built] == ["rescheduled", OP]
    assert await rows(engine, tid) == built
    assert await _mark_row(engine, tid) is None


@requires_db
async def test_batch_skips_locked_and_vanished_marks(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O lote pula a OS travada por outra conexão (ela fica marcada) e a marca apagada entre a foto
    e a montagem (sem montar nem falhar)."""
    ids = [
        await _remark(
            engine, (await create(client, world, assignee_id=str(world.tech.user.id)))["id"]
        )
        for _ in range(3)
    ]
    locked, vanished, normal = sorted(ids, key=str)
    real = history._load

    async def load(db: AsyncSession, states: Any, now: datetime) -> Any:
        await sql(engine, "DELETE FROM ticket_activity_backfill WHERE ticket_id = :t", t=vanished)
        return await real(db, states, now)

    monkeypatch.setattr(history, "_load", load)
    async with engine.connect() as conn, conn.begin():
        await conn.execute(text("SELECT id FROM tickets WHERE id = :t FOR UPDATE"), {"t": locked})
        built = await asyncio.wait_for(history.prepare_batch(_maker(engine)), 10)
    assert built == 1
    assert await _mark_row(engine, locked) == (None, None)
    assert await _mark_row(engine, vanished) is None and await rows(engine, vanished) == []
    assert [a["result"] for a in await rows(engine, normal)] == [OP]
    assert await _counts(engine) == (1, 0, 3)


@requires_db
async def test_failed_build_is_isolated_and_retried(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uma OS que força exceção na montagem não segura as outras do bloco, não recusa a conclusão
    pelo sync, fica com a falha (só o tipo do erro), aparece em `failed` e volta com
    `retry_failed` (a montagem seguinte inclui a conclusão)."""
    th = world.tech.headers
    tickets = []
    for _ in range(3):
        t = await create(client, world, assignee_id=str(world.tech.user.id))
        tickets.append(await transition(client, th, t, "in_progress"))
    ids = [await _remark(engine, t["id"]) for t in tickets]
    broken = ids[1]
    real = history.build_activities

    async def build(db: AsyncSession, ticket: Any, now: datetime) -> None:
        if ticket.id == broken:
            raise RuntimeError("dado que não vai para a marca")
        await real(db, ticket, now)

    monkeypatch.setattr(history, "build_activities", build)
    async with _maker(engine)() as db:
        assert await history.prepare_block(db) == 2
    failed_at, error = await _mark_row(engine, broken) or (None, None)
    assert failed_at is not None and error == "RuntimeError"
    assert await _counts(engine) == (0, 1, 3)
    assert await rows(engine, broken) == []

    res = await push(
        client,
        th,
        op(str(broken), "transition", {"to_status": "resolved", "resolution_notes": "Ok"}),
    )
    assert res["results"][0]["status"] == "applied", res
    assert await rows(engine, broken) == []
    async with _maker(engine)() as db:
        assert await history.retry_failed(db) == 1
        await db.commit()
    monkeypatch.setattr(history, "build_activities", real)
    assert await _build_all(engine) == 1
    [done] = await rows(engine, broken)
    assert done["result"] == C and done["arrived_at"] is not None
    for i in ids:
        await invariant(engine, i)


# ------------------------------------------------------------------ lotes, job e "now"


@requires_db
async def test_only_events_before_now(
    client: AsyncClient, world: World, engine: AsyncEngine
) -> None:
    """A montagem lê só os eventos de antes do `now` dela."""
    th = world.tech.headers
    t = await create(client, world, assignee_id=str(world.tech.user.id))
    t = await transition(client, th, t, "en_route")
    t = await transition(client, th, t, "in_progress")
    tid = await _remark(engine, t["id"])
    async with engine.connect() as conn:
        arrived = await conn.scalar(
            text(
                "SELECT created_at FROM ticket_events WHERE ticket_id = :t"
                " AND to_value = 'in_progress'"
            ),
            {"t": tid},
        )
    async with _maker(engine)() as db:
        ticket = await tickets_svc.get_ticket(db, tid)
        await history.build_activities(db, ticket, arrived)
        [only] = await _rows_in(db, tid)
        assert only["result"] == OP and only["arrived_at"] is None
        assert only["en_route_at"] is not None and only["en_route_at"] < arrived
        await db.rollback()


@requires_db
async def test_blocks_job_and_idempotence(
    client: AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blocos de tamanho dado com o progresso em `counts`, o limite do lote, o job (por último em
    _JOBS, com sessões próprias: a sessão do job não é usada) e a idempotência (OS sem marca nunca
    é montada de novo)."""
    ids = [
        await _remark(
            engine, (await create(client, world, assignee_id=str(world.tech.user.id)))["id"]
        )
        for _ in range(5)
    ]
    async with _maker(engine)() as db:
        assert await history.prepare_block(db, size=2) == 2
    assert await _counts(engine) == (3, 0, 5)
    assert await history.prepare_batch(_maker(engine), limit=1) == 1
    assert await _counts(engine) == (2, 0, 5)
    assert _JOBS[-1][1] is history.run_job
    monkeypatch.setattr(history, "SessionLocal", _maker(engine))
    assert await history.run_job(cast(AsyncSession, object())) == 2
    assert await _counts(engine) == (0, 0, 5)
    first = {str(i): await rows(engine, i) for i in ids}
    assert await history.run_job(cast(AsyncSession, object())) == 0
    assert {str(i): await rows(engine, i) for i in ids} == first


# ------------------------------------------------------------------ a montagem pura (sem banco)

T0 = datetime(2026, 10, 5, 9, tzinfo=UTC)


def _ev(kind: TicketEventType, minutes: int, **kw: Any) -> Event:
    return Event(id=uuid.uuid4(), kind=kind, at=T0 + timedelta(minutes=minutes), **kw)


def test_pure_fieldcontrol_cases() -> None:
    """Casos do Field Control pela montagem pura: a cancelada na hora da própria âncora fica com
    ela (e a concluída posterior do mesmo técnico com a sua); a âncora separada (a única com a hora
    de uma cancelada) vai para a concluída que ficou sem outra (a task criada no instante do
    cancelamento: OS-000125, 126 e 129 do gabarito); a aberta é a âncora sem desfecho mais
    recente do responsável quando nenhuma task posterior teve desfecho; OS aberta sem responsável
    fica sem aberta; nome igual pela normalização da migração."""
    tid, alfa, beta = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    users = {
        alfa: Person("Tecnico Alfa", UserRole.TECHNICIAN),
        beta: Person("Tecnico Beta", UserRole.TECHNICIAN),
    }
    fc = {"source": "fieldcontrol"}

    def anchor(
        minutes: int, task: str, tech: uuid.UUID | None, name: str = "Tecnico Alfa"
    ) -> Event:
        data = {**fc, "task": task}
        if tech is not None:
            data["technician_id"] = str(tech)
        return _ev(K.ASSIGNED, minutes, to_value=name, data=data)

    def status(
        minutes: int, to: str, actor: uuid.UUID | None = None, note: str | None = None
    ) -> Event:
        return _ev(K.STATUS_CHANGED, minutes, to_value=to, actor_id=actor, note=note, data=fc)

    created = _ev(K.CREATED, -60, to_value="new", data=fc)
    cancelled_note = "Atividade cancelada no Field Control"
    # Cancelada na hora da âncora (sem completedAt) + concluída depois, do mesmo técnico.
    events = [
        created,
        anchor(0, "A", alfa),
        status(0, "cancelled", note=cancelled_note),
        anchor(60, "B", alfa),
        status(90, "in_progress", alfa),
        status(120, "resolved", alfa),
        status(120, "closed"),
    ]
    log = Worklog(uuid.uuid4(), alfa, T0 + timedelta(minutes=90), T0 + timedelta(minutes=120))
    state = TicketState(tid, S.CLOSED, alfa, T0)
    found = history.assemble(Source(state, events, [log], users))
    assert [(r.external_ref, r.result, r.arrived_at) for r in found] == [
        ("A", R.CANCELLED, None),
        ("B", R.COMPLETED, T0 + timedelta(minutes=90)),
    ]
    assert all(
        r.source == ActivitySource.FIELDCONTROL and r.seq == i for i, r in enumerate(found, 1)
    )

    def minutes(m: int) -> datetime:
        return T0 + timedelta(minutes=m)

    def outline(found: list[Any]) -> list[tuple[Any, ...]]:
        return [
            (r.technician_id, r.result, r.external_ref, r.opened_at, r.arrived_at, r.finished_at)
            for r in found
        ]

    # A task sem colaborador (sem âncora) cancelada sem completedAt, criada no instante da de Alfa:
    # a separada vai para a concluída de Alfa e a cancelada fica sem técnico.
    events = [
        created,
        anchor(0, "B", alfa),
        status(0, "cancelled", note=cancelled_note),
        status(60, "in_progress", alfa),
        status(120, "resolved", alfa),
        status(120, "closed"),
    ]
    log = Worklog(uuid.uuid4(), alfa, minutes(60), minutes(120))
    found = history.assemble(Source(TicketState(tid, S.CLOSED, alfa, T0), events, [log], users))
    assert outline(found) == [
        (None, R.CANCELLED, None, T0, None, T0),
        (alfa, R.COMPLETED, "B", T0, minutes(60), minutes(120)),
    ]

    # A de Alfa cancelada às 10:00 e a de Beta criada às 10:00 em ponto: a cancelada fica com a de
    # Alfa (sem "Sem desfecho" falso) e a concluída de Beta com a dela.
    events = [
        created,
        anchor(0, "A", alfa),
        status(60, "cancelled", note=cancelled_note),
        anchor(60, "B", beta, name="Tecnico Beta"),
        status(90, "in_progress", beta),
        status(120, "resolved", beta),
        status(120, "closed"),
    ]
    log = Worklog(uuid.uuid4(), beta, minutes(90), minutes(120))
    found = history.assemble(Source(TicketState(tid, S.CLOSED, beta, T0), events, [log], users))
    assert outline(found) == [
        (alfa, R.CANCELLED, "A", T0, None, minutes(60)),
        (beta, R.COMPLETED, "B", minutes(60), minutes(90), minutes(120)),
    ]

    # A 1ª acima depois de uma concluída de Alfa (a 1ª task dele já foi da concluída anterior).
    events = [
        created,
        anchor(-60, "A", alfa),
        status(-30, "in_progress", alfa),
        status(0, "resolved", alfa),
        anchor(30, "C", alfa),
        status(30, "cancelled", note=cancelled_note),
        status(60, "in_progress", alfa),
        status(120, "resolved", alfa),
        status(120, "closed"),
    ]
    logs = [
        Worklog(uuid.uuid4(), alfa, minutes(-30), T0),
        Worklog(uuid.uuid4(), alfa, minutes(60), minutes(120)),
    ]
    found = history.assemble(Source(TicketState(tid, S.CLOSED, alfa, T0), events, logs, users))
    assert outline(found) == [
        (alfa, R.COMPLETED, "A", minutes(-60), minutes(-30), T0),
        (None, R.CANCELLED, None, minutes(30), None, minutes(30)),
        (alfa, R.COMPLETED, "C", minutes(30), minutes(60), minutes(120)),
    ]

    # A concluída de uma task anterior não impede a aberta da task efetiva (em atendimento).
    events = [
        created,
        anchor(0, "B", alfa),
        anchor(30, "A", alfa),
        status(60, "in_progress", alfa),
        status(120, "resolved", alfa),
    ]
    log = Worklog(uuid.uuid4(), alfa, T0 + timedelta(minutes=120), T0 + timedelta(minutes=120))
    state = TicketState(tid, S.IN_PROGRESS, alfa, T0)
    found = history.assemble(Source(state, events, [log], users))
    assert [(r.external_ref, r.result, r.arrived_at) for r in found] == [
        ("B", R.COMPLETED, None),
        ("A", R.OPEN, T0 + timedelta(minutes=60)),
    ]

    # OS aberta sem responsável: nenhuma aberta; a âncora só com nome guarda o nome.
    events = [created, anchor(0, "C", None, name=" Fulano de Tal ")]
    found = history.assemble(Source(TicketState(tid, S.NEW, None, T0), events, [], users))
    assert [(r.result, r.technician_id, r.technician_name, r.finished_at) for r in found] == [
        (R.UNFINISHED, None, "Fulano de Tal", T0)
    ]
    assert history.same_name(" tecnico alfa", "Tecnico Alfa ")
    assert not history.same_name("Tecnico Alfa", "Tecnico Beta")
    assert not history.same_name("", "")


def test_pure_native_order_and_initial_state() -> None:
    """Nativas pela montagem pura: dois status_changed no mesmo instante seguem a cadeia (qualquer
    que seja o id), a chegada corrigida para antes da troca volta ao lugar antes de ordenar, a
    agenda inicial vem do `previous_schedule` da improdutiva e os auxiliares iniciais desfazem os
    `helpers_changed`."""
    tid, alfa, beta, gama = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    users = {
        alfa: Person("Tecnico Alfa", UserRole.TECHNICIAN),
        beta: Person("Tecnico Beta", UserRole.TECHNICIAN),
        gama: Person("Analista", UserRole.ANALYST),
    }
    created = _ev(K.CREATED, 0, to_value="new")
    # Reaberta sem técnico, o analista assume e sai em deslocamento: três eventos no mesmo instante.
    for _ in range(3):
        events = [
            created,
            _ev(K.STATUS_CHANGED, 10, from_value="new", to_value="cancelled"),
            _ev(K.STATUS_CHANGED, 20, from_value="cancelled", to_value="reopened"),
            _ev(K.ASSIGNED, 30, to_value=str(gama)),
            _ev(K.STATUS_CHANGED, 30, from_value="assigned", to_value="en_route", actor_id=gama),
            _ev(K.STATUS_CHANGED, 30, from_value="reopened", to_value="assigned", actor_id=gama),
        ]
        state = TicketState(tid, S.EN_ROUTE, gama, T0)
        [visit] = history.assemble(Source(state, events, [], users))
        assert (visit.technician_id, visit.result) == (gama, R.OPEN)
        assert visit.en_route_at == T0 + timedelta(minutes=30)

    # A chegada corrigida para antes da troca: ordena pela hora antiga (na atividade de Beta).
    arrived, fixed = T0 + timedelta(minutes=50), T0 + timedelta(minutes=5)
    events = [
        created,
        _ev(K.ASSIGNED, 0, to_value=str(alfa)),
        _ev(K.STATUS_CHANGED, 0, from_value="new", to_value="assigned"),
        _ev(K.ASSIGNED, 20, from_value=str(alfa), to_value=str(beta)),
        Event(uuid.uuid4(), K.STATUS_CHANGED, fixed, beta, "assigned", "in_progress"),
        _ev(K.STATUS_CHANGED, 60, from_value="in_progress", to_value="resolved", actor_id=beta),
        _ev(
            K.TIMES_CORRECTED,
            90,
            data={"changes": {"arrived_at": [arrived.isoformat(), fixed.isoformat()]}},
        ),
    ]
    state = TicketState(tid, S.RESOLVED, beta, T0)
    first, second = history.assemble(Source(state, events, [], users))
    assert (first.technician_id, first.result, first.arrived_at) == (alfa, R.REASSIGNED, None)
    assert (second.technician_id, second.arrived_at, second.arrival_source) == (
        beta,
        fixed,
        ArrivalSource.APP,
    )
    assert second.times_corrected == {"arrival": [arrived.isoformat(), fixed.isoformat()]}

    # Agenda inicial pelo previous_schedule (só o início) e auxiliares iniciais desfeitos.
    start = T0 + timedelta(days=1)
    events = [
        created,
        _ev(K.ASSIGNED, 0, to_value=str(alfa)),
        _ev(K.STATUS_CHANGED, 0, from_value="new", to_value="assigned"),
        _ev(K.UNPRODUCTIVE_VISIT, 10, data={"previous_schedule": start.isoformat()}),
        _ev(K.HELPERS_CHANGED, 15, data={"added_ids": [], "removed_ids": [str(beta)]}),
    ]
    state = TicketState(tid, S.ASSIGNED, alfa, T0, helper_ids=())
    first, second = history.assemble(Source(state, events, [], users))
    assert (first.scheduled_start, first.scheduled_end, first.result) == (
        start,
        None,
        R.UNPRODUCTIVE,
    )
    assert first.helper_ids == [beta] and first.scheduled_set_at == T0
    assert (second.result, second.scheduled_start, second.helper_ids) == (R.OPEN, None, [])
    assert history.reads(_ev(K.UPDATED, 0, data={"changes": {"title": ["a", "b"]}})) is False
    assert history.reads(_ev(K.COMMENT_ADDED, 0)) is False


def test_pure_times_corrected_in_fieldcontrol() -> None:
    """ "Corrigir horários" numa OS do Field Control antes da montagem: a correção é desfeita
    também nos eventos do Field Control (a concluída acha o `in_progress` do apontamento) e o
    `times_corrected` aplica o par na hora dele, como o gancho. Com duas visitas, o antigo gravado
    é o início da outra task, já ocupado: o evento movido fica onde está (a 1ª visita fica sem a
    chegada) e a R6 acha a outra visita pelo antigo."""
    tid, alfa, beta, ana = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    users = {
        alfa: Person("Tecnico Alfa", UserRole.TECHNICIAN),
        beta: Person("Tecnico Beta", UserRole.TECHNICIAN),
        ana: Person("Ana Gestora", UserRole.ANALYST),
    }
    fc = {"source": "fieldcontrol"}

    def at(m: int) -> datetime:
        return T0 + timedelta(minutes=m)

    def anchor(m: int, task: str, tech: uuid.UUID) -> Event:
        data = {**fc, "task": task, "technician_id": str(tech)}
        return _ev(K.ASSIGNED, m, to_value=users[tech].name, data=data)

    def status(m: int, to: str, actor: uuid.UUID | None = None) -> Event:
        return _ev(K.STATUS_CHANGED, m, to_value=to, actor_id=actor, data=fc)

    def correction(m: int, key: str, old: int, new: int) -> Event:
        changes = {key: [at(old).isoformat(), at(new).isoformat()]}
        return _ev(K.TIMES_CORRECTED, m, actor_id=ana, data={"changes": changes})

    created = _ev(K.CREATED, -60, to_value="new", data=fc)
    # Uma visita (10:00-11:00), a chegada corrigida para 10:10 e a conclusão para 10:50.
    arrived, finished = status(70, "in_progress", alfa), status(110, "resolved", alfa)
    events = [
        created,
        anchor(0, "A", alfa),
        arrived,
        finished,
        status(120, "closed"),
        correction(600, "arrived_at", 60, 70),
        correction(700, "resolved_at", 120, 110),
    ]
    undone = history.undo_corrections(events)
    assert (undone[arrived.id], undone[finished.id]) == (at(60), at(120))
    log = Worklog(uuid.uuid4(), alfa, at(60), at(120))
    state = TicketState(tid, S.CLOSED, alfa, T0, legacy=True)
    [one] = history.assemble(Source(state, events, [log], users))
    assert (one.result, one.external_ref, one.arrived_at, one.finished_at) == (
        R.COMPLETED,
        "A",
        at(70),
        at(110),
    )
    assert one.arrival_source == ArrivalSource.FIELDCONTROL
    assert one.times_corrected == {
        "arrival": [at(60).isoformat(), at(70).isoformat()],
        "finished": [at(120).isoformat(), at(110).isoformat()],
    }
    assert (one.times_corrected_at, one.times_corrected_by_id) == (at(700), ana)

    # Duas visitas (Alfa 10:00-11:00, Beta 12:00-13:00), a chegada corrigida para 10:50: o antigo
    # é o início de Beta (o da OS), mas o movido foi o 1º in_progress, o de Alfa.
    moved = status(110, "in_progress", alfa)
    events = [
        created,
        anchor(0, "A", alfa),
        moved,
        status(120, "resolved", alfa),
        anchor(150, "B", beta),
        status(180, "in_progress", beta),
        status(240, "resolved", beta),
        status(240, "closed"),
        correction(600, "arrived_at", 180, 110),
    ]
    assert history.undo_corrections(events)[moved.id] == at(110)
    logs = [
        Worklog(uuid.uuid4(), alfa, at(60), at(120)),
        Worklog(uuid.uuid4(), beta, at(180), at(240)),
    ]
    state = TicketState(tid, S.CLOSED, beta, T0, legacy=True)
    first, second = history.assemble(Source(state, events, logs, users))
    assert (first.technician_id, first.external_ref, first.arrived_at) == (alfa, "A", None)
    assert (second.technician_id, second.external_ref, second.arrived_at) == (beta, "B", at(110))
    assert second.times_corrected == {"arrival": [at(180).isoformat(), at(110).isoformat()]}
