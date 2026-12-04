from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from adspend.core.billing import Line, LineKind, Statement
from adspend.core.invoices import (
    Invoice,
    InvoiceDraft,
    InvoiceLine,
    InvoiceState,
    Outcome,
    amounts,
    describe_amounts,
    plan,
)

RUN = "adspend-billing@example.com"
STATEMENT = Statement(
    client_id="kvitka",
    client_name="Kvitka Flowers",
    month=date(2026, 11, 1),
    due_date=date(2026, 12, 10),
    lines=(
        Line(LineKind.SPEND, "Meta advertising, November 2026", Decimal("80000.00")),
        Line(LineKind.FEE, "Agency fee, November 2026: 12.5% of ...", Decimal("15000.00")),
    ),
)
DRAFT = InvoiceDraft(STATEMENT, customer="Kvitka Flowers", company="Adspend Agency")
# The invoice the last run made from that statement, as ERPNext gives it back.
SAVED = Invoice(
    name="ACC-SINV-2026-00001",
    key="kvitka/2026-11",
    state=InvoiceState.DRAFT,
    customer="Kvitka Flowers",
    company="Adspend Agency",
    currency="UAH",
    posting_date=date(2026, 11, 30),
    due_date=date(2026, 12, 10),
    lines=(
        InvoiceLine(LineKind.SPEND, "Meta advertising, November 2026", Decimal("80000.0")),
        InvoiceLine(LineKind.FEE, "Agency fee, November 2026: 12.5% of ...", Decimal("15000")),
    ),
    modified="2026-12-04 05:00:00.000001",
    modified_by=RUN,
)


def test_the_runs_own_draft_with_the_same_content_is_left_unchanged() -> None:
    assert plan(DRAFT, SAVED, RUN) is Outcome.UNCHANGED


@pytest.mark.parametrize(
    "change",
    [
        {"customer": "Kvitka Flowers - 1"},
        {"company": "Other Company"},
        {"currency": "USD"},
        {"posting_date": date(2026, 12, 4)},
        {"due_date": None},
        {"lines": SAVED.lines[:1]},
        {"lines": (SAVED.lines[0], replace(SAVED.lines[1], description="Agency fee"))},
        {"lines": (SAVED.lines[0], replace(SAVED.lines[1], amount_uah=Decimal("15000.01")))},
    ],
)
def test_the_runs_own_draft_that_differs_in_anything_it_writes_is_updated(
    change: dict[str, object],
) -> None:
    assert plan(DRAFT, replace(SAVED, **change), RUN) is Outcome.UPDATED  # type: ignore[arg-type]


def test_a_draft_someone_else_saved_last_is_theirs() -> None:
    edited = replace(SAVED, modified_by="accountant@agency.ua", lines=SAVED.lines[:1])

    assert plan(DRAFT, edited, RUN) is Outcome.EDITED


def test_a_submitted_invoice_matches_by_its_amounts_whatever_its_wording() -> None:
    submitted = replace(
        SAVED,
        state=InvoiceState.SUBMITTED,
        modified_by="accountant@agency.ua",
        lines=tuple(replace(line, description="Services") for line in SAVED.lines),
    )

    assert plan(DRAFT, submitted, RUN) is Outcome.SUBMITTED
    assert plan(DRAFT, replace(submitted, lines=submitted.lines[1:]), RUN) is Outcome.DIFFERS


def test_an_extra_line_an_accountant_added_makes_a_submitted_invoice_differ() -> None:
    extra = InvoiceLine(None, "Consulting", Decimal("1000"))
    submitted = replace(SAVED, state=InvoiceState.SUBMITTED, lines=(*SAVED.lines, extra))

    assert plan(DRAFT, submitted, RUN) is Outcome.DIFFERS
    assert describe_amounts(amounts(submitted.lines)) == (
        "spend 80,000.00 + fee 15,000.00 + other 1,000.00 = 96,000.00 UAH"
    )


def test_a_cancelled_invoice_is_left_alone() -> None:
    assert plan(DRAFT, replace(SAVED, state=InvoiceState.CANCELLED), RUN) is Outcome.CANCELLED
