"""ERPNext through Frappe's REST API v2: documents to read and write, and methods to call.

Every call carries the API key and secret of an ERPNext user, so that user's roles bound what it
can do: the billing run's user reads and writes customers and draft sales invoices and can do
nothing else. Frappe answers {"data": ...}, or {"errors": [{"type", "message"}]} where the type
is its exception's class; that is how a missing document, a unique value already taken and a
save over someone else's are told apart.
"""

import html
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal
from urllib.parse import quote, unquote

import httpx
from pydantic import ValidationError

from adspend.connectors.http import (
    Http,
    Model,
    decode_json,
    is_transient_status,
    retry_after_s,
    send_request,
)
from adspend.core.billing import LineKind
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from adspend.core.invoices import Invoice, InvoiceDraft, InvoiceLine, InvoiceState
from adspend.core.models import JsonValue

SOURCE = "ERPNext"
# The fields and items `adspend erpnext setup` creates, which billing writes and finds by.
CLIENT_FIELD = "adspend_client_id"
KEY_FIELD = "adspend_billing_key"
ITEM_CODES: Mapping[LineKind, str] = {
    LineKind.SPEND: "ADSPEND-SPEND",
    LineKind.FEE: "ADSPEND-FEE",
}
_KINDS = {code: kind for kind, code in ITEM_CODES.items()}
_TAGS = re.compile(r"<[^>]+>")
# The most documents a lookup returns; billing looks up by unique fields and names.
_FIND_LIMIT = 20

type Document = dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class ErpNextConfig:
    base_url: str
    api_key: str
    api_secret: str


class ErpNextError(ConnectorError):
    """Frappe refused a call. `kind` is its exception's class, such as UniqueValidationError."""

    def __init__(
        self, kind: str, message: str, *, transient: bool, retry_after_s: float | None = None
    ) -> None:
        super().__init__(SOURCE, message, transient=transient, retry_after_s=retry_after_s)
        self.kind = kind


class ErpNext:
    def __init__(self, config: ErpNextConfig, http: Http) -> None:
        self._base_url = config.base_url.rstrip("/")
        self._auth = f"token {config.api_key}:{config.api_secret}"
        self._http = http

    async def get(self, doctype: str, name: str) -> Document | None:
        """The document, or None when there is none of that name."""
        try:
            return _document(await self._call("GET", f"/document/{_part(doctype)}/{_part(name)}"))
        except ErpNextError as e:
            if e.kind == "DoesNotExistError":
                return None
            raise

    async def find(
        self, doctype: str, filters: Mapping[str, JsonValue], fields: Sequence[str]
    ) -> list[Document]:
        """The documents that match, oldest first, with the fields asked for."""
        params = {
            "fields": json.dumps(list(fields)),
            "filters": json.dumps(filters),
            "order_by": "creation asc",
            "limit": str(_FIND_LIMIT),
        }
        found = await self._call("GET", f"/document/{_part(doctype)}", params=params)
        if not isinstance(found, list) or not all(isinstance(doc, dict) for doc in found):
            raise ResponseShapeError(SOURCE, f"the {doctype} list is not a list of documents")
        return [doc for doc in found if isinstance(doc, dict)]

    async def insert(self, doctype: str, values: Mapping[str, JsonValue]) -> Document:
        return _document(await self._call("POST", f"/document/{_part(doctype)}", body=values))

    async def update(self, doctype: str, name: str, values: Mapping[str, JsonValue]) -> Document:
        """Saves the values onto the document. With `modified` among them, Frappe refuses the
        save if anyone saved the document since, instead of overwriting their change."""
        path = f"/document/{_part(doctype)}/{_part(name)}"
        return _document(await self._call("PUT", path, body=values))

    async def run(self, method: str, args: Mapping[str, JsonValue] | None = None) -> JsonValue:
        """Calls a whitelisted method, such as frappe.auth.get_logged_user."""
        return await self._call("POST", f"/method/{method}", body=args or {})

    async def _call(
        self,
        verb: Literal["GET", "POST", "PUT"],
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, JsonValue] | None = None,
    ) -> JsonValue:
        async def send() -> JsonValue:
            request = self._http.client.build_request(
                verb,
                f"{self._base_url}/api/v2{path}",
                params=params,
                json=body,
                headers={"Authorization": self._auth, "Accept": "application/json"},
            )
            response = await send_request(SOURCE, self._http.client, request)
            if response.status_code != 200:
                raise _failure(verb, path, response)
            answer = decode_json(SOURCE, response)
            if not isinstance(answer, dict):
                raise ResponseShapeError(SOURCE, f"{verb} {unquote(path)} answered with no object")
            # A method that returns nothing answers {} or only messages for a person.
            return answer.get("data")

        return await self._http.call(SOURCE, send)


class ErpNextInvoices:
    """Customers and sales invoices as the billing run sees them; the InvoiceBook port."""

    def __init__(self, api: ErpNext) -> None:
        self._api = api

    async def user(self) -> str:
        user = await self._api.run("frappe.auth.get_logged_user")
        if not isinstance(user, str) or not user:
            raise ResponseShapeError(SOURCE, "get_logged_user did not name a user")
        return user

    async def customer_of(self, client_id: str) -> str | None:
        found = await self._api.find("Customer", {CLIENT_FIELD: client_id}, ["name"])
        return _name(found[0]) if found else None

    async def unlinked_customers_named(self, name: str) -> tuple[str, ...]:
        filters: dict[str, JsonValue] = {"customer_name": name, CLIENT_FIELD: ["is", "not set"]}
        return tuple(_name(doc) for doc in await self._api.find("Customer", filters, ["name"]))

    async def create_customer(self, client_id: str, name: str) -> str:
        values: dict[str, JsonValue] = {
            "customer_name": name,
            "customer_type": "Company",
            CLIENT_FIELD: client_id,
        }
        return _name(await self._api.insert("Customer", values))

    async def invoice(self, key: str) -> Invoice | None:
        found = await self._api.find("Sales Invoice", {KEY_FIELD: key}, ["name"])
        if not found:
            return None
        document = await self._api.get("Sales Invoice", _name(found[0]))
        if document is None:
            raise ConnectorError(SOURCE, f"the invoice for {key} went away", transient=True)
        return _invoice(document)

    async def create_invoice(self, draft: InvoiceDraft) -> Invoice:
        return _invoice(await self._api.insert("Sales Invoice", _values(draft)))

    async def update_invoice(self, invoice: Invoice, draft: InvoiceDraft) -> Invoice:
        values = {**_values(draft), "modified": invoice.modified}
        return _invoice(await self._api.update("Sales Invoice", invoice.name, values))


def _values(draft: InvoiceDraft) -> dict[str, JsonValue]:
    """The draft as Frappe takes it: dated the month's last day, one item per line."""
    statement = draft.statement
    items: list[JsonValue] = [
        {
            "item_code": ITEM_CODES[line.kind],
            "description": line.description,
            "qty": 1,
            # As a string, so the amount reaches Frappe exactly as the statement has it.
            "rate": str(line.amount_uah),
        }
        for line in statement.lines
    ]
    return {
        "customer": draft.customer,
        "company": draft.company,
        "posting_date": statement.posting_date.isoformat(),
        # Without it ERPNext dates the invoice today, whatever posting_date says.
        "set_posting_time": 1,
        "due_date": statement.due_date.isoformat(),
        "currency": "UAH",
        KEY_FIELD: statement.key,
        "items": items,
    }


class _Item(Model):
    item_code: str | None = None
    description: str | None = None
    amount: Decimal


class _SalesInvoice(Model):
    name: str
    docstatus: Literal[0, 1, 2]
    customer: str
    company: str
    currency: str
    posting_date: date
    due_date: date | None = None
    adspend_billing_key: str | None = None
    modified: str
    modified_by: str
    items: tuple[_Item, ...] = ()


_STATES = {0: InvoiceState.DRAFT, 1: InvoiceState.SUBMITTED, 2: InvoiceState.CANCELLED}


def _invoice(document: Document) -> Invoice:
    try:
        parsed = _SalesInvoice.model_validate(document)
    except ValidationError as e:
        raise ResponseShapeError(SOURCE, f"a sales invoice that does not parse: {e}") from e
    return Invoice(
        name=parsed.name,
        key=parsed.adspend_billing_key or "",
        state=_STATES[parsed.docstatus],
        customer=parsed.customer,
        company=parsed.company,
        currency=parsed.currency,
        posting_date=parsed.posting_date,
        due_date=parsed.due_date,
        lines=tuple(
            InvoiceLine(
                kind=_KINDS.get(item.item_code or ""),
                description=item.description or "",
                amount_uah=item.amount,
            )
            for item in parsed.items
        ),
        modified=parsed.modified,
        modified_by=parsed.modified_by,
    )


def _document(data: JsonValue) -> Document:
    if not isinstance(data, dict):
        raise ResponseShapeError(SOURCE, "a document that is not an object")
    return data


def _name(document: Document) -> str:
    name = document.get("name")
    if not isinstance(name, str) or not name:
        raise ResponseShapeError(SOURCE, "a document without a name")
    return name


def _part(name: str) -> str:
    """A doctype or document name as one path segment; names may hold a slash or spaces."""
    return quote(name, safe="")


def _failure(verb: str, path: str, response: httpx.Response) -> ConnectorError:
    status = response.status_code
    kind, message = _error(response)
    where = f"HTTP {status} on {verb} {unquote(path)}"
    if status == 401:
        return AuthError(
            SOURCE, f"{where}: the API key or secret is wrong, or the user is disabled"
        )
    if status == 403:
        return ErpNextError(
            kind,
            f"{where}: {message or 'not permitted'}; run `adspend erpnext setup` to give the "
            "user its role",
            transient=False,
        )
    # An exception Frappe names with a 500 is a bug or bad data, the same on every try; its
    # deadlocks and timeouts come with codes of their own. A bare 500 is a crash or a proxy.
    named = kind != f"HTTP {status}"
    text = where
    if named:
        text += f": {kind}: {message}" if message else f": {kind}"
    return ErpNextError(
        kind,
        text,
        transient=is_transient_status(status) and not (status == 500 and named),
        retry_after_s=retry_after_s(response),
    )


class _Problem(Model):
    type: str = ""
    message: str = ""


class _Errors(Model):
    errors: tuple[_Problem, ...]


def _error(response: httpx.Response) -> tuple[str, str]:
    """Frappe's exception class and its message as plain text, or the status when the answer is
    not Frappe's (a proxy's page)."""
    try:
        problem = _Errors.model_validate(json.loads(response.content)).errors[0]
    except (ValueError, IndexError):
        return f"HTTP {response.status_code}", ""
    message = html.unescape(_TAGS.sub("", problem.message)).strip()
    return problem.type or f"HTTP {response.status_code}", message
