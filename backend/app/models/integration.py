"""Chaves da API de integração no formato do "Criar OS" do Field Control (POST /orders).

A chave inteira só aparece uma vez, na criação (services/integration.py): o banco guarda o sha256
dela (`key_hash`, único) e o começo (`prefix`, para a tela reconhecer). Revogada não volta. Quem
criou a chave é o autor das OS que ela abre: deixou de ser administrador ativo, a chave para.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UUIDPrimaryKey, created_at_column
from app.models.user import User

# Tamanhos das colunas (a migração f4a6c8e0b2d5 tem cópias; tests/test_integration_orders.py
# confere).
KEY_NAME_MAX = 80
KEY_PREFIX_MAX = 16
KEY_HASH_LENGTH = 64


class IntegrationKey(UUIDPrimaryKey, Base):
    __tablename__ = "integration_keys"

    name: Mapped[str] = mapped_column(String(KEY_NAME_MAX))
    # O começo da chave (os 12 primeiros caracteres), para a tela.
    prefix: Mapped[str] = mapped_column(String(KEY_PREFIX_MAX))
    # sha256 da chave inteira, em hexadecimal: a busca da rota é por ele.
    key_hash: Mapped[str] = mapped_column(String(KEY_HASH_LENGTH), unique=True)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_column()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_by: Mapped[User | None] = relationship(lazy="selectin")
