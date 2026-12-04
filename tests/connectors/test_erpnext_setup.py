from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from adspend.connectors.erpnext import ErpNext, ErpNextConfig
from adspend.connectors.erpnext_setup import RIGHTS, ROLE, has_key, new_key, set_up
from adspend.connectors.http import Http, RetryPolicy
from adspend.core.errors import AuthError, ConfigError, ResponseShapeError
from tests.erpnext_fake import ADMIN_KEY, FakeFrappe
from tests.erpnext_sites import FAKE_URL, Site
from tests.support import BILLING_USER, Sleeps

_RIGHTS = (
    "select", "read", "write", "create", "delete", "submit", "cancel", "amend", "report",
    "export", "import", "share", "print", "email",
)  # fmt: skip


async def _rights_of_the_role(admin: ErpNext) -> dict[str, set[str]]:
    rules = await admin.run(
        "frappe.core.page.permission_manager.permission_manager.get_permissions", {"role": ROLE}
    )
    assert isinstance(rules, list)
    return {
        str(rule["parent"]): {flag for flag in _RIGHTS if rule.get(flag)}
        for rule in rules
        if isinstance(rule, dict)
    }


async def test_setup_leaves_billing_exactly_what_it_needs_and_a_second_run_changes_nothing(
    site: Site, admin: ErpNext
) -> None:
    await set_up(admin, site.company, BILLING_USER)

    again = await set_up(admin, site.company, BILLING_USER)

    assert [step.done.split(":")[0] for step in again] == ["in place, in UAH"] + ["in place"] * 7
    assert await _rights_of_the_role(admin) == {d: set(r) for d, r in RIGHTS.items()}
    user: Any = await admin.get("User", BILLING_USER)
    assert [held["role"] for held in user["roles"]] == [ROLE]
    for name in ("Customer-adspend_client_id", "Sales Invoice-adspend_billing_key"):
        field = await admin.get("Custom Field", name)
        assert field is not None
        assert (field["fieldtype"], field["unique"], field["no_copy"]) == ("Data", 1, 1)
    item = await admin.get("Item", "ADSPEND-FEE")
    assert item is not None
    assert (item["is_stock_item"], item["is_sales_item"]) == (0, 1)


async def test_a_new_key_works_and_replaces_the_secret_it_had(
    site: Site, admin: ErpNext, sleeps: Sleeps
) -> None:
    await set_up(admin, site.company, BILLING_USER)
    first = await new_key(admin, BILLING_USER)

    second = await new_key(admin, BILLING_USER)

    assert await has_key(admin, BILLING_USER)
    assert second[0] == first[0]
    async with site.client() as client:
        http = Http(client, retry=RetryPolicy(attempts=1), sleep=sleeps)
        user = ErpNext(ErpNextConfig(site.url, *second), http)
        assert await user.run("frappe.auth.get_logged_user") == BILLING_USER
        with pytest.raises(AuthError):
            await ErpNext(ErpNextConfig(site.url, *first), http).run("frappe.auth.get_logged_user")


@pytest.fixture
def frappe() -> FakeFrappe:
    return FakeFrappe()


@pytest.fixture
async def fake_admin(frappe: FakeFrappe, sleeps: Sleeps) -> AsyncIterator[ErpNext]:
    async with httpx.AsyncClient(transport=frappe.transport()) as client:
        yield ErpNext(ErpNextConfig(FAKE_URL, *ADMIN_KEY), Http(client, sleep=sleeps))


async def test_on_a_new_site_setup_makes_each_thing(fake_admin: ErpNext) -> None:
    steps = await set_up(fake_admin, "Adspend Agency", BILLING_USER)

    assert [(step.what, step.done.split(":")[0]) for step in steps] == [
        ("company Adspend Agency", "in place, in UAH"),
        ("field Customer.adspend_client_id", "created"),
        ("field Sales Invoice.adspend_billing_key", "created"),
        ("item ADSPEND-SPEND", "created"),
        ("item ADSPEND-FEE", "created"),
        (f"role {ROLE}", "created"),
        (f"rights of {ROLE}", "set"),
        (f"user {BILLING_USER}", "created"),
    ]
    assert not await has_key(fake_admin, BILLING_USER)


async def test_rights_beyond_billings_are_taken_back(
    fake_admin: ErpNext, frappe: FakeFrappe
) -> None:
    await set_up(fake_admin, "Adspend Agency", BILLING_USER)
    frappe.rules[("Sales Invoice", ROLE)]["submit"] = 1

    (rights,) = [
        s for s in await set_up(fake_admin, "Adspend Agency", BILLING_USER) if "rights" in s.what
    ]

    assert rights.done.startswith("set: ")
    assert frappe.rules[("Sales Invoice", ROLE)]["submit"] == 0


async def test_a_user_without_its_role_is_given_it(fake_admin: ErpNext, frappe: FakeFrappe) -> None:
    await set_up(fake_admin, "Adspend Agency", BILLING_USER)
    frappe.docs["User"][BILLING_USER]["roles"] = []

    steps = await set_up(fake_admin, "Adspend Agency", BILLING_USER)

    assert steps[-1].done == f"given the role {ROLE}"
    assert frappe.docs["User"][BILLING_USER]["roles"] == [{"role": ROLE}]


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        (lambda f: f.docs["Company"].clear(), "ERPNext has no company 'Adspend Agency'"),
        (
            lambda f: f.docs["Company"]["Adspend Agency"].update(default_currency="USD"),
            "Adspend Agency keeps its books in USD, and billing invoices hryvnias",
        ),
        (
            lambda f: f.docs["Custom Field"]["Customer-adspend_client_id"].update(unique=0),
            "a field Customer-adspend_client_id that is not a unique Data field",
        ),
        (
            lambda f: f.docs["Item"]["ADSPEND-FEE"].update(disabled=1),
            "the item ADSPEND-FEE in ERPNext is disabled",
        ),
        (
            lambda f: f.rules.update({("Journal Entry", ROLE): {"read": 1}}),
            f"the role {ROLE} also has rights on Journal Entry",
        ),
        (
            lambda f: f.docs["User"][BILLING_USER]["roles"].append({"role": "System Manager"}),
            "also has the roles System Manager; billing's user should have Adspend Billing alone",
        ),
        (
            lambda f: f.docs["User"][BILLING_USER].update(enabled=0),
            f"the user {BILLING_USER} is disabled in ERPNext",
        ),
    ],
)
async def test_setup_refuses_what_it_would_have_to_break_to_set_right(
    fake_admin: ErpNext, frappe: FakeFrappe, break_it: object, message: str
) -> None:
    await set_up(fake_admin, "Adspend Agency", BILLING_USER)
    break_it(frappe)  # type: ignore[operator]

    with pytest.raises(ConfigError, match=message):
        await set_up(fake_admin, "Adspend Agency", BILLING_USER)


async def test_a_field_whose_flags_drifted_is_set_back(
    fake_admin: ErpNext, frappe: FakeFrappe
) -> None:
    await set_up(fake_admin, "Adspend Agency", BILLING_USER)
    frappe.docs["Custom Field"]["Customer-adspend_client_id"]["read_only"] = 1

    steps = await set_up(fake_admin, "Adspend Agency", BILLING_USER)

    assert steps[1].done == "updated"
    assert frappe.docs["Custom Field"]["Customer-adspend_client_id"]["read_only"] == 0


@pytest.mark.parametrize(
    "answer", [{"data": "a-key"}, {"data": {"api_key": "k", "api_secret": ""}}]
)
async def test_keys_of_another_shape_are_refused(
    fake_admin: ErpNext, frappe: FakeFrappe, answer: dict[str, object]
) -> None:
    await set_up(fake_admin, "Adspend Agency", BILLING_USER)
    frappe.failures["generate_keys"] = httpx.Response(200, json=answer)

    with pytest.raises(ResponseShapeError, match="generate_keys did not answer with the keys"):
        await new_key(fake_admin, BILLING_USER)


async def test_rules_of_another_shape_stop_setup(fake_admin: ErpNext, frappe: FakeFrappe) -> None:
    frappe.failures["get_permissions"] = httpx.Response(200, json={"data": {"rules": []}})

    with pytest.raises(ResponseShapeError, match="get_permissions did not answer with a list"):
        await set_up(fake_admin, "Adspend Agency", BILLING_USER)
