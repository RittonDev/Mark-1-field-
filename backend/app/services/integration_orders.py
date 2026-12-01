"""POST /orders: a OS no formato do "Criar OS" do Field Control (contrato em
qa/fc-integracao-contrato.md e docs/API.md, "Integração no formato do Field Control").

`read_order` confere o corpo inteiro antes de gravar e junta todos os erros que der (422
resourceValidationErr, com `reason` e `property` no formato do Field Control); `create_order` grava
pela abertura de sempre (services/tickets.create_ticket, nenhuma validação dela é pulada), com
origem "integration", sem analista (owner_id null explícito) e com quem criou a chave como autor.
As colunas novas da OS entram na mesma transação, por SQL direto (como o _touch: a versão da OS
fica a da abertura), e as respostas dos campos customizados pela gravação de respostas de sempre
(services/forms.save_partial). Os obrigatórios dos formulários não são exigidos aqui: o técnico
responde em campo.
"""

import json
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.responses import JSONResponse
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.core.config import settings
from app.core.enums import ActivityResult, TicketSource
from app.db.errors import constraint_name
from app.models import (
    Customer,
    FormTemplate,
    Location,
    ServiceAgreement,
    ServiceType,
    SlaPolicy,
    TaskType,
    Ticket,
    TicketActivity,
    TicketForm,
    User,
)
from app.models.ticket import EXTERNAL_ID_INDEX, EXTERNAL_ID_MAX
from app.schemas.forms import FormField
from app.schemas.ticket import TicketCreate, format_ticket_code
from app.services import location_primary
from app.services import tickets as tickets_svc
from app.services.errors import DomainError, ScheduleConflict, WorkflowError
from app.services.technician_regions import fold_sql, fold_text

# ------------------------------------------------------------------ erros no formato do FC

REQUIRED = "required"
INVALID = "invalid value"
NOT_FOUND = "not found"
DUPLICATED = "duplicated"

MISSING_KEY = "Chave de API ausente"
INVALID_KEY = "Chave de API inválida"
DISABLED = "Integração desligada"
CREATOR_INACTIVE = "Quem criou a chave não está mais ativo"
TOO_MANY = "Muitas requisições"
INTERNAL = "Erro interno"


class FcError(Exception):
    """Resposta de erro no formato do Field Control (só a rota de integração usa)."""

    def __init__(
        self, status_code: int, body: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        self.status_code = status_code
        self.body = body
        self.headers = dict(headers or {})
        super().__init__(str(body.get("message") or body.get("code") or status_code))

    def response(self) -> JSONResponse:
        return JSONResponse(status_code=self.status_code, content=self.body, headers=self.headers)


def fc_message(status_code: int, message: str, headers: dict[str, str] | None = None) -> FcError:
    """401, 403 e 429: `{"message"}`."""
    return FcError(status_code, {"message": message}, headers)


def issue(reason: str, prop: str, message: str) -> dict[str, Any]:
    return {"code": None, "reason": reason, "message": message, "property": prop}


def fc_validation(errors: list[dict[str, Any]]) -> FcError:
    """422 `{"code": "resourceValidationErr", "errors": [{code, reason, message, property}]}`."""
    return FcError(422, {"code": "resourceValidationErr", "errors": errors})


def plain(message: object) -> str:
    """A mensagem de hoje de uma regra da OS, sem o ponto final (o formato da integração)."""
    return str(message).strip().rstrip(".").strip()


class Issues:
    """Os erros do corpo, juntados para voltar todos de uma vez."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(self, reason: str, prop: str, message: str) -> None:
        self.items.append(issue(reason, prop, message))

    def required(self, prop: str, message: str) -> None:
        self.add(REQUIRED, prop, message)

    def invalid(self, prop: str, message: str) -> None:
        self.add(INVALID, prop, message)

    def not_found(self, prop: str, message: str) -> None:
        self.add(NOT_FOUND, prop, message)

    def duplicated(self, prop: str, message: str) -> None:
        self.add(DUPLICATED, prop, message)

    def has(self, prefix: str) -> bool:
        return any(i["property"].startswith(prefix) for i in self.items)

    def raise_if_any(self) -> None:
        if self.items:
            raise fc_validation(self.items)


# ------------------------------------------------------------------ limites e textos

DESCRIPTION_MAX = 2000
TITLE_MAX = 200
SERVICE_ADDRESS_MAX = 255
VISIT_NOTE_MAX = 5000
STATUS_DESCRIPTION_MAX = 6000
DURATION_MIN, DURATION_MAX = 1, 60 * 24 * 7
CUSTOM_TEXT_MAX = 500
# Cortes do endereço (como no Field Control): a parte maior é cortada, não recusada.
ADDRESS_LIMITS = {
    "street": 50,
    "number": 10,
    "neighborhood": 50,
    "complement": 50,
    "city": 50,
    "state": 30,
}
ADDRESS_REQUIRED = {
    "street": "Informe a rua",
    "number": "Informe o número",
    "city": "Informe a cidade",
    "state": "Informe o estado",
}

TASK_STATUSES = ("pending", "scheduled")
# As outras situações do Field Control: existem lá, mas não na criação daqui.
FC_OTHER_STATUSES = ("in-progress", "done", "canceled", "reported", "on-route", "paused")
SCHEDULED_TYPE = "scheduled-date-and-time"
NON_SCHEDULED_TYPE = "non-scheduled"
# Tipos de campo de formulário que a API responde (os outros: várias escolhas, confirmação, foto e
# seção não).
ANSWERABLE = ("text", "textarea", "number", "date", "choice", "yes_no")

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TIME = re.compile(r"\d{2}:\d{2}(:\d{2})?")
_ZIP = re.compile(r"\d{5}-?\d{3}")


def _has(value: Any) -> bool:
    """Veio um valor (texto só com espaços não conta)."""
    return value is not None and not (isinstance(value, str) and not value.strip())


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _ref_id(value: Any) -> uuid.UUID | None:
    """O id de um cadastro daqui (UUID em texto); outra coisa não existe aqui."""
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        return None


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _upper_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not _DATE.fullmatch(value.strip()):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _parse_time(value: Any) -> time | None:
    if not isinstance(value, str) or not _TIME.fullmatch(value.strip()):
        return None
    try:
        return time.fromisoformat(value.strip())
    except ValueError:
        return None


def service_address(address: dict[str, str | None]) -> str:
    """ "Rua, número - complemento, bairro, cidade/UF, CEP 00000-000" (as partes vazias somem),
    até 255."""
    head = address.get("street") or ""
    if address.get("number"):
        head = f"{head}, {address['number']}" if head else str(address["number"])
    if address.get("complement"):
        head = f"{head} - {address['complement']}" if head else str(address["complement"])
    city = "/".join(p for p in (address.get("city"), address.get("state")) if p)
    zip_code = address.get("zip") or ""
    parts = [
        head,
        address.get("neighborhood") or "",
        city,
        f"CEP {zip_code[:5]}-{zip_code[5:]}" if zip_code else "",
    ]
    return ", ".join(p for p in parts if p)[:SERVICE_ADDRESS_MAX]


def same_address(address: dict[str, str | None], location: Location) -> bool:
    """O endereço enviado é o do local: o mesmo CEP (em dígitos) e a rua (sem acento e sem
    maiúsculas) dentro da linha do endereço do local."""
    digits = re.sub(r"\D", "", location.zip_code or "")
    street = fold_text(address.get("street"))
    return (
        bool(digits)
        and digits == address.get("zip")
        and bool(street)
        and street in fold_text(location.address_line)
    )


# ------------------------------------------------------------------ o pedido lido


@dataclass
class OrderPlan:
    """O corpo conferido, com os cadastros achados."""

    customer: Customer
    service: ServiceType
    location: Location
    description: str
    latitude: float
    longitude: float
    request_ticket_id: uuid.UUID | None = None
    deadline: date | None = None
    policy: SlaPolicy | None = None
    agreement: ServiceAgreement | None = None
    external_id: str | None = None
    service_address: str | None = None
    # Respostas dos campos customizados: modelo de formulário -> {id do campo: valor}.
    answers: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    employee: User | None = None
    task_type: TaskType | None = None
    visit_note: str | None = None
    duration: int | None = None
    start: datetime | None = None


class _Reader:
    def __init__(self, db: AsyncSession, body: dict[str, Any]) -> None:
        self.db = db
        self.body = body
        self.issues = Issues()

    # ---------------------------------------------------------- apoio

    async def _get(self, model: Any, raw_id: Any) -> Any:
        found_id = _ref_id(raw_id)
        return await self.db.get(model, found_id) if found_id is not None else None

    async def _by_name(self, model: Any, column: Any, name: str, *conds: Any) -> Any:
        """O 1º por nome (busca parcial, sem acento e sem maiúsculas), em ordem de nome. Nome que
        fica vazio sem os acentos e os símbolos não acha nada."""
        term = fold_text(name)
        if not term:
            return None
        return await self.db.scalar(
            select(model)
            .where(*conds, fold_sql(column).contains(term, autoescape=True))
            .order_by(column, model.id)
            .limit(1)
        )

    def _text(
        self, raw: Any, prop: str, *, required: str | None, limit: int, label: str
    ) -> str | None:
        """Texto de uma linha (número inteiro também vale), cortado em `limit`."""
        if not _has(raw):
            if required is not None:
                self.issues.required(prop, required)
            return None
        if _is_number(raw) and float(raw).is_integer():
            raw = str(int(raw))
        if not isinstance(raw, str):
            self.issues.invalid(prop, f"Envie {label} como texto")
            return None
        return _one_line(raw)[:limit]

    def _coord(self, raw: Any, prop: str, label: str, bound: int) -> float | None:
        if raw is None:
            self.issues.required(prop, f"Informe {label}")
            return None
        if not _is_number(raw) or not math.isfinite(float(raw)):
            self.issues.invalid(prop, f"{_upper_first(label)} deve ser um número")
            return None
        if not -bound <= raw <= bound:
            self.issues.invalid(prop, f"{_upper_first(label)} vai de -{bound} a {bound}")
            return None
        return float(raw)

    def _coords(self, raw: Any, prop: str) -> tuple[float, float] | None:
        if raw is None:
            self.issues.required(prop, "Informe as coordenadas")
            return None
        if not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie as coordenadas como {latitude, longitude}")
            return None
        latitude = self._coord(raw.get("latitude"), f"{prop}.latitude", "a latitude", 90)
        longitude = self._coord(raw.get("longitude"), f"{prop}.longitude", "a longitude", 180)
        if latitude is None or longitude is None:
            return None
        return latitude, longitude

    # ---------------------------------------------------------- campos da OS

    def identifier(self) -> None:
        if self.body.get("identifier") is not None:
            self.issues.invalid("@.identifier", "A numeração das OS é automática")

    def description(self) -> str:
        raw = self.body.get("description")
        if raw is None:
            return ""
        if not isinstance(raw, str):
            self.issues.invalid("@.description", "Envie a descrição como texto")
            return ""
        return raw.strip()[:DESCRIPTION_MAX]

    async def customer(self) -> Customer | None:
        prop = "@.customer"
        raw = self.body.get("customer")
        if raw is None:
            self.issues.required(prop, "Informe o cliente")
            return None
        if not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie o cliente como {id} ou {name}")
            return None
        name = raw.get("name")
        if _has(raw.get("id")):
            found = await self._get(Customer, raw.get("id"))
        elif isinstance(name, str) and name.strip():
            found = await self._by_name(Customer, Customer.name, name, Customer.is_active.is_(True))
        else:
            self.issues.required(prop, "Informe o id ou o nome do cliente")
            return None
        if found is None:
            self.issues.not_found(prop, "Cliente não encontrado")
        return found

    async def service(self, customer: Customer | None) -> ServiceType | None:
        prop = "@.service"
        raw = self.body.get("service")
        if raw is None:
            self.issues.required(prop, "Informe o tipo de OS")
            return None
        if not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie o tipo de OS como {id} ou {name}")
            return None
        name = raw.get("name")
        # Ativo e geral ou do catálogo do cliente.
        scope: list[Any] = [ServiceType.is_active.is_(True)]
        if customer is not None:
            scope.append(
                or_(ServiceType.customer_id.is_(None), ServiceType.customer_id == customer.id)
            )
        found: ServiceType | None
        if _has(raw.get("id")):
            found = await self._get(ServiceType, raw.get("id"))
            if found is not None and (
                not found.is_active
                or (customer is not None and found.customer_id not in (None, customer.id))
            ):
                found = None
        elif isinstance(name, str) and name.strip():
            found = await self._by_name(ServiceType, ServiceType.name, name, *scope)
        else:
            self.issues.required(prop, "Informe o id ou o nome do tipo de OS")
            return None
        if found is None:
            self.issues.not_found(prop, "Tipo de OS não encontrado")
        elif len(found.name.strip()) < 3:
            # O nome do tipo vira o título da OS (de 3 a 200 caracteres).
            self.issues.invalid(
                prop, "O nome do tipo de OS precisa de pelo menos 3 caracteres: ele vira o título"
            )
        return found

    async def location(self, customer: Customer | None) -> Location | None:
        prop = "@.location"
        raw = self.body.get("location")
        if raw is not None and not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie a localização como {id} ou {name}")
            return None
        if customer is None:
            return None  # o erro do cliente já foi anotado
        raw = raw or {}
        name = raw.get("name")
        active = (Location.customer_id == customer.id, Location.is_active.is_(True))
        found: Location | None
        if _has(raw.get("id")):
            found = await self._get(Location, raw.get("id"))
            if found is not None and (found.customer_id != customer.id or not found.is_active):
                found = None
        elif isinstance(name, str) and name.strip():
            found = await self._by_name(Location, Location.name, name, *active)
        else:
            # Sem local: o principal do cliente; sem ele, o único local ativo.
            found = await location_primary.primary_or_only(self.db, customer.id)
            if found is None:
                self.issues.required(
                    prop, "Informe a localização: o cliente não tem local principal"
                )
            return found
        if found is None:
            self.issues.not_found(prop, "Localização não encontrada")
        return found

    async def request_ticket(self) -> uuid.UUID | None:
        prop = "@.ticket"
        raw = self.body.get("ticket")
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie a solicitação como {id}")
            return None
        found_id = _ref_id(raw.get("id"))
        source = None
        if found_id is not None:
            source = await self.db.scalar(select(Ticket.source).where(Ticket.id == found_id))
        if source != TicketSource.PORTAL:
            self.issues.not_found(prop, "Solicitação não encontrada")
            return None
        return found_id

    def deadline(self) -> date | None:
        raw = self.body.get("deadlineAt")
        if raw is None:
            return None
        found = _parse_date(raw)
        if found is None:
            self.issues.invalid("@.deadlineAt", "Use a data no formato AAAA-MM-DD")
        return found

    async def contract_and_agreement(self) -> tuple[SlaPolicy | None, ServiceAgreement | None]:
        contract, agreement = self.body.get("deadlineContract"), self.body.get("serviceAgreement")
        policy: SlaPolicy | None = None
        chosen: ServiceAgreement | None = None
        if contract is not None:
            if not isinstance(contract, dict):
                self.issues.invalid("@.deadlineContract", "Envie o contrato de prazos como {id}")
            else:
                policy = await self._get(SlaPolicy, contract.get("id"))
                if policy is None:
                    self.issues.not_found("@.deadlineContract", "Contrato de prazos não encontrado")
        if agreement is not None:
            if not isinstance(agreement, dict):
                self.issues.invalid("@.serviceAgreement", "Envie o acordo de atendimento como {id}")
            else:
                chosen = await self._get(ServiceAgreement, agreement.get("id"))
                if chosen is not None and not chosen.is_active:
                    chosen = None
                if chosen is None:
                    self.issues.not_found(
                        "@.serviceAgreement", "Acordo de atendimento não encontrado"
                    )
        if contract is not None and agreement is not None:
            self.issues.invalid(
                "@.serviceAgreement",
                "Envie o contrato de prazos ou o acordo de atendimento, não os dois",
            )
        return policy, chosen

    async def external(self) -> str | None:
        raw = self.body.get("external")
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.issues.invalid("@.external", "Envie o id externo como {id}")
            return None
        prop = "@.external.id"
        value = raw.get("id")
        if not _has(value):
            return None
        if _is_number(value) and float(value).is_integer():
            value = str(int(value))
        if not isinstance(value, str):
            self.issues.invalid(prop, "Envie o id externo como texto")
            return None
        value = value.strip()
        if len(value) > EXTERNAL_ID_MAX:
            self.issues.invalid(prop, "O id externo tem no máximo 100 caracteres")
            return None
        taken = await self.db.scalar(select(Ticket.id).where(Ticket.external_id == value).limit(1))
        if taken is not None:
            self.issues.duplicated(prop, "Já existe uma OS com este id externo")
            return None
        return value

    def address(self) -> dict[str, str | None] | None:
        prop = "@.address"
        raw = self.body.get("address")
        if raw is None:
            self.issues.required(prop, "Informe o endereço")
            return None
        if not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie o endereço como objeto")
            return None
        out: dict[str, str | None] = {}
        zip_raw = raw.get("zipCode")
        if _is_number(zip_raw) and float(zip_raw).is_integer():
            zip_raw = str(int(zip_raw)).zfill(8)
        if not _has(zip_raw):
            self.issues.required(f"{prop}.zipCode", "Informe o CEP")
            out["zip"] = None
        elif not isinstance(zip_raw, str) or not _ZIP.fullmatch(zip_raw.strip()):
            self.issues.invalid(f"{prop}.zipCode", "O CEP deve ter 8 dígitos")
            out["zip"] = None
        else:
            out["zip"] = zip_raw.strip().replace("-", "")
        labels = {
            "street": "a rua",
            "number": "o número",
            "neighborhood": "o bairro",
            "complement": "o complemento",
            "city": "a cidade",
            "state": "o estado",
        }
        for key, limit in ADDRESS_LIMITS.items():
            out[key] = self._text(
                raw.get(key),
                f"{prop}.{key}",
                required=ADDRESS_REQUIRED.get(key),
                limit=limit,
                label=labels[key],
            )
        return out

    async def custom_fields(self, service: ServiceType | None) -> dict[uuid.UUID, dict[str, Any]]:
        prop = "@.customFields"
        raw = self.body.get("customFields")
        if raw is None:
            return {}
        if not isinstance(raw, list):
            self.issues.invalid(prop, "Envie os campos customizados como lista")
            return {}
        templates: dict[uuid.UUID, FormTemplate] = {}
        if service is not None:
            templates = {
                t.id: t
                for t in await self.db.scalars(
                    select(FormTemplate).where(
                        FormTemplate.is_active.is_(True),
                        FormTemplate.service_type_ids.contains([str(service.id)]),
                    )
                )
            }
        answers: dict[uuid.UUID, dict[str, Any]] = {}
        seen: set[str] = set()
        for index, item in enumerate(raw):
            here = f"{prop}[{index}]"
            if not isinstance(item, dict):
                self.issues.invalid(here, "Envie cada campo como {id, value}")
                continue
            raw_id = item.get("id")
            if not _has(raw_id):
                # O formato antigo (name, type, position) não tem id: não é aceito.
                self.issues.invalid(f"{here}.id", "Envie o id do campo")
                continue
            key = raw_id.strip() if isinstance(raw_id, str) else str(raw_id)
            if key in seen:
                self.issues.duplicated(f"{here}.id", "Campo repetido")
                continue
            seen.add(key)
            if service is None:
                continue  # o erro do tipo de OS já foi anotado
            template_part, _, field_id = key.partition(":")
            template = templates.get(_ref_id(template_part)) if field_id else None
            spec = next(
                (f for f in (template.fields if template else []) if f.get("id") == field_id),
                None,
            )
            if template is None or spec is None:
                self.issues.invalid(f"{here}.id", "Campo de outro tipo de OS")
                continue
            value = item.get("value")
            if value is None:
                continue  # sem resposta
            message = _check_answer(spec, value)
            if message is not None:
                self.issues.invalid(f"{here}.value", message)
                continue
            answers.setdefault(template.id, {})[field_id] = value
        return answers

    # ---------------------------------------------------------- atividade

    async def task(self) -> dict[str, Any]:
        prop = "@.tasks"
        raw = self.body.get("tasks")
        out: dict[str, Any] = {}
        if raw is None or raw == []:
            self.issues.required(prop, "Envie uma atividade")
            return out
        if not isinstance(raw, list):
            self.issues.invalid(prop, "Envie as atividades como lista")
            return out
        if len(raw) > 1:
            self.issues.invalid(prop, "Só uma atividade por OS")
            return out
        task = raw[0]
        here = f"{prop}[0]"
        if not isinstance(task, dict):
            self.issues.invalid(here, "Envie a atividade como objeto")
            return out

        status = task.get("status")
        if not _has(status):
            self.issues.required(f"{here}.status", "Informe a situação da atividade")
        elif status in FC_OTHER_STATUSES:
            self.issues.invalid(f"{here}.status", "Situação não aceita na criação")
        elif status not in TASK_STATUSES:
            self.issues.invalid(f"{here}.status", "Situação inválida")
        else:
            out["status"] = status

        out["employee"] = await self._employee(task.get("employee"), f"{here}.employee")
        out["task_type"] = await self._task_type(task.get("taskType"), f"{here}.taskType")

        note = task.get("description")
        if note is not None and not isinstance(note, str):
            self.issues.invalid(f"{here}.description", "Envie a descrição como texto")
        elif isinstance(note, str):
            out["visit_note"] = note.strip()[:VISIT_NOTE_MAX] or None

        status_text = task.get("statusDescription")
        if status_text is not None:
            if not isinstance(status_text, str):
                self.issues.invalid(
                    f"{here}.statusDescription", "Envie a descrição da situação como texto"
                )
            elif len(status_text) > STATUS_DESCRIPTION_MAX:
                self.issues.invalid(
                    f"{here}.statusDescription",
                    "A descrição da situação tem no máximo 6.000 caracteres",
                )

        duration = task.get("duration")
        if duration is not None:
            if (
                _is_number(duration)
                and math.isfinite(float(duration))
                and float(duration).is_integer()
                and DURATION_MIN <= duration <= DURATION_MAX
            ):
                out["duration"] = int(duration)
            else:
                self.issues.invalid(f"{here}.duration", "A duração vai de 1 a 10.080 minutos")

        position = task.get("position")
        if position is not None and not (_is_number(position) and float(position).is_integer()):
            self.issues.invalid(f"{here}.position", "A posição deve ser um número inteiro")
        archived = task.get("archived")
        if archived is not None and not isinstance(archived, bool):
            self.issues.invalid(f"{here}.archived", "Envie true ou false")

        out["start"] = self._scheduling(task.get("scheduling"), f"{here}.scheduling")
        if (
            out.get("status") == "scheduled"
            and out["start"] is None
            and not self.issues.has(f"{here}.scheduling.date")
            and not self.issues.has(f"{here}.scheduling.time")
        ):
            self.issues.invalid(f"{here}.status", "Atividade agendada precisa de data e hora")
        return out

    async def _employee(self, raw: Any, prop: str) -> User | None:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie o colaborador como {id, name}")
            return None
        if not _has(raw.get("id")):
            self.issues.required(f"{prop}.id", "Informe o id do colaborador")
            return None
        user = await self._get(User, raw.get("id"))
        if user is None:
            self.issues.not_found(prop, "Colaborador não encontrado")
            return None
        # As regras de hoje de quem recebe OS (a abertura confere de novo).
        try:
            if not user.is_staff:
                raise WorkflowError(tickets_svc.ASSIGNEE_INVALID)
            tickets_svc._ensure_enters(user, tickets_svc.ASSIGNEE_INVALID)
        except WorkflowError as exc:
            self.issues.invalid(prop, plain(exc))
            return None
        return user

    async def _task_type(self, raw: Any, prop: str) -> TaskType | None:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie o tipo de atividade como {id}")
            return None
        found = await self._get(TaskType, raw.get("id"))
        if found is None or not found.is_active:
            self.issues.not_found(prop, "Tipo de atividade não encontrado")
            return None
        return found

    def _scheduling(self, raw: Any, prop: str) -> datetime | None:
        if raw is None:
            self.issues.required(prop, "Informe o agendamento da atividade")
            return None
        if not isinstance(raw, dict):
            self.issues.invalid(prop, "Envie o agendamento como objeto")
            return None
        # As coordenadas da atividade são conferidas e não ficam gravadas (as da OS, sim).
        self._coords(raw.get("coords"), f"{prop}.coords")
        raw_date, raw_time = raw.get("date"), raw.get("time")
        day = moment = None
        if _has(raw_date):
            day = _parse_date(raw_date)
            if day is None:
                self.issues.invalid(f"{prop}.date", "Use a data no formato AAAA-MM-DD")
        if _has(raw_time):
            moment = _parse_time(raw_time)
            if moment is None:
                self.issues.invalid(f"{prop}.time", "Use a hora no formato HH:MM:SS")
        if day is not None and not _has(raw_time):
            self.issues.invalid(f"{prop}.time", "Informe a hora: não há agenda só com data")
        if moment is not None and not _has(raw_date):
            self.issues.invalid(f"{prop}.date", "Informe a data: a hora veio sem data")
        if day is None or moment is None:
            return None
        local = datetime.combine(day, moment, tzinfo=ZoneInfo(settings.TIMEZONE))
        return local.astimezone(UTC)


def _check_answer(spec: dict[str, Any], value: Any) -> str | None:
    """A mensagem do erro da resposta (None: vale). A gravação passa de novo pela regra de
    sempre (services/forms._clean_value)."""
    from app.services import forms as forms_svc  # forms usa tickets: import tardio

    kind = spec.get("type")
    if kind not in ANSWERABLE:
        return "Este campo não pode ser respondido pela API"
    if kind in ("text", "textarea"):
        if not isinstance(value, str):
            return "Envie a resposta como texto"
        if len(value.strip()) > CUSTOM_TEXT_MAX:
            return "O texto tem no máximo 500 caracteres"
        return None
    if kind == "date":
        return None if _parse_date(value) is not None else "Use a data no formato AAAA-MM-DD"
    if kind == "yes_no":
        return None if isinstance(value, bool) else "Responda com true ou false"
    if kind == "choice":
        return None if value in (spec.get("options") or []) else "Escolha uma das opções do campo"
    # Número: número ou texto com número ("12", "2,5", "1.234,56").
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return "Envie um número"
    try:
        forms_svc._clean_value(FormField.model_validate(spec), value)
    except WorkflowError:
        return "Envie um número"
    return None


async def read_order(db: AsyncSession, body: Any) -> OrderPlan:
    """Confere o corpo inteiro; com erro, FcError 422 com todos os que der de uma vez."""
    if not isinstance(body, dict):
        raise fc_validation([issue(INVALID, "@", "Envie a OS como um objeto JSON")])
    reader = _Reader(db, body)
    reader.identifier()
    description = reader.description()
    customer = await reader.customer()
    service = await reader.service(customer)
    location = await reader.location(customer)
    request_ticket_id = await reader.request_ticket()
    deadline = reader.deadline()
    policy, agreement = await reader.contract_and_agreement()
    external_id = await reader.external()
    address = reader.address()
    coords = reader._coords(body.get("coords"), "@.coords")
    answers = await reader.custom_fields(service)
    task = await reader.task()
    reader.issues.raise_if_any()
    assert customer is not None and service is not None and location is not None
    assert address is not None and coords is not None
    return OrderPlan(
        customer=customer,
        service=service,
        location=location,
        description=description,
        latitude=coords[0],
        longitude=coords[1],
        request_ticket_id=request_ticket_id,
        deadline=deadline,
        policy=policy,
        agreement=agreement,
        external_id=external_id,
        service_address=None if same_address(address, location) else service_address(address),
        answers=answers,
        employee=task.get("employee"),
        task_type=task.get("task_type"),
        visit_note=task.get("visit_note"),
        duration=task.get("duration"),
        start=task.get("start"),
    )


def parse_body(raw: bytes) -> Any:
    """O corpo em JSON; outra coisa, 422."""
    try:
        return json.loads(raw) if raw.strip() else None
    except ValueError as exc:  # inclui o UnicodeDecodeError
        raise fc_validation([issue(INVALID, "@", "Envie a OS em JSON")]) from exc


# ------------------------------------------------------------------ gravação e resposta


async def create_order(db: AsyncSession, plan: OrderPlan, actor: User) -> Ticket:
    """Grava a OS (sem o commit). Erro de regra da abertura vira 422 no formato do FC."""
    from app.services import forms as forms_svc  # forms usa tickets: import tardio

    data = TicketCreate(
        title=plan.service.name.strip()[:TITLE_MAX],
        description=plan.description,
        source=TicketSource.INTEGRATION,
        customer_id=plan.customer.id,
        location_id=plan.location.id,
        service_type_id=plan.service.id,
        priority=plan.policy.priority if plan.policy is not None else None,
        service_address=plan.service_address,
        visit_note=plan.visit_note,
        estimated_minutes=plan.duration,
        assignee_id=plan.employee.id if plan.employee is not None else None,
        # Fila geral: a OS da integração nasce sem analista.
        owner_id=None,
        scheduled_start=plan.start,
        deadline_at=plan.deadline,
    )
    try:
        ticket = await tickets_svc.create_ticket(db, data, actor)
    except ScheduleConflict as exc:
        raise fc_validation([issue(INVALID, "@.tasks[0].scheduling", plain(exc))]) from exc
    except DomainError as exc:
        raise fc_validation([issue(INVALID, "@", plain(exc))]) from exc

    extra: dict[str, Any] = {
        "external_id": plan.external_id,
        "latitude": plan.latitude,
        "longitude": plan.longitude,
        "service_agreement_id": plan.agreement.id if plan.agreement is not None else None,
        "task_type_id": plan.task_type.id if plan.task_type is not None else None,
        "request_ticket_id": plan.request_ticket_id,
    }
    try:
        await db.execute(
            update(Ticket)
            .where(Ticket.id == ticket.id)
            .values(**extra)
            .execution_options(synchronize_session=False)
        )
    except IntegrityError as exc:
        if constraint_name(exc) == EXTERNAL_ID_INDEX:
            raise fc_validation(
                [issue(DUPLICATED, "@.external.id", "Já existe uma OS com este id externo")]
            ) from exc
        raise
    for key, value in extra.items():
        set_committed_value(ticket, key, value)

    if plan.answers:
        await db.flush()  # os formulários da abertura
        forms = {
            form.template_id: form
            for form in await db.scalars(
                select(TicketForm).where(TicketForm.ticket_id == ticket.id)
            )
        }
        for template_id, values in plan.answers.items():
            form = forms.get(template_id)
            if form is not None:
                await forms_svc.save_partial(db, ticket, form, values, actor)
    return ticket


def _local(moment: datetime) -> tuple[str, str]:
    local = moment.astimezone(ZoneInfo(settings.TIMEZONE))
    return local.date().isoformat(), local.strftime("%H:%M:%S")


async def order_out(db: AsyncSession, ticket: Ticket, plan: OrderPlan) -> dict[str, Any]:
    """A resposta 201 (nomes do Field Control)."""
    activity_id = await db.scalar(
        select(TicketActivity.id).where(
            TicketActivity.ticket_id == ticket.id, TicketActivity.result == ActivityResult.OPEN
        )
    )
    day = moment = None
    if ticket.scheduled_start is not None:
        day, moment = _local(ticket.scheduled_start)
    employee = plan.employee
    return {
        "id": str(ticket.id),
        "identifier": format_ticket_code(ticket.number),
        "number": ticket.number,
        "customer": {"id": str(plan.customer.id), "name": plan.customer.name},
        "service": {"id": str(plan.service.id), "name": plan.service.name},
        "location": {"id": str(plan.location.id), "name": plan.location.name},
        "description": ticket.description,
        "deadlineAt": plan.deadline.isoformat() if plan.deadline is not None else None,
        "deadlineContract": {"id": str(plan.policy.id)} if plan.policy is not None else None,
        "serviceAgreement": (
            {"id": str(plan.agreement.id)} if plan.agreement is not None else None
        ),
        "external": {"id": plan.external_id} if plan.external_id is not None else None,
        "coords": {"latitude": plan.latitude, "longitude": plan.longitude},
        "tasks": [
            {
                "id": str(activity_id) if activity_id is not None else None,
                "status": (
                    "scheduled"
                    if employee is not None and ticket.scheduled_start is not None
                    else "pending"
                ),
                "employee": (
                    {"id": str(employee.id), "name": employee.name}
                    if employee is not None
                    else None
                ),
                "taskType": (
                    {"id": str(plan.task_type.id)} if plan.task_type is not None else None
                ),
                "duration": ticket.estimated_minutes,
                "scheduling": {
                    "type": SCHEDULED_TYPE if day is not None else NON_SCHEDULED_TYPE,
                    "date": day,
                    "time": moment,
                },
            }
        ],
    }
