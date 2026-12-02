"""Rules every batch must pass before it replaces an account's window in the landing table."""

from collections.abc import Sequence

from adspend.core.dates import DateWindow
from adspend.core.errors import DataError
from adspend.core.models import AccountInfo, AdAccount, CampaignDay


def check_account(account: AdAccount, info: AccountInfo) -> None:
    """The platform must agree with the configuration, or every amount would be mislabeled."""
    if info.currency != account.currency:
        raise DataError(
            f"{account}: the platform reports currency {info.currency}, the configuration "
            f"says {account.currency}"
        )


def check_rows(account: AdAccount, window: DateWindow, rows: Sequence[CampaignDay]) -> None:
    """Refuse rows for another account, outside the window, in another currency, or repeated."""
    seen: set[tuple[str, object]] = set()
    for row in rows:
        where = f"{account}, campaign {row.campaign_id} on {row.day}"
        if row.platform is not account.platform or row.account_id != account.account_id:
            raise DataError(f"{where}: the row belongs to {row.platform}:{row.account_id}")
        if row.day not in window:
            raise DataError(f"{where}: outside the requested window {window}")
        if row.currency != account.currency:
            raise DataError(f"{where}: currency {row.currency}, expected {account.currency}")
        key = (row.campaign_id, row.day)
        if key in seen:
            raise DataError(f"{where}: the platform returned this campaign and day twice")
        seen.add(key)
