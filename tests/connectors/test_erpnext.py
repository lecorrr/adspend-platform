from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest

from adspend.connectors.erpnext import ErpNext, ErpNextConfig, ErpNextError, ErpNextInvoices
from adspend.connectors.http import Http, RetryPolicy
from adspend.core.billing import LineKind
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from adspend.core.invoices import InvoiceState
from tests.erpnext_fake import ADMIN_KEY, FakeFrappe
from tests.erpnext_sites import FAKE_URL
from tests.support import Sleeps


@pytest.fixture
def frappe() -> FakeFrappe:
    return FakeFrappe()


@pytest.fixture
async def api(frappe: FakeFrappe, sleeps: Sleeps) -> AsyncIterator[ErpNext]:
    async with httpx.AsyncClient(transport=frappe.transport()) as client:
        http = Http(client, retry=RetryPolicy(attempts=3), sleep=sleeps, jitter=lambda: 1.0)
        yield ErpNext(ErpNextConfig(FAKE_URL, *ADMIN_KEY), http)


def _error(status: int, kind: str, message: str = "") -> httpx.Response:
    problem = {"type": kind, **({"message": message} if message else {})}
    return httpx.Response(status, json={"errors": [problem]})


async def test_each_call_carries_the_key_and_a_name_is_one_path_segment(
    api: ErpNext, frappe: FakeFrappe
) -> None:
    await api.insert("Customer", {"customer_name": "A/B Testing Co", "customer_type": "Company"})

    found = await api.get("Customer", "A/B Testing Co")

    assert found is not None
    assert found["customer_name"] == "A/B Testing Co"
    request = frappe.requests[-1]
    assert request.headers["authorization"] == "token admin-key:admin-secret"
    assert request.url.raw_path == b"/api/v2/document/Customer/A%2FB%20Testing%20Co"


async def test_a_document_that_does_not_exist_is_none(api: ErpNext) -> None:
    assert await api.get("Sales Invoice", "ACC-SINV-2026-99999") is None


async def test_a_lookup_sends_its_filters_and_fields_as_json(
    api: ErpNext, frappe: FakeFrappe
) -> None:
    await api.insert("Customer", {"customer_name": "Kvitka", "adspend_client_id": "kvitka"})

    found = await api.find("Customer", {"adspend_client_id": "kvitka"}, ["name"])

    assert found == [{"name": "Kvitka"}]
    params = frappe.requests[-1].url.params
    assert (params["filters"], params["fields"]) == ('{"adspend_client_id": "kvitka"}', '["name"]')


async def test_a_method_that_returns_nothing_answers_none(api: ErpNext) -> None:
    await api.run(
        "frappe.core.page.permission_manager.permission_manager.add",
        {"parent": "Item", "role": "Adspend Billing", "permlevel": 0},
    )

    assert await api.run("frappe.auth.get_logged_user") == "Administrator"


async def test_a_wrong_key_is_an_auth_error(frappe: FakeFrappe, sleeps: Sleeps) -> None:
    async with httpx.AsyncClient(transport=frappe.transport()) as client:
        api = ErpNext(ErpNextConfig(FAKE_URL, "admin-key", "wrong"), Http(client, sleep=sleeps))

        with pytest.raises(AuthError, match=r"HTTP 401 on POST /method/frappe\.auth\.get_logged"):
            await api.run("frappe.auth.get_logged_user")


@pytest.mark.parametrize(
    ("answer", "kind", "message"),
    [
        (
            _error(417, "UniqueValidationError", "Adspend billing key must be unique"),
            "UniqueValidationError",
            "HTTP 417 on POST /document/Sales Invoice: UniqueValidationError: Adspend billing "
            "key must be unique",
        ),
        (
            _error(403, "PermissionError", "User <strong>b@x.ua</strong> does not have access"),
            "PermissionError",
            "User b@x.ua does not have access; run `adspend erpnext setup` to give the user its",
        ),
        # A named exception at 500 is a bug or bad data, the same however often it is tried.
        (_error(500, "DataError"), "DataError", "HTTP 500 on POST /document/Sales Invoice: DataE"),
        (_error(500, "ImportError"), "ImportError", ": ImportError"),
        (
            _error(417, "LinkValidationError", "Could not find Item: X &amp; Y"),
            "LinkValidationError",
            "Could not find Item: X & Y",
        ),
    ],
)
async def test_what_frappe_refuses_fails_at_once_with_its_type_and_plain_message(
    api: ErpNext, frappe: FakeFrappe, answer: httpx.Response, kind: str, message: str
) -> None:
    frappe.failures["/document/Sales Invoice"] = answer

    with pytest.raises(ErpNextError, match=message) as raised:
        await api.insert("Sales Invoice", {})

    assert (raised.value.kind, raised.value.transient) == (kind, False)
    assert len(frappe.requests) == 1


@pytest.mark.parametrize(
    "answer",
    [
        _error(508, "QueryDeadlockError"),
        httpx.Response(429, headers={"Retry-After": "7"}, json={}),
        # A proxy's page when the backend restarts.
        httpx.Response(502, text="<html>Bad Gateway</html>"),
    ],
)
async def test_deadlocks_throttling_and_gateways_are_tried_again(
    api: ErpNext, frappe: FakeFrappe, sleeps: Sleeps, answer: httpx.Response
) -> None:
    frappe.failures["/method/"] = answer

    assert await api.run("frappe.auth.get_logged_user") == "Administrator"
    assert len(sleeps.waits) == 1
    assert sleeps.waits[0] == (7.0 if answer.status_code == 429 else 1.0)


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx.Response(200, json=[1, 2]), "answered with no object"),
        (httpx.Response(200, json={"data": "x"}), "a document that is not an object"),
    ],
)
async def test_answers_of_another_shape_are_refused(
    api: ErpNext, frappe: FakeFrappe, answer: httpx.Response, message: str
) -> None:
    frappe.failures["/document/Item"] = answer

    with pytest.raises(ResponseShapeError, match=message):
        await api.get("Item", "ADSPEND-FEE")


async def test_a_list_of_something_else_than_documents_is_refused(
    api: ErpNext, frappe: FakeFrappe
) -> None:
    frappe.failures["/document/Customer"] = httpx.Response(200, json={"data": ["Kvitka"]})

    with pytest.raises(ResponseShapeError, match="the Customer list is not a list of documents"):
        await api.find("Customer", {}, ["name"])


def _invoice(**changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "name": "ACC-SINV-2026-00001",
        "docstatus": 1,
        "customer": "Kvitka Flowers",
        "company": "Adspend Agency",
        "currency": "UAH",
        "posting_date": "2026-11-30",
        "due_date": "2026-12-10",
        "adspend_billing_key": "kvitka/2026-11",
        "modified": "2026-12-04 05:00:00.000001",
        "modified_by": "Administrator",
        "items": [
            {"item_code": "ADSPEND-SPEND", "description": "Meta", "amount": 80000.0},
            {"item_code": "SUPPORT", "description": "Support hours", "amount": 1500.5},
        ],
    }
    return {**document, **changes}


async def test_an_invoice_reads_as_its_state_and_lines_by_item(
    api: ErpNext, frappe: FakeFrappe
) -> None:
    frappe.failures["/document/Sales Invoice/ACC"] = httpx.Response(200, json={"data": _invoice()})
    frappe.docs["Sales Invoice"] = {"x": {"adspend_billing_key": "kvitka/2026-11", "name": "ACC"}}

    invoice = await ErpNextInvoices(api).invoice("kvitka/2026-11")

    assert invoice is not None
    assert (invoice.state, invoice.posting_date, invoice.key) == (
        InvoiceState.SUBMITTED,
        date(2026, 11, 30),
        "kvitka/2026-11",
    )
    assert [(line.kind, line.amount_uah) for line in invoice.lines] == [
        (LineKind.SPEND, Decimal("80000.0")),
        (None, Decimal("1500.5")),
    ]


async def test_an_invoice_that_does_not_parse_is_refused(api: ErpNext, frappe: FakeFrappe) -> None:
    frappe.failures["/document/Sales Invoice/ACC"] = httpx.Response(
        200, json={"data": _invoice(docstatus=7)}
    )
    frappe.docs["Sales Invoice"] = {"x": {"adspend_billing_key": "kvitka/2026-11", "name": "ACC"}}

    with pytest.raises(ResponseShapeError, match="a sales invoice that does not parse"):
        await ErpNextInvoices(api).invoice("kvitka/2026-11")


async def test_an_invoice_deleted_between_finding_and_reading_it_is_tried_again_later(
    api: ErpNext, frappe: FakeFrappe
) -> None:
    frappe.docs["Sales Invoice"] = {"x": {"adspend_billing_key": "kvitka/2026-11", "name": "ACC"}}
    frappe.failures["/document/Sales Invoice/ACC"] = _error(404, "DoesNotExistError")

    with pytest.raises(ConnectorError, match="the invoice for kvitka/2026-11 went away") as raised:
        await ErpNextInvoices(api).invoice("kvitka/2026-11")
    assert raised.value.transient


async def test_the_signed_in_user_must_be_named(api: ErpNext, frappe: FakeFrappe) -> None:
    frappe.failures["/method/"] = httpx.Response(200, json={})

    with pytest.raises(ResponseShapeError, match="get_logged_user did not name a user"):
        await ErpNextInvoices(api).user()


async def test_reading_passes_on_every_refusal_but_a_missing_document(
    api: ErpNext, frappe: FakeFrappe
) -> None:
    frappe.failures["GET /api/v2/document/Item"] = _error(403, "PermissionError")

    with pytest.raises(ErpNextError, match="HTTP 403 on GET /document/Item/ADSPEND-FEE"):
        await api.get("Item", "ADSPEND-FEE")


async def test_a_document_saved_without_a_name_is_refused(api: ErpNext, frappe: FakeFrappe) -> None:
    frappe.failures["POST /api/v2/document/Customer"] = httpx.Response(200, json={"data": {}})

    with pytest.raises(ResponseShapeError, match="a document without a name"):
        await ErpNextInvoices(api).create_customer("kvitka", "Kvitka Flowers")
