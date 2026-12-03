"""What the ingest service needs from the outside world. Adapters implement these."""

from collections.abc import Sequence
from typing import Protocol

from adspend.core.dates import DateWindow
from adspend.core.models import (
    AccountInfo,
    AdAccount,
    Budget,
    CampaignDay,
    Fetch,
    FxRate,
    LandedTotal,
    RawPage,
    Run,
)
from adspend.core.pacing import PacingRow
from adspend.core.platforms import Platform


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

    def totals(self) -> list[LandedTotal]: ...

    def close(self) -> None: ...


class PacingSource(Protocol):
    """The models' budget pacing, as the last dbt build left it."""

    def pacing(self) -> tuple[PacingRow, ...]: ...

    def close(self) -> None: ...
