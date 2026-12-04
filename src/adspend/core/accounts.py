"""The agency's clients, their ad accounts and their contract terms, parsed from the TOML file or
from the app's JSON of the same shape, and checked before anything runs.

Reading the file or calling the app is the caller's job, so this module stays free of I/O.
"""

import re
import tomllib
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from adspend.core.errors import ConfigError
from adspend.core.models import (
    DEFAULT_CONVERSIONS,
    DEFAULT_LOOKBACK_DAYS,
    AdAccount,
    Client,
    ConversionSpec,
    check_currency,
)
from adspend.core.platforms import Platform
from adspend.core.validation import describe

_SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
_DIGITS = re.compile(r"\d+")


# The input models are public: the app builds its JSON from them and checks its forms with them,
# so the file, the app and the job follow one set of rules.


class ConversionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    count: tuple[str, ...] = Field(min_length=1)
    # Lead generation often has no value; the conversion value is then zero.
    value: tuple[str, ...] = ()


class AccountIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    platform: Platform
    account_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    currency: str
    timezone: str
    lookback_days: int | None = Field(default=None, ge=1, le=90)
    conversions: ConversionsIn | None = None

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        return check_currency(value)

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"unknown time zone: {value!r}") from e
        return value

    # Field validators run in the order the fields are declared, so the platform is known here;
    # a platform that failed its own check leaves nothing to check against.
    @field_validator("account_id")
    @classmethod
    def _account_id(cls, value: str, info: ValidationInfo) -> str:
        platform = info.data.get("platform")
        return normalize_account_id(platform, value) if platform else value

    @field_validator("conversions")
    @classmethod
    def _conversions(
        cls, value: ConversionsIn | None, info: ValidationInfo
    ) -> ConversionsIn | None:
        if info.data.get("platform") is Platform.GOOGLE_ADS and value is not None:
            raise ValueError(
                "Google Ads counts conversions from the account's own settings; "
                "remove `conversions`"
            )
        return value


class BillingIn(BaseModel):
    """A client's contract terms, as the accounts file's billing table and the app give them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # The agency's fee as a share of the month's ad spend: 12.5 is 12.5 %.
    fee_percent: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)
    # The least the fee comes to in a month with spend.
    minimum_fee_uah: Decimal = Field(default=Decimal(0), ge=0, max_digits=14, decimal_places=2)
    # True when the agency buys the media and invoices the spend on; false when the client pays
    # the platforms itself and is invoiced the fee alone.
    invoices_spend: bool
    # Days after the month's last day until the invoice is due.
    payment_days: int = Field(default=10, ge=0, le=120)


class ClientIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str = Field(min_length=1)
    accounts: tuple[AccountIn, ...] = Field(min_length=1)
    # Without terms the client is not billed.
    billing: BillingIn | None = None

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return check_client_id(value)


class AccountsDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    clients: tuple[ClientIn, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> "AccountsDocument":
        client_ids = [client.id for client in self.clients]
        duplicates = {cid for cid in client_ids if client_ids.count(cid) > 1}
        if duplicates:
            raise ValueError(f"client ids appear more than once: {sorted(duplicates)}")
        keys = [(a.platform, a.account_id) for client in self.clients for a in client.accounts]
        repeated = sorted({f"{p}:{a}" for p, a in keys if keys.count((p, a)) > 1})
        if repeated:
            raise ValueError(f"ad accounts appear more than once: {repeated}")
        return self


def check_client_id(value: str) -> str:
    """A client id names the client in every table and report, so it is a plain slug."""
    if not _SLUG.fullmatch(value):
        raise ValueError(f"client ids are lowercase letters, digits and dashes: {value!r}")
    return value


def normalize_account_id(platform: Platform, account_id: str) -> str:
    """The id as the API expects it: Google Ads without dashes, Meta without the act_ prefix."""
    value = account_id.strip()
    if platform is Platform.GOOGLE_ADS:
        value = value.replace("-", "")
        if not (_DIGITS.fullmatch(value) and len(value) == 10):
            raise ValueError(f"a Google Ads customer id has 10 digits: {account_id!r}")
    elif platform is Platform.META:
        value = value.removeprefix("act_")
        if not _DIGITS.fullmatch(value):
            raise ValueError(
                f"a Meta ad account id is digits, optionally after act_: {account_id!r}"
            )
    elif not _DIGITS.fullmatch(value):
        raise ValueError(f"a TikTok advertiser id is digits: {account_id!r}")
    return value


def read_accounts_toml(text: str, source: str) -> AccountsDocument:
    """The file as written, defaults not yet applied; `source` names it in error messages.

    Numbers with a fraction are read as exact decimals: a fee of 12.5 % stays 12.5.
    """
    try:
        data = tomllib.loads(text, parse_float=Decimal)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{source}: not valid TOML: {e}") from e
    try:
        return AccountsDocument.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{source}: {describe(e)}") from e


def parse_accounts(text: str, source: str) -> tuple[Client, ...]:
    """Clients with their accounts; `source` names the file in error messages."""
    return tuple(_client(client) for client in read_accounts_toml(text, source).clients)


def parse_accounts_document(data: object, source: str) -> tuple[Client, ...]:
    """Clients with their accounts from the app's JSON, which has the shape of the TOML file."""
    try:
        parsed = AccountsDocument.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{source}: {describe(e, 'document')}") from e
    return tuple(_client(client) for client in parsed.clients)


def all_accounts(clients: tuple[Client, ...]) -> tuple[AdAccount, ...]:
    return tuple(account for client in clients for account in client.accounts)


def _client(client: ClientIn) -> Client:
    accounts = tuple(
        AdAccount(
            client_id=client.id,
            platform=account.platform,
            account_id=account.account_id,
            name=account.name,
            currency=account.currency,
            timezone=account.timezone,
            conversions=(
                ConversionSpec(account.conversions.count, account.conversions.value)
                if account.conversions
                else DEFAULT_CONVERSIONS[account.platform]
            ),
            lookback_days=account.lookback_days or DEFAULT_LOOKBACK_DAYS[account.platform],
        )
        for account in client.accounts
    )
    return Client(id=client.id, name=client.name, accounts=accounts)
