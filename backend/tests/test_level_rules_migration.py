"""Migração das regras do elo por pontos (d9e1f3a5b7c2): a cadeia, as cópias do código (o documento
das regras, o 1º histórico com os textos, os checks e o SQL do gatilho) e, no banco de teste, o
passo de dados de verdade (asyncpg, como o alembic roda) numa transação desfeita: grava as regras e
o 1º histórico uma vez e, rodando de novo, não duplica. O gatilho está em pg_trigger.

O banco de teste nasce dos modelos: as duas tabelas e o gatilho (event after_create) já existem,
sem a linha level.rules e sem histórico.
"""

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from tests.conftest import requires_db

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = BACKEND / "alembic" / "versions" / "20261127_d9e1f3a5b7c2_regras_do_elo_por_pontos.py"


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("regras_do_elo_por_pontos", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _migration()


# ------------------------------------------------------------------ cadeia e cópias


def test_revision_follows_the_head() -> None:
    """A cadeia: d9e1f3a5b7c2 vem depois de c8f2a4e6b0d3 (a Entrega 2) e está no caminho do head
    único (as migrações seguintes vêm depois dela)."""
    config = Config()
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    script = ScriptDirectory.from_config(config)
    [head] = script.get_heads()
    chain = [revision.revision for revision in script.walk_revisions("base", head)]
    assert "d9e1f3a5b7c2" in chain
    assert chain.index("d9e1f3a5b7c2") < chain.index("c8f2a4e6b0d3")  # do head para a base
    revision = script.get_revision("d9e1f3a5b7c2")
    assert revision is not None and revision.down_revision == "c8f2a4e6b0d3"
    assert (M.revision, M.down_revision) == ("d9e1f3a5b7c2", "c8f2a4e6b0d3")
    source = MIGRATION.read_text(encoding="utf-8")
    assert "from app" not in source and "import app" not in source


def test_copies_match_the_app() -> None:
    """As cópias da migração seguem o código (ela não importa app.*): o documento das regras, o 1º
    histórico e os textos de cada regra, o SQL da função e do gatilho, e os checks."""
    from app.main import CONSTRAINT_MESSAGES
    from app.models import TechnicianLevelEntry, level_points
    from app.schemas.level_rules import RULE_KEYS
    from app.services import level_rules

    assert M.SETTING_KEY == level_rules.SETTING_KEY == "level.rules"
    assert M.SEED_NOTE == level_rules.SEED_NOTE == "Sugestões do QA e padrões, a validar"
    assert M.RULE_KEYS == RULE_KEYS
    assert M.QA_VALUES == level_rules.QA_VALUES
    assert M.DEFAULT_VALUES == level_rules.DEFAULT_VALUES
    assert M.default_doc() == level_rules.default_doc()
    assert M.seed_changes() == level_rules.seed_changes()
    values = level_rules.values_of(level_rules.default_doc())
    for key, shown in M.SEED_TEXTS.items():
        if key == "confirmers":
            assert shown == level_rules.default_confirmers_text()
        else:
            assert shown == level_rules.value_text(key, values), key
    assert [change["item"] for change in M.seed_changes()] == [
        "count_bands",
        "points_bands",
        "opening_bonus",
        "abandonment_loss",
        "rework_loss",
        "confirmers",
        "app_reasons",
    ]
    # Cópia nova a cada chamada (a migração grava o documento, nunca a constante).
    doc = M.default_doc()
    doc["items"]["points_bands"]["value"]["gold"] = 1
    assert M.QA_VALUES["points_bands"]["gold"] == 1401

    assert M.IMMUTABLE_FUNCTION_SQL == level_points.IMMUTABLE_FUNCTION_SQL
    assert M.IMMUTABLE_TRIGGER_SQL == level_points.IMMUTABLE_TRIGGER_SQL
    assert level_points.IMMUTABLE_MESSAGE in M.IMMUTABLE_FUNCTION_SQL
    assert f"CONSTRAINT = '{level_points.IMMUTABLE}'" in M.IMMUTABLE_FUNCTION_SQL
    assert "BEFORE UPDATE OR DELETE ON technician_level_entries" in M.IMMUTABLE_TRIGGER_SQL
    assert CONSTRAINT_MESSAGES[level_points.IMMUTABLE] == level_points.IMMUTABLE_MESSAGE
    assert M.CHECKS == level_points.CHECKS
    table = TechnicianLevelEntry.__table__
    names = {constraint.name for constraint in table.constraints}
    assert {f"ck_technician_level_entries_{name}" for name in M.CHECKS} <= names
    assert {
        "uq_technician_level_entries_seq",
        "uq_technician_level_entries_occurrence",
        "uq_technician_level_entries_reverses_id",
    } <= names
    for name in ("seq", "occurrence", "reverses_id"):
        assert f"uq_technician_level_entries_{name}" in CONSTRAINT_MESSAGES
    assert table.c.occurrence.type.length == 160
    assert table.c.kind.type.length == 32


# ------------------------------------------------------------------ banco


def _run(sync_conn: Any, steps: list[Any], out: list[Any]) -> None:
    with Operations.context(MigrationContext.configure(sync_conn)):
        out.extend(step() for step in steps)


async def _on_driver(conn: AsyncConnection, *steps: Any) -> list[Any]:
    out: list[Any] = []
    await conn.run_sync(_run, list(steps), out)
    return out


@requires_db
async def test_seed_runs_once_on_the_driver(engine: AsyncEngine) -> None:
    """O passo de dados de verdade numa transação desfeita: grava as regras (as sugestões do QA a
    validar e as pendentes vazias) e o 1º histórico (Sistema, "Sugestões do QA e padrões, a
    validar"); rodar de novo não grava nada nem duplica o histórico."""
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            assert await _on_driver(conn, M._seed, M._seed) == [1, 0]
            rows = (
                await conn.execute(
                    text("SELECT key, value, updated_by_id FROM system_settings WHERE key = :k"),
                    {"k": M.SETTING_KEY},
                )
            ).all()
            assert len(rows) == 1
            [(key, value, updated_by)] = rows
            assert (key, updated_by) == ("level.rules", None)
            assert value == M.default_doc()
            assert value["version"] == 1 and value["activated_at"] is None
            changes = (
                await conn.execute(
                    text("SELECT actor_id, action, changes, note FROM level_rule_changes")
                )
            ).all()
            assert changes == [(None, "seed", M.seed_changes(), M.SEED_NOTE)]
            # O documento gravado é o que o serviço lê (nada aprovado, nada ativo).
            from app.services import level_rules

            doc = level_rules.normalize(value)
            assert doc == level_rules.default_doc()
            assert level_rules.effective(doc) == {}
            assert not level_rules.is_active(doc)
        finally:
            await transaction.rollback()
        assert await conn.scalar(text("SELECT count(*) FROM level_rule_changes")) == 0


@requires_db
async def test_immutable_trigger_is_installed(engine: AsyncEngine) -> None:
    """O gatilho de linha BEFORE UPDATE OR DELETE e a função (o banco dos testes os cria pelo
    event after_create dos modelos, com o mesmo SQL da migração)."""
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT tgname, tgtype, tgenabled::text, pg_get_triggerdef(oid)"
                    " FROM pg_trigger WHERE tgrelid = 'technician_level_entries'::regclass"
                    " AND NOT tgisinternal"
                )
            )
        ).all()
        assert len(rows) == 1
        [(name, kind, enabled, definition)] = rows
        assert name == "technician_level_entries_immutable"
        # ROW (1) + BEFORE (2) + DELETE (8) + UPDATE (16): nem INSERT, nem TRUNCATE; ligado ("O").
        assert kind == 27 and enabled == "O"
        assert "BEFORE DELETE OR UPDATE" in definition and "FOR EACH ROW" in definition
        assert "EXECUTE FUNCTION technician_level_entries_immutable()" in definition
        assert (
            await conn.scalar(
                text("SELECT count(*) FROM pg_proc WHERE proname = :n"),
                {"n": "technician_level_entries_immutable"},
            )
            == 1
        )
