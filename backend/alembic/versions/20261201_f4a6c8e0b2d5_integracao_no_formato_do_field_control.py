"""Integração no formato do "Criar OS" do Field Control

- integration_keys: as chaves da API (nome, começo da chave, sha256 único, quem criou, último uso e
  revogação). FK de quem criou SET NULL.
- service_agreements e task_types: os cadastros mínimos (nome único e ativo).
- locations.is_primary (padrão false) e o índice único parcial uq_locations_primary (customer_id)
  WHERE is_primary: um local principal por cliente.
- tickets: deadline_at (o "Prazo", data), external_id (até 100, único quando preenchido:
  uq_tickets_external_id), latitude e longitude da OS, service_agreement_id e task_type_id (SET
  NULL) e request_ticket_id (a solicitação do portal vinculada, SET NULL, com índice).
- Nenhuma coluna que já existe muda. O valor novo "integration" de tickets.source não pede migração
  (VARCHAR). A liga/desliga fica em system_settings (`integration.enabled`), sem linha = desligada.

Cópias (não importar app.* numa migração): os nomes e os predicados dos índices parciais e os
tamanhos das colunas (tests/test_integration_migration.py confere). Todos os nomes de restrição vão
escritos (o passo também roda sem a convenção do env.py).

O downgrade tira tudo na ordem inversa: os prazos, ids externos, coordenadas, vínculos, chaves,
acordos e tipos de atividade gravados se perdem (as OS e os locais ficam).

Revision ID: f4a6c8e0b2d5
Revises: e2a4c6e8f0b1
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f4a6c8e0b2d5"
down_revision: str | None = "e2a4c6e8f0b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)

# ------------------------------------------------------------------ cópias dos modelos

# models/customer
PRIMARY_INDEX = "uq_locations_primary"
PRIMARY_WHERE = "is_primary"
# models/ticket
EXTERNAL_ID_INDEX = "uq_tickets_external_id"
EXTERNAL_ID_WHERE = "external_id IS NOT NULL"
EXTERNAL_ID_MAX = 100
REQUEST_INDEX = "ix_tickets_request_ticket_id"
# models/integration
KEY_NAME_MAX = 80
KEY_PREFIX_MAX = 16
KEY_HASH_LENGTH = 64
# models/catalog (ServiceAgreement e TaskType)
CATALOG_NAME_MAX = 160
CATALOGS = ("service_agreements", "task_types")

# FKs novas de tickets: coluna -> tabela.
TICKET_FKS = {
    "service_agreement_id": "service_agreements",
    "task_type_id": "task_types",
    "request_ticket_id": "tickets",
}


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    for table in CATALOGS:
        op.create_table(
            table,
            sa.Column("id", UUID, nullable=False),
            sa.Column("name", sa.String(length=CATALOG_NAME_MAX), nullable=False),
            sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
            *_timestamps(),
            sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
            sa.UniqueConstraint("name", name=op.f(f"uq_{table}_name")),
        )

    op.create_table(
        "integration_keys",
        sa.Column("id", UUID, nullable=False),
        sa.Column("name", sa.String(length=KEY_NAME_MAX), nullable=False),
        sa.Column("prefix", sa.String(length=KEY_PREFIX_MAX), nullable=False),
        sa.Column("key_hash", sa.String(length=KEY_HASH_LENGTH), nullable=False),
        sa.Column(
            "created_by_id",
            UUID,
            sa.ForeignKey(
                "users.id", ondelete="SET NULL", name=op.f("fk_integration_keys_created_by_id_users")
            ),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_integration_keys")),
        sa.UniqueConstraint("key_hash", name=op.f("uq_integration_keys_key_hash")),
    )

    op.add_column(
        "locations",
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_index(
        PRIMARY_INDEX,
        "locations",
        ["customer_id"],
        unique=True,
        postgresql_where=sa.text(PRIMARY_WHERE),
    )

    op.add_column("tickets", sa.Column("deadline_at", sa.Date(), nullable=True))
    op.add_column(
        "tickets", sa.Column("external_id", sa.String(length=EXTERNAL_ID_MAX), nullable=True)
    )
    op.add_column("tickets", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("tickets", sa.Column("longitude", sa.Float(), nullable=True))
    for column, target in TICKET_FKS.items():
        op.add_column("tickets", sa.Column(column, UUID, nullable=True))
        op.create_foreign_key(
            op.f(f"fk_tickets_{column}_{target}"),
            "tickets",
            target,
            [column],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index(op.f(REQUEST_INDEX), "tickets", ["request_ticket_id"])
    op.create_index(
        EXTERNAL_ID_INDEX,
        "tickets",
        ["external_id"],
        unique=True,
        postgresql_where=sa.text(EXTERNAL_ID_WHERE),
    )


def downgrade() -> None:
    op.drop_index(EXTERNAL_ID_INDEX, table_name="tickets")
    op.drop_index(op.f(REQUEST_INDEX), table_name="tickets")
    for column, target in reversed(TICKET_FKS.items()):
        op.drop_constraint(op.f(f"fk_tickets_{column}_{target}"), "tickets", type_="foreignkey")
        op.drop_column("tickets", column)
    op.drop_column("tickets", "longitude")
    op.drop_column("tickets", "latitude")
    op.drop_column("tickets", "external_id")
    op.drop_column("tickets", "deadline_at")

    op.drop_index(PRIMARY_INDEX, table_name="locations")
    op.drop_column("locations", "is_primary")

    op.drop_table("integration_keys")
    for table in reversed(CATALOGS):
        op.drop_table(table)
