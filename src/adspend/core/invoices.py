"""The month's invoice in ERPNext against its statement: what the billing run may do with it.

The run writes drafts and nothing else; an accountant checks and submits them. So a draft the run
saved last is brought up to date with the statement, and everything else is left as it is: a
draft someone else saved since, an invoice already submitted and a cancelled one. For a submitted
invoice the run still says whether its amounts match the statement, so a late revision of the
spend is noticed. No I/O here.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from adspend.core.billing import LineKind, Statement


class InvoiceState(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class InvoiceLine:
    # None for a line the billing run does not write, such as one an accountant added.
    kind: LineKind | None
    description: str
    amount_uah: Decimal


@dataclass(frozen=True, slots=True)
class Invoice:
    """A sales invoice as far as billing compares it."""

    name: str
    key: str
    state: InvoiceState
    customer: str
    company: str
    currency: str
    posting_date: date
    due_date: date | None
    lines: tuple[InvoiceLine, ...]
    # The version a save has to name, so it cannot overwrite a save it has not seen.
    modified: str
    modified_by: str


@dataclass(frozen=True, slots=True)
class InvoiceDraft:
    """A statement as the draft invoice of a customer, in the company's books."""

    statement: Statement
    customer: str
    company: str


class Outcome(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    # A draft someone else saved since the run did; theirs to finish.
    EDITED = "edited"
    SUBMITTED = "submitted"
    # Submitted, and its amounts no longer match the statement.
    DIFFERS = "differs"
    CANCELLED = "cancelled"
    FAILED = "failed"


def plan(draft: InvoiceDraft, invoice: Invoice, user: str) -> Outcome:
    """What becomes of the month's invoice; only UPDATED means saving it. `user` is the one the
    run signs in as."""
    if invoice.state is InvoiceState.CANCELLED:
        return Outcome.CANCELLED
    if invoice.state is InvoiceState.SUBMITTED:
        return Outcome.SUBMITTED if amounts(invoice.lines) == _drafted(draft) else Outcome.DIFFERS
    if invoice.modified_by != user:
        return Outcome.EDITED
    return Outcome.UNCHANGED if _same(draft, invoice) else Outcome.UPDATED


def amounts(lines: tuple[InvoiceLine, ...]) -> dict[LineKind | None, Decimal]:
    """The total of each kind of line."""
    totals: dict[LineKind | None, Decimal] = {}
    for line in lines:
        totals[line.kind] = totals.get(line.kind, Decimal(0)) + line.amount_uah
    return totals


def describe_amounts(totals: dict[LineKind | None, Decimal]) -> str:
    """ "spend 203,456.78 + fee 25,432.10 = 228,888.88 UAH"."""
    parts = [
        f"{kind or 'other'} {amount:,.2f}"
        for kind, amount in sorted(totals.items(), key=lambda item: _ORDER.index(item[0]))
    ]
    return f"{' + '.join(parts)} = {sum(totals.values(), Decimal(0)):,.2f} UAH"


_ORDER: tuple[LineKind | None, ...] = (LineKind.SPEND, LineKind.FEE, None)


def drafted_lines(draft: InvoiceDraft) -> tuple[InvoiceLine, ...]:
    return tuple(
        InvoiceLine(line.kind, line.description, line.amount_uah) for line in draft.statement.lines
    )


def _drafted(draft: InvoiceDraft) -> dict[LineKind | None, Decimal]:
    return amounts(drafted_lines(draft))


def _same(draft: InvoiceDraft, invoice: Invoice) -> bool:
    statement = draft.statement
    return (
        invoice.customer == draft.customer
        and invoice.company == draft.company
        and invoice.currency == "UAH"
        and invoice.posting_date == statement.posting_date
        and invoice.due_date == statement.due_date
        and invoice.lines == drafted_lines(draft)
    )
