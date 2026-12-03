"""Migração da integração no formato do Field Control (f4a6c8e0b2d5): a cadeia, as cópias do código
e, no banco de teste, a descida e a subida de verdade numa transação desfeita (o DDL do Postgres é
transacional): as tabelas novas, as colunas novas de tickets e locations e os índices voltam iguais
aos dos modelos, e nada do que já existia muda.

O banco de teste nasce dos modelos (as tabelas e as colunas novas já existem)."""

import importlib.util
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, async_sessionmaker

from tests.conftest import World, requires_db

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = (
    BACKEND
    / "alembic"
    / "versions"
    / "20261201_f4a6c8e0b2d5_integracao_no_formato_do_field_control.py"
)
NEW_TABLES = ("integration_keys", "service_agreements", "task_types")
CHANGED_TABLES = ("tickets", "locations")
NEW_TICKET_COLUMNS = {
    "deadline_at",
    "external_id",
    "latitude",
    "longitude",
    "service_agreement_id",
    "task_type_id",
    "request_ticket_id",
}


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("integracao_field_control", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _migration()


def test_revision_follows_the_activities() -> None:
    """f4a6c8e0b2d5 vem depois de e2a4c6e8f0b1 (atividades e abertura do elo) e é o head; a
    migração não importa app.*."""
    config = Config()
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["f4a6c8e0b2d5"]
    revision = script.get_revision("f4a6c8e0b2d5")
    assert revision is not None and revision.down_revision == "e2a4c6e8f0b1"
    assert (M.revision, M.down_revision) == ("f4a6c8e0b2d5", "e2a4c6e8f0b1")
    source = MIGRATION.read_text(encoding="utf-8")
    assert "from app" not in source and "import app" not in source


def test_copies_match_the_app() -> None:
    from app.models import (
        IntegrationKey,
        Location,
        ServiceAgreement,
        TaskType,
        Ticket,
        customer,
        integration,
        ticket,
    )

    assert (M.PRIMARY_INDEX, M.PRIMARY_WHERE) == (customer.PRIMARY_INDEX, customer.PRIMARY_WHERE)
    assert (M.EXTERNAL_ID_INDEX, M.EXTERNAL_ID_WHERE, M.EXTERNAL_ID_MAX) == (
        ticket.EXTERNAL_ID_INDEX,
        ticket.EXTERNAL_ID_WHERE,
        ticket.EXTERNAL_ID_MAX,
    )
    assert (M.KEY_NAME_MAX, M.KEY_PREFIX_MAX, M.KEY_HASH_LENGTH) == (
        integration.KEY_NAME_MAX,
        integration.KEY_PREFIX_MAX,
        integration.KEY_HASH_LENGTH,
    )
    for model, where, name in (
        (Location, M.PRIMARY_WHERE, M.PRIMARY_INDEX),
        (Ticket, M.EXTERNAL_ID_WHERE, M.EXTERNAL_ID_INDEX),
    ):
        [index] = [i for i in model.__table__.indexes if i.name == name]
        assert index.unique and str(index.dialect_options["postgresql"]["where"]) == where
    assert M.REQUEST_INDEX in {i.name for i in Ticket.__table__.indexes}
    keys = IntegrationKey.__table__
    assert keys.c.name.type.length == M.KEY_NAME_MAX
    assert keys.c.prefix.type.length == M.KEY_PREFIX_MAX
    assert keys.c.key_hash.type.length == M.KEY_HASH_LENGTH
    for model in (ServiceAgreement, TaskType):
        assert model.__table__.c.name.type.length == M.CATALOG_NAME_MAX
        assert model.__tablename__ in M.CATALOGS
    assert set(M.TICKET_FKS) | {"deadline_at", "external_id", "latitude", "longitude"} == (
        NEW_TICKET_COLUMNS
    )
    for column, target in M.TICKET_FKS.items():
        [fk] = list(Ticket.__table__.c[column].foreign_keys)
        assert fk.column.table.name == target and fk.ondelete == "SET NULL"


# ------------------------------------------------------------------ banco


def _run(sync_conn: Any, steps: list[Any], out: list[Any]) -> None:
    with Operations.context(MigrationContext.configure(sync_conn)):
        out.extend(step() for step in steps)


async def _on_driver(conn: AsyncConnection, *steps: Any) -> list[Any]:
    out: list[Any] = []
    await conn.run_sync(_run, list(steps), out)
    return out


async def _shape(conn: AsyncConnection, tables: tuple[str, ...]) -> dict[str, Any]:
    params = {"tables": list(tables)}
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
            ),
            params,
        )
    ).all()
    indexes = (
        await conn.execute(
            text(
                "SELECT tablename, indexname, indexdef FROM pg_indexes"
                " WHERE schemaname = 'public' AND tablename = ANY(:tables)"
            ),
            params,
        )
    ).all()
    return {
        "columns": sorted(tuple(map(str, row)) for row in columns),
        "constraints": sorted(tuple(row) for row in constraints),
        "indexes": sorted(tuple(row) for row in indexes),
    }


@requires_db
async def test_down_and_up_on_the_driver(engine: AsyncEngine, world: World) -> None:
    """Numa transação desfeita: a descida tira as três tabelas, as colunas novas de tickets e o
    local principal, sem mexer no resto das duas tabelas; a subida devolve tudo igual aos modelos
    (com os nomes das restrições e dos índices), com as OS e os locais que já existiam."""
    from app.models import Ticket

    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        db.add(
            Ticket(
                title="Visita na Loja Exemplo",
                customer_id=uuid.UUID(world.customer_id),
                location_id=uuid.UUID(world.location_id),
            )
        )
        await db.commit()
    tables = NEW_TABLES + CHANGED_TABLES
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            shape = await _shape(conn, tables)
            names = {row[1] for row in shape["columns"] if row[0] == "tickets"}
            assert names >= NEW_TICKET_COLUMNS

            await _on_driver(conn, M.downgrade)
            down = await _shape(conn, tables)
            assert {row[0] for row in down["columns"]} == set(CHANGED_TABLES)
            down_ticket_columns = {row[1] for row in down["columns"] if row[0] == "tickets"}
            assert not (NEW_TICKET_COLUMNS & down_ticket_columns)
            assert down_ticket_columns == names - NEW_TICKET_COLUMNS
            location_columns = {row[1] for row in down["columns"] if row[0] == "locations"}
            assert "is_primary" not in location_columns
            index_names = {row[1] for row in down["indexes"]}
            assert not ({M.PRIMARY_INDEX, M.EXTERNAL_ID_INDEX, M.REQUEST_INDEX} & index_names)
            # O que já existia fica: as OS e os locais, e as outras colunas das duas tabelas iguais.
            added = {("tickets", name) for name in NEW_TICKET_COLUMNS}
            added.add(("locations", "is_primary"))
            kept = [
                row
                for row in shape["columns"]
                if row[0] in CHANGED_TABLES and (row[0], row[1]) not in added
            ]
            assert down["columns"] == kept
            assert await conn.scalar(text("SELECT count(*) FROM tickets")) == 1
            assert await conn.scalar(text("SELECT count(*) FROM locations")) == 1

            await _on_driver(conn, M.upgrade)
            assert await _shape(conn, tables) == shape
            primary = await conn.scalar(text("SELECT is_primary FROM locations"))
            assert primary is False
        finally:
            await transaction.rollback()
