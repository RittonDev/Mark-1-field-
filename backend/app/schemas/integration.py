"""Integração no formato do "Criar OS" do Field Control (2026-12-01): a administração da API
(liga/desliga e chaves, só o administrador) e os cadastros mínimos de Configurações (acordos de
atendimento e tipos de atividade). O corpo e a resposta de POST /orders estão em
services/integration_orders.py (formato do Field Control, com os nomes em camelCase)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import ORMModel, Ref


def _one_line(value: str) -> str:
    """Nome sem espaços sobrando nas pontas e no meio."""
    return " ".join(value.split())


class IntegrationKeyOut(ORMModel):
    id: uuid.UUID
    name: str
    # O começo da chave (os 12 primeiros caracteres): a chave inteira não volta mais.
    prefix: str
    created_at: datetime
    created_by: Ref | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class IntegrationOut(BaseModel):
    enabled: bool
    keys: list[IntegrationKeyOut]


class IntegrationUpdate(BaseModel):
    enabled: bool


class IntegrationKeyCreate(BaseModel):
    name: str = Field(min_length=3, max_length=80)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = _one_line(value)
        if len(value) < 3:
            raise ValueError("Informe um nome com pelo menos 3 caracteres")
        return value


class IntegrationKeyCreated(BaseModel):
    """A chave nova: `secret` é a chave inteira e só aparece aqui."""

    key: IntegrationKeyOut
    secret: str


class IntegrationCatalogOut(ORMModel):
    """Acordo de atendimento ou tipo de atividade."""

    id: uuid.UUID
    name: str
    is_active: bool


class IntegrationCatalogCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = _one_line(value)
        if len(value) < 2:
            raise ValueError("Informe um nome com pelo menos 2 caracteres")
        return value


class IntegrationCatalogUpdate(BaseModel):
    """Só o que vier muda (null é ignorado): renomear ou desativar/reativar."""

    name: str | None = Field(default=None, min_length=2, max_length=160)
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = _one_line(value)
        if len(value) < 2:
            raise ValueError("Informe um nome com pelo menos 2 caracteres")
        return value
