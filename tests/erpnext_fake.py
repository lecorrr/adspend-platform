"""An ERPNext v16 site in memory, behind Frappe's REST API v2, for the calls billing makes.

It answers as the real site does: the same shapes, status codes and error types, the same naming
of customers and invoices, unique custom fields, saves refused over a newer `modified`, and the
role rules that decide what a user may do. The contract tests run the same scenario against it
and against a real ERPNext, so where they differ, the fake is wrong.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import httpx

ADMIN = "Administrator"
ADMIN_KEY = ("admin-key", "admin-secret")
_MANAGER = "frappe.core.page.permission_manager.permission_manager"
_FLAGS = (
    "select", "read", "write", "create", "delete", "submit", "cancel", "amend", "report",
    "export", "import", "share", "print", "email",
)  # fmt: skip
# The rights a new rule gets: reading, and exporting, as ERPNext's defaults have it.
_NEW_RULE = {"read": 1, "export": 1}
_UNIQUE = {"Customer": "adspend_client_id", "Sales Invoice": "adspend_billing_key"}
_LABELS = {"adspend_client_id": "Adspend client id", "adspend_billing_key": "Adspend billing key"}
_RIGHT = {"GET": "read", "POST": "create", "PUT": "write"}
_TOKEN = re.compile(r"token ([^:]+):(.+)")

type Doc = dict[str, Any]


class Refused(Exception):
    def __init__(self, status: int, kind: str, message: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind
        self.message = message


@dataclass
class FakeFrappe:
    company: str = "Adspend Agency"
    currency: str = "UAH"
    # The site's today, which ERPNext dates an invoice with unless told otherwise.
    today: str = "2026-12-04"
    docs: dict[str, dict[str, Doc]] = field(default_factory=dict)
    # (doctype, role) -> rights; Administrator holds every right.
    rules: dict[tuple[str, str], dict[str, int]] = field(default_factory=dict)
    # API key -> (secret, user).
    keys: dict[str, tuple[str, str]] = field(
        default_factory=lambda: {ADMIN_KEY[0]: (ADMIN_KEY[1], ADMIN)}
    )
    requests: list[httpx.Request] = field(default_factory=list)
    # Answers to give instead, once, to requests whose "METHOD /path" contains the key.
    failures: dict[str, httpx.Response] = field(default_factory=dict)
    _ticks: int = 0

    def __post_init__(self) -> None:
        company = {"name": self.company, "default_currency": self.currency}
        self.docs.setdefault("Company", {self.company: company})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for key, response in list(self.failures.items()):
            # The method and the path as people write it: Sales Invoice, not Sales%20Invoice.
            if key in f"{request.method} {request.url.path}":
                del self.failures[key]
                return response
        try:
            user = self._user(request)
            data = self._route(request, user)
        except Refused as e:
            error = {"type": e.kind, **({"message": e.message} if e.message else {})}
            return httpx.Response(e.status, json={"errors": [error]})
        return httpx.Response(200, json={} if data is None else {"data": data})

    # What people do in ERPNext's desk, outside the API the billing run uses.

    def submit(self, name: str) -> None:
        self._touch(self.docs["Sales Invoice"][name], ADMIN)["docstatus"] = 1

    def cancel(self, name: str) -> None:
        self._touch(self.docs["Sales Invoice"][name], ADMIN)["docstatus"] = 2

    def edit(self, doctype: str, name: str, user: str = ADMIN, **values: Any) -> None:
        self._touch(self.docs[doctype][name], user).update(values)

    def invoices(self) -> list[Doc]:
        return list(self.docs.get("Sales Invoice", {}).values())

    # The API.

    def _user(self, request: httpx.Request) -> str:
        match = _TOKEN.fullmatch(request.headers.get("authorization", ""))
        if match is None:
            raise Refused(403, "PermissionError", "Insufficient Permission")
        key, secret = match.groups()
        found = self.keys.get(key)
        if found is None or found[0] != secret:
            raise Refused(401, "AuthenticationError")
        return found[1]

    def _route(self, request: httpx.Request, user: str) -> Any:
        parts = [unquote(part) for part in request.url.raw_path.decode().split("?")[0].split("/")]
        body = json.loads(request.content) if request.content else {}
        match parts[3:]:
            case ["method", method]:
                return self._method(method, {**dict(request.url.params), **body}, user)
            case ["document", doctype]:
                if request.method == "GET":
                    return self._list(doctype, request.url.params, user)
                return self._insert(doctype, body, user)
            case ["document", doctype, name, "method", method]:
                return self._run_on(doctype, name, method, user)
            case ["document", doctype, name, *_]:
                if request.method == "GET":
                    return self._get(doctype, name, user)
                return self._update(doctype, name, body, user)
        raise Refused(404, "DoesNotExistError", f"no route {request.url.path}")

    def _method(self, method: str, args: dict[str, Any], user: str) -> Any:
        methods: dict[str, Callable[[dict[str, Any], str], Any]] = {
            "frappe.auth.get_logged_user": lambda _args, who: who,
            f"{_MANAGER}.get_permissions": self._get_permissions,
            f"{_MANAGER}.add": self._add_rule,
            f"{_MANAGER}.update": self._update_rule,
            "frappe.core.doctype.user.user.generate_keys": self._generate_keys,
        }
        if method not in methods:
            raise Refused(404, "DoesNotExistError", f"no method {method}")
        if method != "frappe.auth.get_logged_user" and user != ADMIN:
            raise Refused(403, "PermissionError", "Not permitted")
        return methods[method](args, user)

    def _run_on(self, doctype: str, name: str, method: str, user: str) -> Doc:
        """Submitting and cancelling, which only people do."""
        doc = self._get(doctype, name, user)
        if user != ADMIN or method not in ("submit", "cancel"):
            raise Refused(
                403,
                "PermissionError",
                f"User <strong>{user}</strong> does not have doctype access via role "
                f"permission for document <strong>{doctype}</strong>",
            )
        doc["docstatus"] = 1 if method == "submit" else 2
        return self._touch(doc, user)

    def _get_permissions(self, args: dict[str, Any], user: str) -> list[Doc]:
        return [
            {"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0, **rights}
            for (doctype, role), rights in self.rules.items()
            if role == args["role"]
        ]

    def _add_rule(self, args: dict[str, Any], user: str) -> None:
        rule = (args["parent"], args["role"])
        if rule not in self.rules:
            self.rules[rule] = {flag: _NEW_RULE.get(flag, 0) for flag in _FLAGS}

    def _update_rule(self, args: dict[str, Any], user: str) -> None:
        self.rules[(args["doctype"], args["role"])][args["ptype"]] = int(args["value"])

    def _generate_keys(self, args: dict[str, Any], user: str) -> Doc:
        account = self._get("User", args["user"], user)
        self._ticks += 1
        key = account.get("api_key") or f"key-{self._ticks}"
        self.keys = {k: v for k, v in self.keys.items() if v[1] != account["name"]}
        self.keys[key] = (f"secret-{self._ticks}", account["name"])
        account["api_key"] = key
        return {"api_key": key, "api_secret": f"secret-{self._ticks}"}

    def _list(self, doctype: str, params: httpx.QueryParams, user: str) -> list[Doc]:
        self._allow(user, doctype, "read")
        filters = json.loads(params.get("filters", "{}"))
        fields = json.loads(params.get("fields", '["name"]'))
        found = [doc for doc in self.docs.get(doctype, {}).values() if _matches(doc, filters)]
        return [{name: doc.get(name) for name in fields} for doc in found]

    def _get(self, doctype: str, name: str, user: str) -> Doc:
        self._allow(user, doctype, "read")
        doc = self.docs.get(doctype, {}).get(name)
        if doc is None:
            raise Refused(404, "DoesNotExistError", f"{doctype} {name} not found")
        return doc

    def _insert(self, doctype: str, values: Doc, user: str) -> Doc:
        self._allow(user, doctype, "create")
        doc = {key: value for key, value in values.items() if key != "modified"}
        if doctype == "Sales Invoice":
            self._invoice(doc, user)
        self._unique(doctype, doc, None)
        doc["name"] = self._name(doctype, doc)
        if doctype == "User":
            doc.setdefault("enabled", 1)
            doc.setdefault("api_key", None)
        doc.setdefault("docstatus", 0)
        self.docs.setdefault(doctype, {})[doc["name"]] = self._touch(doc, user)
        return doc

    def _update(self, doctype: str, name: str, values: Doc, user: str) -> Doc:
        doc = self._get(doctype, name, user)
        self._allow(user, doctype, "write")
        if doc.get("docstatus", 0) != 0:
            raise Refused(403, "PermissionError", f"User {user} does not have doctype access")
        if "modified" in values and values["modified"] != doc["modified"]:
            raise Refused(
                417,
                "TimestampMismatchError",
                f"Error: {name} ({doctype}) has been modified after you have opened it.",
            )
        changed = {**doc, **{k: v for k, v in values.items() if k != "modified"}}
        if doctype == "Sales Invoice":
            self._invoice(changed, user)
        self._unique(doctype, changed, name)
        doc.update(changed)
        return self._touch(doc, user)

    def _invoice(self, doc: Doc, user: str) -> None:
        """What ERPNext checks and fills in on a draft."""
        # The receivable and income accounts are links the user must be able to read.
        self._allow(user, "Account", "read")
        # Without set_posting_time ERPNext dates the invoice today, whatever it was sent.
        if not int(doc.get("set_posting_time") or 0):
            doc["posting_date"] = self.today
        if doc.get("customer") not in self.docs.get("Customer", {}):
            raise Refused(
                417, "LinkValidationError", f"Could not find Customer: {doc.get('customer')}"
            )
        for item in doc.get("items", []):
            if item.get("item_code") not in self.docs.get("Item", {}):
                raise Refused(
                    417, "LinkValidationError", f"Could not find Item: {item.get('item_code')}"
                )
            amount = Decimal(str(item["qty"])) * Decimal(str(item["rate"]))
            item["amount"] = float(amount)
            item["rate"] = float(Decimal(str(item["rate"])))
        doc["net_total"] = float(sum(Decimal(str(i["amount"])) for i in doc.get("items", [])))
        doc.setdefault("due_date", doc.get("posting_date"))

    def _unique(self, doctype: str, doc: Doc, name: str | None) -> None:
        fieldname = _UNIQUE.get(doctype)
        if fieldname is None or doc.get(fieldname) is None:
            return
        value = doc[fieldname]
        for other_name, other in self.docs.get(doctype, {}).items():
            if other_name != name and other.get(fieldname) == value:
                raise Refused(417, "UniqueValidationError", f"{_LABELS[fieldname]} must be unique")

    def _name(self, doctype: str, doc: Doc) -> str:
        existing = self.docs.get(doctype, {})
        if doctype == "Customer":
            base = doc["customer_name"]
            count = sum(1 for other in existing if other == base or other.startswith(f"{base} - "))
            return base if count == 0 else f"{base} - {count}"
        if doctype == "Sales Invoice":
            return f"ACC-SINV-{doc['posting_date'][:4]}-{len(existing) + 1:05d}"
        keys = {"Item": "item_code", "Role": "role_name", "User": "email"}
        if doctype == "Custom Field":
            name = f"{doc['dt']}-{doc['fieldname']}"
        else:
            name = doc[keys[doctype]]
        if name in existing:
            raise Refused(409, "DuplicateEntryError", f"{doctype} {name} already exists")
        return str(name)

    def _allow(self, user: str, doctype: str, right: str) -> None:
        if user == ADMIN:
            return
        account = self.docs["User"][user]
        roles = {held["role"] for held in account.get("roles", [])}
        if not any(self.rules.get((doctype, role), {}).get(right) for role in roles):
            raise Refused(
                403,
                "PermissionError",
                f"User <strong>{user}</strong> does not have doctype access via role "
                f"permission for document <strong>{doctype}</strong>",
            )

    def _touch(self, doc: Doc, user: str) -> Doc:
        self._ticks += 1
        doc["modified"] = f"2026-12-04 05:00:00.{self._ticks:06d}"
        doc["modified_by"] = user
        return doc


def _matches(doc: Doc, filters: dict[str, Any]) -> bool:
    for name, wanted in filters.items():
        value = doc.get(name)
        if wanted == ["is", "not set"]:
            if value not in (None, ""):
                return False
        elif value != wanted:
            return False
    return True
