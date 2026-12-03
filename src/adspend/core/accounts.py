"""The agency's clients and ad accounts, parsed from the TOML file or from the app's JSON of the
same shape, and checked before anything runs.

Reading the file or calling the app is the caller's job, so this module stays free of I/O.
"""

import re
import tomllib
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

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


class _ConversionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    count: tuple[str, ...] = Field(min_length=1)
    # Lead generation often has no value; the conversion value is then zero.
    value: tuple[str, ...] = ()


class _AccountIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    platform: Platform
    account_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    currency: str
    timezone: str
    lookback_days: int | None = Field(default=None, ge=1, le=90)
    conversions: _ConversionsIn | None = None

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

    @model_validator(mode="after")
    def _account(self) -> "_AccountIn":
        normalized = normalize_account_id(self.platform, self.account_id)
        if self.platform is Platform.GOOGLE_ADS and self.conversions is not None:
            raise ValueError(
                "Google Ads counts conversions from the account's own settings; "
                "remove `conversions`"
            )
        return self.model_copy(update={"account_id": normalized})


class _ClientIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str = Field(min_length=1)
    accounts: tuple[_AccountIn, ...] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return check_client_id(value)


class _ConfigIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    clients: tuple[_ClientIn, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> "_ConfigIn":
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


def parse_accounts(text: str, source: str) -> tuple[Client, ...]:
    """Clients with their accounts; `source` names the file in error messages."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{source}: not valid TOML: {e}") from e
    try:
        parsed = _ConfigIn.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{source}: {describe(e)}") from e
    return tuple(_client(client) for client in parsed.clients)


def parse_accounts_document(data: object, source: str) -> tuple[Client, ...]:
    """Clients with their accounts from the app's JSON, which has the shape of the TOML file."""
    try:
        parsed = _ConfigIn.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{source}: {describe(e, 'document')}") from e
    return tuple(_client(client) for client in parsed.clients)


def all_accounts(clients: tuple[Client, ...]) -> tuple[AdAccount, ...]:
    return tuple(account for client in clients for account in client.accounts)


def _client(client: _ClientIn) -> Client:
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
