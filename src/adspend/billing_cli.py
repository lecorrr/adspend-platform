"""The billing commands of `adspend`: `erpnext setup` once, with an administrator's key, then
`bill` each month, with the billing user's."""

import argparse
from collections import Counter
from collections.abc import Sized
from datetime import date

from adspend import loading
from adspend.core.billing import MonthStatements, Statement, month_name, previous_month
from adspend.core.dates import AGENCY_TIMEZONE, local_today
from adspend.core.invoices import Outcome
from adspend.core.models import Run
from adspend.invoicing import InvoiceResult
from adspend.settings import Settings

# Where setup writes the billing user's key, in the data folder, which git ignores.
KEY_FILE = "erpnext-billing.env"
# How each outcome is marked: NOTE asks an accountant to look, FAIL to run the month again.
_MARKS = {
    Outcome.CREATED: "ok  ",
    Outcome.UPDATED: "ok  ",
    Outcome.UNCHANGED: "ok  ",
    Outcome.SUBMITTED: "ok  ",
    Outcome.EDITED: "NOTE",
    Outcome.DIFFERS: "NOTE",
    Outcome.CANCELLED: "NOTE",
    Outcome.FAILED: "FAIL",
}


def add_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    erpnext = commands.add_parser(
        "erpnext", help="set ERPNext up for billing, with an administrator's key"
    )
    steps = erpnext.add_subparsers(required=True, metavar="step")
    setup = steps.add_parser(
        "setup",
        help="the fields, items, role and user that billing needs; what is right stays as it is",
    )
    setup.add_argument(
        "--new-key",
        action="store_true",
        help="give the billing user a new secret even if it has one; the old one stops working",
    )
    setup.set_defaults(handler=_setup)

    bill = commands.add_parser(
        "bill", help="a month's invoices as drafts in ERPNext, from the spend in the warehouse"
    )
    bill.add_argument("--month", type=_month, help="YYYY-MM (default: last month)")
    bill.add_argument(
        "--dry-run", action="store_true", help="show the month's statements and send nothing"
    )
    bill.set_defaults(handler=_bill)


def _setup(args: argparse.Namespace, settings: Settings) -> int:
    done = loading.set_up_erpnext(settings, settings.data_dir / KEY_FILE, new_key=args.new_key)
    for step in done.steps:
        print(f"ok   {step.what}: {step.done}")
    user = settings.erpnext.billing_user
    if done.key_file is None:
        print(f"ok   key of {user}: it has one; --new-key gives it another")
    else:
        print(
            f"ok   key of {user}: written to {done.key_file}, readable by you alone; "
            "put its two lines in .env, or in the secret the billing job reads"
        )
    return 0


def _bill(args: argparse.Namespace, settings: Settings) -> int:
    today = local_today(Run.start().started_at, AGENCY_TIMEZONE)
    month: date = args.month or previous_month(today)
    made = loading.month_statements(settings, month)
    for skipped in made.skipped:
        print(f"skip {skipped.client_id:<16} {skipped.reason}")
    if args.dry_run:
        for statement in made.statements:
            _print_statement(statement)
        print(f"{month_name(month)}: {_count(made.statements, 'statement')}; dry run, nothing sent")
        return 0
    results = loading.send_statements(settings, made.statements) if made.statements else ()
    for result in results:
        _print_result(result)
    return _summary(made, results)


def _print_statement(statement: Statement) -> None:
    print(
        f"     {statement.client_id:<16} {statement.client_name}, due {statement.due_date}: "
        f"{statement.total_uah:,.2f} UAH"
    )
    for line in statement.lines:
        print(f"       {line.kind:<5} {line.amount_uah:>16,.2f}  {line.description}")


def _print_result(result: InvoiceResult) -> None:
    statement = result.statement
    invoice = f" {result.invoice}" if result.invoice else ""
    line = f"{_MARKS[result.outcome]} {statement.client_id:<16} {result.outcome}{invoice}"
    # The detail of a failure or a difference says the amounts itself.
    print(
        f"{line}: {result.detail}" if result.detail else f"{line}, {statement.total_uah:,.2f} UAH"
    )


def _summary(made: MonthStatements, results: tuple[InvoiceResult, ...]) -> int:
    counts = Counter(result.outcome for result in results)
    outcomes = ", ".join(f"{counts[outcome]} {outcome}" for outcome in Outcome if counts[outcome])
    print(
        f"{month_name(made.month)}: {_count(made.statements, 'statement')}"
        + (f", {outcomes}" if outcomes else "")
        + f"; {_count(made.skipped, 'client')} skipped"
    )
    return 1 if counts[Outcome.FAILED] else 0


def _count(items: Sized, noun: str) -> str:
    return f"{len(items)} {noun}{'' if len(items) == 1 else 's'}"


def _month(value: str) -> date:
    try:
        return date.fromisoformat(f"{value}-01")
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"a month is YYYY-MM, got {value!r}") from e
