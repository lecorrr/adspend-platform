"""What the ingest service needs from the outside world. Adapters implement these."""

from collections.abc import Sequence
from datetime import date
from typing import Protocol

from adspend.core.billing import MonthSpend
from adspend.core.dates import DateWindow
from adspend.core.invoices import Invoice, InvoiceDraft
from adspend.core.models import (
    AccountInfo,
    AdAccount,
    Budget,
    CampaignDay,
    Client,
    Fetch,
    FxRate,
    LandedTotal,
    RawPage,
    Run,
)
from adspend.core.pacing import PacingRow
from adspend.core.platforms import Platform
from adspend.core.warehouse import (
    BudgetRow,
    CampaignOrder,
    CampaignRow,
    ClientInfo,
    DayRow,
    MonthRow,
)


class CampaignSource(Protocol):
    """An ad platform's reporting API."""

    @property
    def platform(self) -> Platform: ...

    async def account_info(self, account: AdAccount) -> AccountInfo: ...

    async def campaign_days(self, account: AdAccount, window: DateWindow) -> Fetch: ...


class FxSource(Protocol):
    async def rates(
        self, window: DateWindow, currencies: frozenset[str]
    ) -> tuple[tuple[FxRate, ...], tuple[RawPage, ...]]: ...


class RawArchive(Protocol):
    """Keeps responses exactly as received, so a window can be re-parsed without calling again."""

    def write(self, run: Run, name: str, window: DateWindow, pages: Sequence[RawPage]) -> str: ...


class LandingSink(Protocol):
    """The landing tables. Replacing a window is atomic and idempotent."""

    def replace_window(
        self, run: Run, account: AdAccount, window: DateWindow, rows: Sequence[CampaignDay]
    ) -> int: ...

    def replace_fx(self, run: Run, window: DateWindow, rates: Sequence[FxRate]) -> int: ...

    def replace_budgets(self, run: Run, budgets: Sequence[Budget]) -> int:
        """Replaces every budget with these, in one transaction."""
        ...

    def replace_clients(self, run: Run, clients: Sequence[Client]) -> int:
        """Replaces every client's id and name with these, in one transaction."""
        ...

    def totals(self) -> list[LandedTotal]: ...

    def close(self) -> None: ...


class PacingSource(Protocol):
    """The models' budget pacing, as the last dbt build left it."""

    def pacing(self) -> tuple[PacingRow, ...]: ...

    def close(self) -> None: ...


class MonthlySpendSource(Protocol):
    """The month's spend per client and platform, as the last dbt build left it."""

    def billing_month(self, month: date) -> MonthSpend: ...

    def close(self) -> None: ...


class ReportsSource(PacingSource, MonthlySpendSource, Protocol):
    """The models dbt built, read back."""


class WarehouseReader(PacingSource, Protocol):
    """The models the assistant's tools read, as the last dbt build left them. Every read covers
    complete days only, through `through_day`."""

    def through_day(self) -> date | None:
        """The last complete day the models cover; None before the first build."""
        ...

    def clients(self) -> tuple[ClientInfo, ...]: ...

    def months(
        self, client_id: str | None, first: date, last: date, by_platform: bool
    ) -> tuple[MonthRow, ...]:
        """The months from `first` to `last`, given by their first days; all clients for None."""
        ...

    def budgets(self, client_id: str | None, first: date, last: date) -> tuple[BudgetRow, ...]: ...

    def days(
        self, client_id: str, first: date, last: date, platform: Platform | None
    ) -> tuple[DayRow, ...]: ...

    def campaigns(
        self, client_id: str, first: date, last: date, order: CampaignOrder, limit: int
    ) -> tuple[CampaignRow, ...]:
        """The client's campaigns over the days, the highest by `order` first."""
        ...


class InvoiceBook(Protocol):
    """The accounting system's customers and sales invoices, as the billing run uses them."""

    async def user(self) -> str:
        """Who the run is signed in as."""
        ...

    async def customer_of(self, client_id: str) -> str | None: ...

    async def unlinked_customers_named(self, name: str) -> tuple[str, ...]:
        """Customers of that name that are not linked to any client."""
        ...

    async def create_customer(self, client_id: str, name: str) -> str: ...

    async def invoice(self, key: str) -> Invoice | None: ...

    async def create_invoice(self, draft: InvoiceDraft) -> Invoice: ...

    async def update_invoice(self, invoice: Invoice, draft: InvoiceDraft) -> Invoice:
        """Saves the draft over the invoice, unless someone saved the invoice since it was read."""
        ...
