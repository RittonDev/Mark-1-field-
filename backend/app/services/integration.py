"""API de integração no formato do "Criar OS" do Field Control: liga/desliga, chaves, limite por
chave e os cadastros mínimos (acordos de atendimento e tipos de atividade).

- Ligada/desligada: system_settings `integration.enabled` = {"enabled": bool}; sem linha (ou outro
  formato), desligada.
- Chave: `mfk_` + secrets.token_urlsafe(32). A chave inteira só volta na criação; o banco guarda o
  sha256 (hex) e os 12 primeiros caracteres. A rota procura pelo hash; a chave nunca vai para o log.
  Revogada não volta.
- Limite: 100 pedidos por minuto por chave (janela fixa no estado efêmero, core/ephemeral.py: o
  Redis com REDIS_URL, a memória do processo sem ele), com as contagens para os cabeçalhos
  RateLimit-Limit, RateLimit-Remaining e RateLimit-Reset (segundos).
- Acordos de atendimento e tipos de atividade: nome (2 a 160, sem repetir, sem diferença de acento
  ou maiúsculas; o índice único do nome exato fica de reserva) e ativo. Sem exclusão.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ephemeral
from app.db.base import utcnow
from app.models import IntegrationKey, ServiceAgreement, SystemSetting, TaskType, User
from app.schemas.integration import IntegrationCatalogUpdate
from app.services.errors import CodedError, NotFound
from app.services.technician_regions import fold_sql, fold_text

SETTING_KEY = "integration.enabled"
SECRET_PREFIX = "mfk_"
# O começo da chave que a tela mostra.
PREFIX_LENGTH = 12
RATE_LIMIT = 100
RATE_WINDOW = 60
_RATE_KEY = "maxxchamados:rate:integration:"

KEY_NOT_FOUND = "Chave não encontrada"


# ------------------------------------------------------------------ liga/desliga


async def is_enabled(db: AsyncSession) -> bool:
    setting = await db.get(SystemSetting, SETTING_KEY)
    value = setting.value if setting is not None else None
    return isinstance(value, dict) and value.get("enabled") is True


async def set_enabled(db: AsyncSession, enabled: bool, actor: User) -> None:
    setting = await db.get(SystemSetting, SETTING_KEY)
    if setting is None:
        setting = SystemSetting(key=SETTING_KEY)
        db.add(setting)
    setting.value = {"enabled": enabled}
    setting.updated_by_id = actor.id
    await db.flush()


# ------------------------------------------------------------------ chaves


def hash_key(secret: str) -> str:
    """sha256 da chave inteira, em hexadecimal (o `key_hash` do banco)."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


async def list_keys(db: AsyncSession) -> list[IntegrationKey]:
    """As chaves, das mais novas para as mais antigas (as revogadas também)."""
    return list(
        await db.scalars(
            select(IntegrationKey).order_by(
                IntegrationKey.created_at.desc(), IntegrationKey.id.desc()
            )
        )
    )


async def create_key(db: AsyncSession, name: str, actor: User) -> tuple[IntegrationKey, str]:
    """A chave nova e a chave inteira (que não volta mais)."""
    secret = SECRET_PREFIX + secrets.token_urlsafe(32)
    key = IntegrationKey(
        name=name,
        prefix=secret[:PREFIX_LENGTH],
        key_hash=hash_key(secret),
        created_by_id=actor.id,
        created_at=utcnow(),
    )
    db.add(key)
    await db.flush()
    return key, secret


async def get_key(db: AsyncSession, key_id: uuid.UUID) -> IntegrationKey:
    key = await db.scalar(
        select(IntegrationKey)
        .where(IntegrationKey.id == key_id)
        .execution_options(populate_existing=True)
    )
    if key is None:
        raise NotFound(KEY_NOT_FOUND)
    return key


async def revoke_key(db: AsyncSession, key_id: uuid.UUID) -> IntegrationKey:
    """Revoga (a revogada fica como está: não volta)."""
    key = await get_key(db, key_id)
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        await db.flush()
    return key


async def find_key(db: AsyncSession, secret: str) -> IntegrationKey | None:
    """A chave pelo hash, se existe e não foi revogada."""
    key = await db.scalar(select(IntegrationKey).where(IntegrationKey.key_hash == hash_key(secret)))
    if key is None or key.revoked_at is not None:
        return None
    return key


async def touch_key(db: AsyncSession, key: IntegrationKey) -> None:
    """Grava o último uso (sem mexer no resto da chave)."""
    now = utcnow()
    await db.execute(
        update(IntegrationKey)
        .where(IntegrationKey.id == key.id)
        .values(last_used_at=now)
        .execution_options(synchronize_session=False)
    )
    key.last_used_at = now


# ------------------------------------------------------------------ limite por chave


@dataclass(frozen=True)
class RateState:
    """A contagem da janela: o limite, quantos pedidos ainda cabem e os segundos até a janela
    acabar."""

    limit: int
    remaining: int
    reset: int

    def headers(self) -> dict[str, str]:
        return {
            "RateLimit-Limit": str(self.limit),
            "RateLimit-Remaining": str(self.remaining),
            "RateLimit-Reset": str(self.reset),
        }


async def count_request(key_id: uuid.UUID) -> tuple[RateState, bool]:
    """Conta o pedido na janela da chave; devolve a contagem e se passou do limite."""
    count, ttl = await ephemeral.incr(f"{_RATE_KEY}{key_id}", RATE_WINDOW)
    state = RateState(RATE_LIMIT, max(0, RATE_LIMIT - count), max(1, ttl))
    return state, count > RATE_LIMIT


async def peek(key_id: uuid.UUID) -> RateState:
    """A contagem sem somar (as respostas da chave válida que param antes do limite)."""
    count, ttl = await ephemeral.count(f"{_RATE_KEY}{key_id}")
    return RateState(RATE_LIMIT, max(0, RATE_LIMIT - count), ttl or RATE_WINDOW)


# ------------------------------------------------------------------ cadastros mínimos

CatalogModel = type[ServiceAgreement] | type[TaskType]

NAME_TAKEN = {
    ServiceAgreement: "Já existe um acordo de atendimento com este nome",
    TaskType: "Já existe um tipo de atividade com este nome",
}
NOT_FOUND = {
    ServiceAgreement: "Acordo de atendimento não encontrado",
    TaskType: "Tipo de atividade não encontrado",
}


async def list_catalog(
    db: AsyncSession, model: CatalogModel, q: str | None, include_inactive: bool
) -> list[ServiceAgreement | TaskType]:
    """Por nome; `q` acha parte do nome sem diferença de acento ou maiúsculas; sem
    `include_inactive`, só os ativos."""
    stmt = select(model).order_by(model.name, model.id)
    if not include_inactive:
        stmt = stmt.where(model.is_active.is_(True))
    term = fold_text(q)
    if term:
        stmt = stmt.where(fold_sql(model.name).contains(term, autoescape=True))
    return list(await db.scalars(stmt))


async def _check_name(
    db: AsyncSession, model: CatalogModel, name: str, self_id: uuid.UUID | None
) -> None:
    stmt = select(model.id).where(fold_sql(model.name) == fold_text(name))
    if self_id is not None:
        stmt = stmt.where(model.id != self_id)
    if await db.scalar(stmt.limit(1)) is not None:
        raise CodedError(NAME_TAKEN[model], "CATALOG_NAME_TAKEN", status_code=409)


async def get_catalog(
    db: AsyncSession, model: CatalogModel, item_id: uuid.UUID
) -> ServiceAgreement | TaskType:
    item = await db.get(model, item_id)
    if item is None:
        raise NotFound(NOT_FOUND[model])
    return item


async def create_catalog(
    db: AsyncSession, model: CatalogModel, name: str
) -> ServiceAgreement | TaskType:
    await _check_name(db, model, name, None)
    item = model(name=name, is_active=True)
    db.add(item)
    await db.flush()
    return item


async def update_catalog(
    db: AsyncSession, model: CatalogModel, item_id: uuid.UUID, data: IntegrationCatalogUpdate
) -> ServiceAgreement | TaskType:
    item = await get_catalog(db, model, item_id)
    if data.name is not None and data.name != item.name:
        await _check_name(db, model, data.name, item.id)
        item.name = data.name
    if data.is_active is not None:
        item.is_active = data.is_active
    await db.flush()
    return item
