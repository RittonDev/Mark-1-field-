"""Migração das atividades e da abertura do elo (e2a4c6e8f0b1): a cadeia, as cópias do código e, no
banco de teste, a descida e a subida de verdade (o DDL do Postgres é transacional) numa transação
desfeita: as tabelas e as restrições voltam iguais às dos modelos, toda OS que existe ganha a marca
do histórico e rodar o passo de novo não marca nada; depois da ativação do elo, a descida recusa.

O banco de teste nasce dos modelos (as cinco tabelas, a FK e o índice do livro já existem, sem
marcas).
"""

import importlib.util
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, async_sessionmaker

from tests.conftest import World, requires_db

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = (
    BACKEND / "alembic" / "versions" / "20261201_e2a4c6e8f0b1_atividades_e_abertura_do_elo.py"
)
TABLES = (
    "ticket_activities",
    "ticket_activity_backfill",
    "level_opening_reviews",
    "level_openings",
    "level_opening_records",
)


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("atividades_e_abertura_do_elo", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _migration()


# ------------------------------------------------------------------ cadeia e cópias


def test_revision_follows_the_rules_of_stage_one() -> None:
    """e2a4c6e8f0b1 vem depois de d9e1f3a5b7c2 (as regras do elo, Etapa 1), no caminho do head
    único; a migração não importa app.*."""
    config = Config()
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    script = ScriptDirectory.from_config(config)
    [head] = script.get_heads()
    chain = [revision.revision for revision in script.walk_revisions("base", head)]
    assert chain.index("e2a4c6e8f0b1") < chain.index("d9e1f3a5b7c2")  # do head para a base
    revision = script.get_revision("e2a4c6e8f0b1")
    assert revision is not None and revision.down_revision == "d9e1f3a5b7c2"
    assert (M.revision, M.down_revision) == ("e2a4c6e8f0b1", "d9e1f3a5b7c2")
    source = MIGRATION.read_text(encoding="utf-8")
    assert "from app" not in source and "import app" not in source


def test_copies_match_the_app() -> None:
    """As cópias seguem os modelos: os checks e o índice parcial das atividades, os checks da
    abertura, a FK do livro; as mensagens das duas restrições e os tamanhos das colunas."""
    from app.main import CONSTRAINT_MESSAGES
    from app.models import (
        LevelOpening,
        LevelOpeningRecord,
        LevelOpeningReview,
        TechnicianLevelEntry,
        TicketActivity,
        TicketActivityBackfill,
        level_opening,
        level_points,
        ticket_activity,
    )

    assert M.ACTIVITY_CHECKS == ticket_activity.CHECKS
    assert (M.OPEN_INDEX, M.OPEN_WHERE) == (ticket_activity.OPEN_INDEX, ticket_activity.OPEN_WHERE)
    assert M.REVIEW_CHECKS == level_opening.REVIEW_CHECKS
    assert M.OPENING_CHECKS == level_opening.OPENING_CHECKS
    assert M.LEDGER_ACTIVITY_FK == level_points.ACTIVITY_FK
    assert len(M.LEDGER_ACTIVITY_FK) <= 63

    table = TicketActivity.__table__
    names = {c.name for c in table.constraints} | {i.name for i in table.indexes}
    assert {f"ck_ticket_activities_{name}" for name in M.ACTIVITY_CHECKS} <= names
    assert {"uq_ticket_activities_ticket_seq", M.OPEN_INDEX} <= names
    [partial] = [i for i in table.indexes if i.name == M.OPEN_INDEX]
    assert partial.unique and str(partial.dialect_options["postgresql"]["where"]) == M.OPEN_WHERE
    reviews = {c.name for c in LevelOpeningReview.__table__.constraints}
    assert {f"ck_level_opening_reviews_{name}" for name in M.REVIEW_CHECKS} <= reviews
    openings = {c.name for c in LevelOpening.__table__.constraints}
    assert {"uq_level_openings_singleton", "ck_level_openings_singleton"} <= openings
    ledger = TechnicianLevelEntry.__table__
    assert M.LEDGER_ACTIVITY_FK in {c.name for c in ledger.constraints}
    assert M.LEDGER_ACTIVITY_INDEX in {i.name for i in ledger.indexes}
    for column in ledger.c.activity_id.foreign_keys:
        assert column.ondelete == "RESTRICT"

    assert CONSTRAINT_MESSAGES[M.OPEN_INDEX] == (
        "Esta OS já tem uma atividade em aberto. Tente de novo"
    )
    assert CONSTRAINT_MESSAGES["uq_level_openings_singleton"] == (
        "A abertura do elo já foi registrada"
    )
    assert table.c.external_ref.type.length == 80
    assert table.c.technician_name.type.length == 160
    assert table.c.reason.type.length == 160
    assert TicketActivityBackfill.__table__.c.error.type.length == 200
    assert LevelOpening.__table__.c.fingerprint.type.length == 32
    for column in (table.c.source, table.c.result, table.c.arrival_source):
        assert column.type.length == 32
    for column in (
        LevelOpeningReview.__table__.c.decision,
        LevelOpeningRecord.__table__.c.status,
        LevelOpeningRecord.__table__.c.kind,
    ):
        assert column.type.length == 32


# ------------------------------------------------------------------ banco


def _run(sync_conn: Any, steps: list[Any], out: list[Any]) -> None:
    with Operations.context(MigrationContext.configure(sync_conn)):
        out.extend(step() for step in steps)


async def _on_driver(conn: AsyncConnection, *steps: Any) -> list[Any]:
    out: list[Any] = []
    await conn.run_sync(_run, list(steps), out)
    return out


async def _shape(conn: AsyncConnection) -> dict[str, Any]:
    """As colunas, as restrições (com a definição) e os índices das cinco tabelas, e a FK e o
    índice de activity_id no livro."""
    params = {"tables": list(TABLES)}
    columns = (
        await conn.execute(
            text(
                "SELECT table_name, column_name, data_type, udt_name, is_nullable,"
                " character_maximum_length, column_default FROM information_schema.columns"
                " WHERE table_schema = 'public' AND table_name = ANY(:tables)"
            ),
            params,
        )
    ).all()
    constraints = (
        await conn.execute(
            text(
                "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)"
                " FROM pg_constraint WHERE conrelid::regclass::text = ANY(:tables)"
                " OR (conrelid = 'technician_level_entries'::regclass AND conname = :fk)"
            ),
            {**params, "fk": M.LEDGER_ACTIVITY_FK},
        )
    ).all()
    indexes = (
        await conn.execute(
            text(
                "SELECT tablename, indexname, indexdef FROM pg_indexes"
                " WHERE schemaname = 'public' AND (tablename = ANY(:tables) OR indexname = :ix)"
            ),
            {**params, "ix": M.LEDGER_ACTIVITY_INDEX},
        )
    ).all()
    return {
        "columns": sorted(tuple(map(str, row)) for row in columns),
        "constraints": sorted(tuple(row) for row in constraints),
        "indexes": sorted(tuple(row) for row in indexes),
    }


async def _exists(conn: AsyncConnection, table: str) -> bool:
    return await conn.scalar(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table})


@requires_db
async def test_down_and_up_on_the_driver(engine: AsyncEngine, world: World) -> None:
    """Numa transação desfeita: a descida tira a FK e o índice do livro e as cinco tabelas; a
    subida as devolve iguais às dos modelos (colunas, restrições e índices, com os nomes) e marca
    toda OS que já existe; o passo de novo não marca nada."""
    from app.models import Ticket

    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        for title in ("Visita na Loja Exemplo", "Troca de cabo na Loja Exemplo"):
            db.add(
                Ticket(
                    title=title,
                    customer_id=uuid.UUID(world.customer_id),
                    location_id=uuid.UUID(world.location_id),
                )
            )
        await db.commit()
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            shape = await _shape(conn)
            assert len(shape["columns"]) > 40 and shape["constraints"] and shape["indexes"]
            assert await conn.scalar(text("SELECT count(*) FROM ticket_activity_backfill")) == 0

            await _on_driver(conn, M.downgrade)
            for table in TABLES:
                assert not await _exists(conn, table), table
            assert await _shape(conn) == {"columns": [], "constraints": [], "indexes": []}
            assert await _exists(conn, "technician_level_entries")

            await _on_driver(conn, M.upgrade)
            assert await _shape(conn) == shape
            marked = await conn.scalar(text("SELECT count(*) FROM ticket_activity_backfill"))
            assert marked == await conn.scalar(text("SELECT count(*) FROM tickets")) == 2
            failed = await conn.scalar(
                text("SELECT count(*) FROM ticket_activity_backfill WHERE failed_at IS NOT NULL")
            )
            assert failed == 0
            assert await _on_driver(conn, M._mark_all) == [0]
        finally:
            await transaction.rollback()
        assert await conn.scalar(text("SELECT count(*) FROM ticket_activity_backfill")) == 0


REFUSAL = (
    "O elo por pontos já foi ativado: a e2a4c6e8f0b1 não desce (o livro aponta para as atividades)"
)
ACTIVITY_SQL = (
    "INSERT INTO ticket_activities (id, ticket_id, seq, source, technician_id, result, opened_at,"
    " finished_at) VALUES (:id, :ticket, 1, 'native', :technician, 'completed',"
    " now() - interval '2 hours', now() - interval '1 hour')"
)
OPENING_ENTRY_SQL = (
    "INSERT INTO technician_level_entries (id, technician_id, seq, kind, points, balance_before,"
    " balance_after, tier_after, opening_count, reason, occurrence)"
    " VALUES (:id, :technician, 1, 'opening', 0, 0, 0, 'bronze', 0, 'Abertura pelo histórico',"
    " :occurrence)"
)
COMPLETION_ENTRY_SQL = (
    "INSERT INTO technician_level_entries (id, technician_id, seq, kind, points, balance_before,"
    " balance_after, tier_before, tier_after, ticket_id, activity_id, reason, occurrence)"
    " VALUES (:id, :technician, 2, 'completion', 7, 0, 7, 'bronze', 'bronze', :ticket, :activity,"
    " 'Atendimento concluído: OS-000123 · atividade 1', :occurrence)"
)
OPENING_RECORD_SQL = (
    "INSERT INTO level_openings (id, activated_at, activated_by_id, cutoff_at, fingerprint, rules,"
    " totals, technicians) VALUES (:id, now(), :by, now(), '0123456789abcdef', '{}', '{}', '[]')"
)


async def _refused(conn: AsyncConnection, shape: dict[str, Any]) -> None:
    """A descida recusa com a frase do contrato antes de apagar qualquer coisa."""
    with pytest.raises(RuntimeError) as refusal:
        await _on_driver(conn, M.downgrade)
    assert str(refusal.value) == REFUSAL == M.REFUSAL
    assert await _shape(conn) == shape


@requires_db
async def test_down_refuses_after_activation(engine: AsyncEngine, world: World) -> None:
    """Depois da ativação não há volta (numa transação desfeita): com a abertura registrada (linha
    em level_openings) ou com um lançamento do livro que aponta para uma atividade, a descida recusa
    antes de apagar qualquer coisa, e as cinco tabelas, a FK e o índice do livro continuam lá. A
    atividade gravada e o lançamento sem atividade não seguram: sem as duas coisas, desce e sobe
    como antes, e o livro fica com o lançamento dele."""
    from app.models import Ticket

    alfa = world.tech.user.id
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        ticket = Ticket(
            title="Visita na Loja Exemplo",
            customer_id=uuid.UUID(world.customer_id),
            location_id=uuid.UUID(world.location_id),
        )
        db.add(ticket)
        await db.commit()
    activity = uuid.uuid4()
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            await conn.execute(
                text(ACTIVITY_SQL), {"id": activity, "ticket": ticket.id, "technician": alfa}
            )
            await conn.execute(
                text(OPENING_ENTRY_SQL),
                {"id": uuid.uuid4(), "technician": alfa, "occurrence": f"opening:{alfa}"},
            )
            shape = await _shape(conn)

            opened = await conn.begin_nested()
            await conn.execute(
                text(OPENING_RECORD_SQL), {"id": uuid.uuid4(), "by": world.supervisor.user.id}
            )
            await _refused(conn, shape)
            await opened.rollback()

            gained = await conn.begin_nested()
            await conn.execute(
                text(COMPLETION_ENTRY_SQL),
                {
                    "id": uuid.uuid4(),
                    "technician": alfa,
                    "ticket": ticket.id,
                    "activity": activity,
                    "occurrence": f"completion:{activity}:{alfa}",
                },
            )
            await _refused(conn, shape)
            await gained.rollback()

            await _on_driver(conn, M.downgrade)
            for table in TABLES:
                assert not await _exists(conn, table), table
            entries = await conn.scalar(text("SELECT count(*) FROM technician_level_entries"))
            assert entries == 1
            await _on_driver(conn, M.upgrade)
            assert await _shape(conn) == shape
        finally:
            await transaction.rollback()
