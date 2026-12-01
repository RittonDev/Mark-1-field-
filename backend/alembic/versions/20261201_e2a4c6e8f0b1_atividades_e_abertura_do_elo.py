"""Atividades da OS e abertura do elo por pontos (Elo, Etapa 2)

- ticket_activities: a atividade (a visita) da OS, na ordem (uq_ticket_activities_ticket_seq), com
  o técnico, os auxiliares, o combinado e quando ele foi gravado, a saída, a chegada (com quem a
  marcou e a distância), o fim, o resultado, o motivo da improdutiva, a correção do técnico e a dos
  horários. Uma em aberto por OS (uq_ticket_activities_open, índice único parcial) e os checks
  ck_ticket_activities_* (em aberto ⇔ sem fim, seq ≥ 1, chegada com a fonte, combinado com o
  carimbo). FKs de usuário SET NULL, a da OS CASCADE.
- ticket_activity_backfill: as marcas do histórico. Dados: TODA OS que já existe ganha a marca
  (INSERT ... ON CONFLICT DO NOTHING); o job "Atividades do histórico" monta as atividades em lotes
  depois da subida, e a 1ª escrita numa OS marcada monta antes de gravar.
- level_opening_reviews, level_openings e level_opening_records: a abertura do elo pelo histórico
  (revisões, o registro da ativação, um só, e os atendimentos registrados).
- O livro de pontos ganha o índice de activity_id e a FK para ticket_activities (RESTRICT, nome
  escrito): com o livro vazio, entra na hora; com linhas, a validação é só leitura.

Cópias (não importar app.* numa migração): os checks e o predicado do índice parcial de
models/ticket_activity, os checks de models/level_opening e o nome da FK de models/level_points.
tests/test_activities_migration.py confere. Todos os nomes de restrição vão escritos (o passo também
roda sem a convenção do env.py).

O downgrade tira a FK e o índice do livro e apaga as tabelas na ordem inversa, só antes da ativação
(as atividades gravadas pelos ganchos e as revisões da abertura se perdem, e a nova subida remonta
pelo histórico). Depois da ativação (uma linha em level_openings ou um lançamento do livro com
activity_id), recusa com RuntimeError antes de apagar qualquer coisa.

Revision ID: e2a4c6e8f0b1
Revises: d9e1f3a5b7c2
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e2a4c6e8f0b1"
down_revision: str | None = "d9e1f3a5b7c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
UUID = postgresql.UUID(as_uuid=True)

# ------------------------------------------------------------------ cópias dos modelos

# models/ticket_activity
OPEN_INDEX = "uq_ticket_activities_open"
OPEN_WHERE = "result = 'open'"
ACTIVITY_CHECKS: dict[str, str] = {
    "finished": "(result = 'open') = (finished_at IS NULL)",
    "seq": "seq >= 1",
    "arrival": "(arrived_at IS NULL) = (arrival_source IS NULL)",
    "schedule_set": "(scheduled_start IS NULL) = (scheduled_set_at IS NULL)",
}
# models/level_opening
REVIEW_CHECKS: dict[str, str] = {
    "technician": "decision = 'count' OR technician_id IS NULL",
    "reason": "length(btrim(reason)) > 0",
}
OPENING_CHECKS: dict[str, str] = {
    "singleton": "singleton",
}
# models/level_points
LEDGER = "technician_level_entries"
LEDGER_ACTIVITY_INDEX = "ix_technician_level_entries_activity_id"
LEDGER_ACTIVITY_FK = "fk_technician_level_entries_activity_id_ticket_activities"

# ------------------------------------------------------------------ passo de dados

MARK_ALL = sa.text(
    "INSERT INTO ticket_activity_backfill (ticket_id, created_at)"
    " SELECT id, now() FROM tickets ON CONFLICT DO NOTHING"
)


def _mark_all() -> int:
    """Toda OS que já existe ganha a marca do histórico. Rodar de novo não marca nada (0)."""
    result = op.get_bind().execute(MARK_ALL)
    return max(result.rowcount or 0, 0)


# A descida recusa depois da ativação do elo: a abertura registrada ou um lançamento do livro que
# aponta para uma atividade.
ACTIVATED = sa.text(
    "SELECT EXISTS (SELECT 1 FROM level_openings)"
    f" OR EXISTS (SELECT 1 FROM {LEDGER} WHERE activity_id IS NOT NULL)"
)
REFUSAL = (
    "O elo por pontos já foi ativado: a e2a4c6e8f0b1 não desce (o livro aponta para as atividades)"
)


# ------------------------------------------------------------------ colunas comuns


def _moment(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _user_fk(table: str, column: str, ondelete: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(
        column,
        UUID,
        sa.ForeignKey("users.id", ondelete=ondelete, name=op.f(f"fk_{table}_{column}_users")),
        nullable=nullable,
    )


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


# ------------------------------------------------------------------ upgrade / downgrade


def upgrade() -> None:
    table = "ticket_activities"
    op.create_table(
        table,
        sa.Column("id", UUID, nullable=False),
        sa.Column(
            "ticket_id",
            UUID,
            sa.ForeignKey(
                "tickets.id",
                ondelete="CASCADE",
                name=op.f("fk_ticket_activities_ticket_id_tickets"),
            ),
            nullable=False,
        ),
        sa.Column("seq", sa.SmallInteger(), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("external_ref", sa.String(length=80), nullable=True),
        _user_fk(table, "technician_id", "SET NULL"),
        sa.Column("technician_name", sa.String(length=160), nullable=True),
        sa.Column(
            "helper_ids",
            postgresql.ARRAY(UUID),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        _moment("scheduled_start"),
        _moment("scheduled_end"),
        _moment("scheduled_set_at"),
        _moment("en_route_at"),
        _moment("en_route_declared_at"),
        _moment("arrived_at"),
        _moment("arrived_declared_at"),
        sa.Column("arrival_source", sa.String(length=32), nullable=True),
        sa.Column("arrival_distance_m", sa.Integer(), nullable=True),
        _moment("finished_at"),
        _moment("finished_declared_at"),
        sa.Column("result", sa.String(length=32), nullable=False),
        sa.Column(
            "reason_id",
            UUID,
            sa.ForeignKey(
                "unproductive_reasons.id",
                ondelete="SET NULL",
                name=op.f("fk_ticket_activities_reason_id_unproductive_reasons"),
            ),
            nullable=True,
        ),
        sa.Column("reason", sa.String(length=160), nullable=True),
        _moment("opened_at", nullable=False),
        _user_fk(table, "corrected_from_id", "SET NULL"),
        _moment("corrected_at"),
        _user_fk(table, "corrected_by_id", "SET NULL"),
        sa.Column("times_corrected", JSONB, nullable=True),
        _moment("times_corrected_at"),
        _user_fk(table, "times_corrected_by_id", "SET NULL"),
        _created_at(),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ticket_activities")),
        sa.UniqueConstraint("ticket_id", "seq", name=op.f("uq_ticket_activities_ticket_seq")),
        *(
            sa.CheckConstraint(sql, name=op.f(f"ck_ticket_activities_{name}"))
            for name, sql in ACTIVITY_CHECKS.items()
        ),
    )
    op.create_index(op.f("ix_ticket_activities_technician_id"), table, ["technician_id"])
    op.create_index(
        OPEN_INDEX, table, ["ticket_id"], unique=True, postgresql_where=sa.text(OPEN_WHERE)
    )

    op.create_table(
        "ticket_activity_backfill",
        sa.Column(
            "ticket_id",
            UUID,
            sa.ForeignKey(
                "tickets.id",
                ondelete="CASCADE",
                name=op.f("fk_ticket_activity_backfill_ticket_id_tickets"),
            ),
            nullable=False,
        ),
        _created_at(),
        _moment("failed_at"),
        sa.Column("error", sa.String(length=200), nullable=True),
        sa.PrimaryKeyConstraint("ticket_id", name=op.f("pk_ticket_activity_backfill")),
    )
    _mark_all()

    table = "level_opening_reviews"
    op.create_table(
        table,
        sa.Column(
            "activity_id",
            UUID,
            sa.ForeignKey(
                "ticket_activities.id",
                ondelete="CASCADE",
                name=op.f("fk_level_opening_reviews_activity_id_ticket_activities"),
            ),
            nullable=False,
        ),
        sa.Column("decision", sa.String(length=32), nullable=False),
        _user_fk(table, "technician_id", "RESTRICT"),
        sa.Column("kind", sa.String(length=32), nullable=True),
        sa.Column("activity_technician_id", UUID, nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        _user_fk(table, "decided_by_id", "RESTRICT", nullable=False),
        _moment("decided_at", nullable=False),
        sa.PrimaryKeyConstraint("activity_id", name=op.f("pk_level_opening_reviews")),
        *(
            sa.CheckConstraint(sql, name=op.f(f"ck_level_opening_reviews_{name}"))
            for name, sql in REVIEW_CHECKS.items()
        ),
    )

    table = "level_openings"
    op.create_table(
        table,
        sa.Column("id", UUID, nullable=False),
        sa.Column("singleton", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _moment("activated_at", nullable=False),
        _user_fk(table, "activated_by_id", "RESTRICT", nullable=False),
        _moment("cutoff_at", nullable=False),
        sa.Column("fingerprint", sa.String(length=32), nullable=False),
        sa.Column("rules", JSONB, nullable=False),
        sa.Column("totals", JSONB, nullable=False),
        sa.Column("technicians", JSONB, nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_level_openings")),
        sa.UniqueConstraint("singleton", name=op.f("uq_level_openings_singleton")),
        *(
            sa.CheckConstraint(sql, name=op.f(f"ck_level_openings_{name}"))
            for name, sql in OPENING_CHECKS.items()
        ),
    )

    table = "level_opening_records"
    op.create_table(
        table,
        sa.Column(
            "activity_id",
            UUID,
            sa.ForeignKey(
                "ticket_activities.id",
                ondelete="RESTRICT",
                name=op.f("fk_level_opening_records_activity_id_ticket_activities"),
            ),
            nullable=False,
        ),
        sa.Column("ticket_id", UUID, nullable=False),
        _user_fk(table, "technician_id", "SET NULL"),
        _user_fk(table, "credited_id", "RESTRICT"),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=True),
        _moment("finished_at", nullable=False),
        sa.PrimaryKeyConstraint("activity_id", name=op.f("pk_level_opening_records")),
    )
    op.create_index(op.f("ix_level_opening_records_credited_id"), table, ["credited_id"])
    op.create_index(op.f("ix_level_opening_records_ticket_id"), table, ["ticket_id"])

    op.create_index(op.f(LEDGER_ACTIVITY_INDEX), LEDGER, ["activity_id"])
    op.create_foreign_key(
        op.f(LEDGER_ACTIVITY_FK),
        LEDGER,
        "ticket_activities",
        ["activity_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    # Depois da ativação não há volta: recusa antes de apagar qualquer coisa (sem isso a descida
    # passava, o livro ficava apontando para atividades que não existem e a subida seguinte falhava
    # na FK do livro, com a API sem subir).
    if op.get_bind().execute(ACTIVATED).scalar():
        raise RuntimeError(REFUSAL)
    op.drop_constraint(op.f(LEDGER_ACTIVITY_FK), LEDGER, type_="foreignkey")
    op.drop_index(op.f(LEDGER_ACTIVITY_INDEX), table_name=LEDGER)
    op.drop_index(op.f("ix_level_opening_records_ticket_id"), table_name="level_opening_records")
    op.drop_index(op.f("ix_level_opening_records_credited_id"), table_name="level_opening_records")
    op.drop_table("level_opening_records")
    op.drop_table("level_openings")
    op.drop_table("level_opening_reviews")
    op.drop_table("ticket_activity_backfill")
    op.drop_index(OPEN_INDEX, table_name="ticket_activities")
    op.drop_index(op.f("ix_ticket_activities_technician_id"), table_name="ticket_activities")
    op.drop_table("ticket_activities")
