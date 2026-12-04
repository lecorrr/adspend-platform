"""Sends a month's statements to the accounting system as draft invoices, one client at a time.

Each client's customer is found by its client id, or created. A customer of the same name that
is not linked to any client is not taken over: it may be the client's, entered by hand before,
and an accountant decides. The invoice is found by the statement's key, so running the month
again finds what the last run made; what happens to it is core.invoices.plan's call.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from adspend.core.billing import Statement
from adspend.core.errors import AdspendError
from adspend.core.invoices import (
    InvoiceDraft,
    Outcome,
    amounts,
    describe_amounts,
    drafted_lines,
    plan,
)
from adspend.core.ports import InvoiceBook


class CustomerConflict(AdspendError):
    """The client has no customer yet, but one of its name exists unlinked."""


@dataclass(frozen=True, slots=True)
class InvoiceResult:
    statement: Statement
    outcome: Outcome
    # The accounting system's name for the invoice.
    invoice: str | None = None
    # What differs, who edited it, or what failed.
    detail: str = ""


async def invoice_statements(
    book: InvoiceBook, company: str, statements: Sequence[Statement]
) -> tuple[InvoiceResult, ...]:
    """Each statement's invoice. A failure is that statement's result and the rest go on; only
    a failure to sign in stops the run, since nothing else could succeed."""
    user = await book.user()
    results = []
    for statement in statements:
        try:
            results.append(await _invoice(book, company, user, statement))
        except AdspendError as e:
            results.append(InvoiceResult(statement, Outcome.FAILED, detail=str(e)))
    return tuple(results)


async def _invoice(
    book: InvoiceBook, company: str, user: str, statement: Statement
) -> InvoiceResult:
    draft = InvoiceDraft(statement, await _customer(book, statement), company)
    invoice = await book.invoice(statement.key)
    if invoice is None:
        created = await book.create_invoice(draft)
        return InvoiceResult(statement, Outcome.CREATED, created.name)
    outcome = plan(draft, invoice, user)
    detail = ""
    if outcome is Outcome.UPDATED:
        invoice = await book.update_invoice(invoice, draft)
    elif outcome is Outcome.EDITED:
        detail = f"{invoice.modified_by} saved it last; left as they made it"
    elif outcome is Outcome.DIFFERS:
        detail = (
            f"submitted as {describe_amounts(amounts(invoice.lines))}; the statement is now "
            f"{describe_amounts(amounts(drafted_lines(draft)))}"
        )
    return InvoiceResult(statement, outcome, invoice.name, detail)


async def _customer(book: InvoiceBook, statement: Statement) -> str:
    customer = await book.customer_of(statement.client_id)
    if customer is not None:
        return customer
    unlinked = await book.unlinked_customers_named(statement.client_name)
    if unlinked:
        raise CustomerConflict(
            f"ERPNext has a customer named {statement.client_name!r} that is not linked to a "
            f"client ({', '.join(unlinked)}): if it is this client, set its Adspend client id "
            f"to {statement.client_id}; if not, rename one of them"
        )
    return await book.create_customer(statement.client_id, statement.client_name)
