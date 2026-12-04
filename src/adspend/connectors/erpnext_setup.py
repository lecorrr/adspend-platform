"""What billing needs in ERPNext, made once with an administrator's key: two custom fields, two
items, a role that may read and write customers and draft invoices and nothing more, and the user
the billing run signs in as. Running it again changes nothing that is already right, and refuses
what it would have to break to set right.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from adspend.connectors.erpnext import CLIENT_FIELD, ITEM_CODES, KEY_FIELD, ErpNext
from adspend.core.billing import LineKind
from adspend.core.errors import ConfigError, ResponseShapeError
from adspend.core.models import JsonValue

ROLE = "Adspend Billing"
# What the role may do with each doctype. Submitting, cancelling, deleting and exporting stay
# with people. Invoices link the receivable and income accounts, which the user must be able to
# read for ERPNext to accept a draft.
RIGHTS: Mapping[str, frozenset[str]] = {
    "Sales Invoice": frozenset({"read", "write", "create"}),
    "Customer": frozenset({"read", "write", "create"}),
    "Item": frozenset({"read"}),
    "Account": frozenset({"read"}),
}
# Every right a rule has; the ones not granted above are kept off.
_FLAGS = (
    "select", "read", "write", "create", "delete", "submit", "cancel", "amend", "report",
    "export", "import", "share", "print", "email",
)  # fmt: skip
_MANAGER = "frappe.core.page.permission_manager.permission_manager"
_ITEM_NAMES = {LineKind.SPEND: "Advertising spend", LineKind.FEE: "Agency fee"}


@dataclass(frozen=True, slots=True)
class Field:
    doctype: str
    fieldname: str
    label: str
    insert_after: str
    read_only: bool
    description: str


FIELDS = (
    # An accountant links a customer entered by hand before by filling this in.
    Field(
        "Customer",
        CLIENT_FIELD,
        "Adspend client id",
        "customer_name",
        read_only=False,
        description="The client's id in adspend; links this customer to its monthly invoices.",
    ),
    Field(
        "Sales Invoice",
        KEY_FIELD,
        "Adspend billing key",
        "customer",
        read_only=True,
        description="The client and month this invoice bills; set by adspend's billing run.",
    ),
)


@dataclass(frozen=True, slots=True)
class Step:
    what: str
    done: str


async def set_up(api: ErpNext, company: str, user: str) -> tuple[Step, ...]:
    steps = [await _company(api, company)]
    steps += [await _field(api, field) for field in FIELDS]
    steps += [await _item(api, code, _ITEM_NAMES[kind]) for kind, code in ITEM_CODES.items()]
    steps += [await _role(api), await _rights(api), await _user(api, user)]
    return tuple(steps)


async def has_key(api: ErpNext, user: str) -> bool:
    document = await api.get("User", user)
    return bool(document and document.get("api_key"))


async def new_key(api: ErpNext, user: str) -> tuple[str, str]:
    """A new secret for the user, and its key; the secret it had stops working."""
    keys = await api.run("frappe.core.doctype.user.user.generate_keys", {"user": user})
    if not isinstance(keys, dict):
        raise ResponseShapeError("ERPNext", "generate_keys did not answer with the keys")
    key, secret = keys.get("api_key"), keys.get("api_secret")
    if not isinstance(key, str) or not isinstance(secret, str) or not key or not secret:
        raise ResponseShapeError("ERPNext", "generate_keys did not answer with the keys")
    return key, secret


async def _company(api: ErpNext, company: str) -> Step:
    document = await api.get("Company", company)
    if document is None:
        raise ConfigError(
            f"ERPNext has no company {company!r}; ADSPEND_ERPNEXT__COMPANY names it as ERPNext does"
        )
    currency = document.get("default_currency")
    if currency != "UAH":
        raise ConfigError(
            f"{company} keeps its books in {currency}, and billing invoices hryvnias; "
            "bill a company whose currency is UAH"
        )
    return Step(f"company {company}", "in place, in UAH")


async def _field(api: ErpNext, field: Field) -> Step:
    name = f"{field.doctype}-{field.fieldname}"
    what = f"field {field.doctype}.{field.fieldname}"
    existing = await api.get("Custom Field", name)
    if existing is None:
        values: dict[str, JsonValue] = {
            "dt": field.doctype,
            "fieldname": field.fieldname,
            "label": field.label,
            "fieldtype": "Data",
            "insert_after": field.insert_after,
            "unique": 1,
            # An amended or duplicated invoice is another month's draft, not this one's.
            "no_copy": 1,
            "read_only": int(field.read_only),
            "description": field.description,
        }
        await api.insert("Custom Field", values)
        return Step(what, "created")
    if existing.get("fieldtype") != "Data" or not existing.get("unique"):
        raise ConfigError(
            f"ERPNext has a field {name} that is not a unique Data field; billing finds "
            "customers and invoices by it, so remove that field and run setup again"
        )
    flags: dict[str, JsonValue] = {"no_copy": 1, "read_only": int(field.read_only)}
    if any(existing.get(flag) != value for flag, value in flags.items()):
        await api.update("Custom Field", name, flags)
        return Step(what, "updated")
    return Step(what, "in place")


async def _item(api: ErpNext, code: str, name: str) -> Step:
    existing = await api.get("Item", code)
    if existing is None:
        values: dict[str, JsonValue] = {
            "item_code": code,
            "item_name": name,
            "description": name,
            "item_group": "Services",
            "stock_uom": "Nos",
            "is_stock_item": 0,
            "is_sales_item": 1,
            "is_purchase_item": 0,
            "include_item_in_manufacturing": 0,
        }
        await api.insert("Item", values)
        return Step(f"item {code}", "created")
    if (
        existing.get("disabled")
        or existing.get("is_stock_item")
        or not existing.get("is_sales_item")
    ):
        raise ConfigError(
            f"the item {code} in ERPNext is disabled, a stock item or not for sale; "
            "invoices need it enabled, as a non-stock sales item"
        )
    return Step(f"item {code}", "in place")


async def _role(api: ErpNext) -> Step:
    if await api.get("Role", ROLE) is not None:
        return Step(f"role {ROLE}", "in place")
    # Desk access makes its users system users, who may use the REST API.
    await api.insert("Role", {"role_name": ROLE, "desk_access": 1})
    return Step(f"role {ROLE}", "created")


async def _rights(api: ErpNext) -> Step:
    rules = await _rules(api)
    others = sorted(set(rules) - set(RIGHTS))
    if others:
        raise ConfigError(
            f"the role {ROLE} also has rights on {', '.join(others)}; it should have none "
            "beyond billing's, so remove those in ERPNext's Role Permissions Manager"
        )
    missing = [doctype for doctype in RIGHTS if doctype not in rules]
    for doctype in missing:
        await api.run(f"{_MANAGER}.add", {"parent": doctype, "role": ROLE, "permlevel": 0})
    if missing:
        # A new rule comes with ERPNext's defaults, which grant more than reading.
        rules = await _rules(api)
    changed = bool(missing)
    for doctype, rights in RIGHTS.items():
        rule = rules.get(doctype, {})
        for flag in _FLAGS:
            wanted = int(flag in rights)
            if rule.get(flag, 0) != wanted:
                args: dict[str, JsonValue] = {
                    "doctype": doctype,
                    "role": ROLE,
                    "permlevel": 0,
                    "ptype": flag,
                    "value": wanted,
                }
                await api.run(f"{_MANAGER}.update", args)
                changed = True
    summary = "; ".join(f"{d}: {', '.join(sorted(r))}" for d, r in RIGHTS.items())
    return Step(f"rights of {ROLE}", f"{'set' if changed else 'in place'}: {summary}")


async def _rules(api: ErpNext) -> dict[str, dict[str, JsonValue]]:
    """The role's rules at permission level 0, by doctype."""
    answer = await api.run(f"{_MANAGER}.get_permissions", {"role": ROLE})
    if not isinstance(answer, list):
        raise ResponseShapeError("ERPNext", "get_permissions did not answer with a list")
    return {
        str(rule["parent"]): rule
        for rule in answer
        if isinstance(rule, dict) and rule.get("permlevel") == 0 and not rule.get("if_owner")
    }


async def _user(api: ErpNext, user: str) -> Step:
    document = await api.get("User", user)
    if document is None:
        values: dict[str, JsonValue] = {
            "email": user,
            "first_name": "Adspend billing",
            "user_type": "System User",
            "send_welcome_email": 0,
            "roles": [{"role": ROLE}],
        }
        await api.insert("User", values)
        return Step(f"user {user}", "created")
    if not document.get("enabled"):
        raise ConfigError(
            f"the user {user} is disabled in ERPNext; enable it there if billing should run as it"
        )
    roles = document.get("roles")
    held = (
        {r.get("role") for r in roles if isinstance(r, dict)} if isinstance(roles, list) else set()
    )
    if held - {ROLE}:
        raise ConfigError(
            f"the user {user} also has the roles {', '.join(sorted(map(str, held - {ROLE})))}; "
            f"billing's user should have {ROLE} alone"
        )
    if ROLE not in held:
        await api.update("User", user, {"roles": [{"role": ROLE}]})
        return Step(f"user {user}", f"given the role {ROLE}")
    return Step(f"user {user}", "in place")
