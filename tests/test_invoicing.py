from collections.abc import AsyncIterator, Sequence
from datetime import date
from decimal import Decimal

import httpx
import pytest

from adspend.connectors.erpnext import ErpNext, ErpNextConfig, ErpNextError, ErpNextInvoices
from adspend.connectors.erpnext_setup import new_key, set_up
from adspend.connectors.http import Http
from adspend.core.billing import Line, LineKind, Statement
from adspend.core.errors import AuthError
from adspend.core.invoices import Invoice, InvoiceDraft, Outcome
from adspend.invoicing import InvoiceResult, invoice_statements
from tests.erpnext_fake import FakeFrappe
from tests.erpnext_sites import Site, fake_site
from tests.support import BILLING_USER, Sleeps


def _statement(client_id: str, fee: str = "15000.00", name: str = "") -> Statement:
    return Statement(
        client_id=client_id,
        client_name=name or f"Client {client_id}",
        month=date(2026, 11, 1),
        due_date=date(2026, 12, 10),
        lines=(
            Line(LineKind.SPEND, "Meta advertising, November 2026", Decimal("80000.00")),
            Line(LineKind.FEE, "Agency fee, November 2026: the monthly minimum", Decimal(fee)),
        ),
    )


async def _bill(
    book: ErpNextInvoices, site: Site, statements: Sequence[Statement]
) -> list[InvoiceResult]:
    return list(await invoice_statements(book, site.company, statements))


async def _invoice(book: ErpNextInvoices, statement: Statement) -> Invoice:
    invoice = await book.invoice(statement.key)
    assert invoice is not None
    return invoice


async def test_a_statement_becomes_a_draft_for_a_new_customer_and_again_changes_nothing(
    site: Site, book: ErpNextInvoices
) -> None:
    statement = _statement(site.name("kvitka"))

    (first,) = await _bill(book, site, [statement])
    (second,) = await _bill(book, site, [statement])

    assert (first.outcome, second.outcome, second.invoice) == (
        Outcome.CREATED,
        Outcome.UNCHANGED,
        first.invoice,
    )
    invoice = await _invoice(book, statement)
    customer = await book.customer_of(statement.client_id)
    assert (invoice.customer, invoice.company, invoice.currency) == (customer, site.company, "UAH")
    assert (invoice.posting_date, invoice.due_date) == (date(2026, 11, 30), date(2026, 12, 10))
    assert [(line.kind, line.description, line.amount_uah) for line in invoice.lines] == [
        (line.kind, line.description, line.amount_uah) for line in statement.lines
    ]


async def test_the_runs_own_draft_follows_a_revised_statement(
    site: Site, book: ErpNextInvoices
) -> None:
    statement = _statement(site.name("kvitka"))
    await _bill(book, site, [statement])

    (result,) = await _bill(book, site, [_statement(statement.client_id, fee="16250.55")])

    assert result.outcome is Outcome.UPDATED
    assert (await _invoice(book, statement)).lines[-1].amount_uah == Decimal("16250.55")


async def test_a_draft_a_person_saved_is_left_as_they_made_it(
    site: Site, book: ErpNextInvoices
) -> None:
    statement = _statement(site.name("kvitka"))
    (made,) = await _bill(book, site, [statement])
    assert made.invoice is not None
    await site.edit("Sales Invoice", made.invoice, remarks="Checked against the contract")

    (result,) = await _bill(book, site, [_statement(statement.client_id, fee="16250.55")])

    assert result.outcome is Outcome.EDITED
    assert result.detail == "Administrator saved it last; left as they made it"
    assert (await _invoice(book, statement)).lines[-1].amount_uah == Decimal("15000.00")


async def test_a_submitted_invoice_is_compared_and_never_touched(
    site: Site, book: ErpNextInvoices
) -> None:
    statement = _statement(site.name("kvitka"))
    (made,) = await _bill(book, site, [statement])
    assert made.invoice is not None
    await site.submit(made.invoice)

    (same,) = await _bill(book, site, [statement])
    (revised,) = await _bill(book, site, [_statement(statement.client_id, fee="16250.55")])

    assert (same.outcome, revised.outcome) == (Outcome.SUBMITTED, Outcome.DIFFERS)
    assert revised.detail == (
        "submitted as spend 80,000.00 + fee 15,000.00 = 95,000.00 UAH; the statement is now "
        "spend 80,000.00 + fee 16,250.55 = 96,250.55 UAH"
    )


async def test_a_cancelled_invoice_is_left_alone(site: Site, book: ErpNextInvoices) -> None:
    statement = _statement(site.name("kvitka"))
    (made,) = await _bill(book, site, [statement])
    assert made.invoice is not None
    await site.submit(made.invoice)
    await site.cancel(made.invoice)

    (result,) = await _bill(book, site, [statement])

    assert (result.outcome, result.invoice) == (Outcome.CANCELLED, made.invoice)


async def test_a_customer_of_the_same_name_not_linked_to_a_client_is_not_taken_over(
    site: Site, admin: ErpNext, book: ErpNextInvoices
) -> None:
    client_id = site.name("by-hand")
    name = f"Entered by hand {client_id}"
    await admin.insert("Customer", {"customer_name": name, "customer_type": "Company"})
    other = _statement(site.name("other"))

    conflict, fine = await _bill(book, site, [_statement(client_id, name=name), other])

    assert conflict.outcome is Outcome.FAILED
    assert conflict.detail.endswith(
        f"set its Adspend client id to {client_id}; if not, rename one of them"
    )
    assert fine.outcome is Outcome.CREATED
    # An accountant links it, as the message says.
    await admin.update("Customer", name, {"adspend_client_id": client_id})
    (linked,) = await _bill(book, site, [_statement(client_id, name=name)])
    assert linked.outcome is Outcome.CREATED
    assert (await _invoice(book, _statement(client_id))).customer == name


async def test_the_billing_user_can_neither_submit_nor_change_a_submitted_invoice(
    site: Site, book: ErpNextInvoices, billing_key: tuple[str, str]
) -> None:
    statement = _statement(site.name("kvitka"))
    (made,) = await _bill(book, site, [statement])
    assert made.invoice is not None
    key, secret = billing_key
    async with site.client() as client:
        submitted = await client.post(
            f"{site.url}/api/v2/document/Sales%20Invoice/{made.invoice}/method/submit",
            headers={"Authorization": f"token {key}:{secret}"},
        )
    await site.submit(made.invoice)
    invoice = await _invoice(book, statement)

    with pytest.raises(ErpNextError, match="HTTP 403 on PUT") as raised:
        await book.update_invoice(invoice, InvoiceDraft(statement, invoice.customer, site.company))

    assert submitted.status_code == 403
    assert raised.value.kind == "PermissionError"


async def test_a_save_someone_made_in_between_is_not_overwritten(
    site: Site, book: ErpNextInvoices
) -> None:
    statement = _statement(site.name("kvitka"))
    await _bill(book, site, [statement])
    read = await _invoice(book, statement)
    revised = _statement(statement.client_id, fee="16250.55")
    await book.update_invoice(read, InvoiceDraft(revised, read.customer, site.company))

    with pytest.raises(ErpNextError, match="has been modified after you have opened it") as raised:
        await book.update_invoice(read, InvoiceDraft(statement, read.customer, site.company))

    assert raised.value.kind == "TimestampMismatchError"


async def test_a_billing_user_with_a_replaced_key_stops_the_run(site: Site, sleeps: Sleeps) -> None:
    async with site.client() as client:
        book = ErpNextInvoices(ErpNext(ErpNextConfig(site.url, "old", "key"), Http(client)))

        with pytest.raises(AuthError, match="the API key or secret is wrong"):
            await invoice_statements(book, site.company, [_statement("kvitka")])


@pytest.fixture
async def fake(sleeps: Sleeps) -> AsyncIterator[tuple[FakeFrappe, ErpNextInvoices]]:
    """A fake site set up for billing, for faults only a fake can stage."""
    site = fake_site()
    assert site.fake is not None
    async with site.client() as client:
        admin = ErpNext(ErpNextConfig(site.url, *site.admin_key), Http(client, sleep=sleeps))
        await set_up(admin, site.company, BILLING_USER)
        key = await new_key(admin, BILLING_USER)
        yield site.fake, ErpNextInvoices(ErpNext(ErpNextConfig(site.url, *key), Http(client)))


async def test_one_statement_failing_does_not_stop_the_others(
    fake: tuple[FakeFrappe, ErpNextInvoices],
) -> None:
    frappe, book = fake
    frappe.failures["POST /api/v2/document/Sales Invoice"] = httpx.Response(
        417,
        json={
            "errors": [
                {
                    "type": "FiscalYearError",
                    "message": "Date 30-11-2026 is not in any active Fiscal Year",
                }
            ]
        },
    )

    failed, made = await invoice_statements(
        book, "Adspend Agency", [_statement("kvitka"), _statement("nordic-gear")]
    )

    assert (failed.outcome, made.outcome) == (Outcome.FAILED, Outcome.CREATED)
    assert failed.detail == (
        "ERPNext: HTTP 417 on POST /document/Sales Invoice: FiscalYearError: Date 30-11-2026 is "
        "not in any active Fiscal Year"
    )
    assert [invoice["adspend_billing_key"] for invoice in frappe.invoices()] == [
        "nordic-gear/2026-11"
    ]


async def test_amounts_go_to_erpnext_exactly_as_the_statement_has_them(
    fake: tuple[FakeFrappe, ErpNextInvoices],
) -> None:
    frappe, book = fake

    await invoice_statements(book, "Adspend Agency", [_statement("kvitka", fee="0.10")])

    (sent,) = [r for r in frappe.requests if r.method == "POST" and "Sales" in r.url.path]
    assert b'"rate":"80000.00"' in sent.content.replace(b" ", b"")
    assert b'"rate":"0.10"' in sent.content.replace(b" ", b"")
