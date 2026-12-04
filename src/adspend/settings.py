"""Configuration from the environment and .env, validated before anything runs.

In synthetic mode every platform is the local fake server and no credential is needed. In live
mode the connectors call the real APIs, sandbox or production depending on the accounts, and the
credentials for each platform in use must be set. Independently, the landing tables live in a
local DuckDB file or in BigQuery, and the raw archive on disk or in Cloud Storage.

Billing reads the warehouse's models and writes draft invoices to ERPNext, with the key of a
user that `adspend erpnext setup` makes with an administrator's key. The assistant's commands call
Gemini with a key from Google AI Studio.

ADSPEND_ENV_FILE names a file to read instead of .env; the Cloud Run job mounts its secrets as one.
"""

import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from adspend.assistant.config import DEFAULT_MODEL, GeminiConfig, Thinking
from adspend.connectors.erpnext import ErpNextConfig
from adspend.connectors.google_ads import GoogleAdsConfig
from adspend.connectors.meta import MetaConfig
from adspend.connectors.nbu import NbuConfig
from adspend.connectors.tiktok import TikTokConfig
from adspend.core.errors import ConfigError

# What the fake server accepts in place of every credential.
_SYNTHETIC_CREDENTIAL = "synthetic"
_ACCOUNTS_DOC = "docs/setup/accounts.md"
_GOOGLE_CLOUD_DOC = "docs/setup/google-cloud.md"
_ERPNEXT_DOC = "docs/setup/erpnext.md"
_ASSISTANT_DOC = "docs/setup/assistant.md"
# Google's rules for project ids, dataset names and bucket names; they also keep the names safe
# to write into SQL and object paths.
_PROJECT = r"^([a-z][a-z0-9-]{4,28}[a-z0-9])?$"
_DATASET = r"^[A-Za-z0-9_]{1,1024}$"
_BUCKET = r"^([a-z0-9][a-z0-9._-]{1,220}[a-z0-9])?$"
# Credentials go over HTTPS, or plain HTTP to this machine alone.
_SERVICE_URL = re.compile(r"https://[A-Za-z0-9.-]+(:\d+)?|http://(localhost|127\.0\.0\.1):\d+")
_EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class GoogleAdsSettings(BaseModel):
    base_url: str = "https://googleads.googleapis.com"
    api_version: str = "v26"
    # A URL, not a credential.
    token_url: str = "https://oauth2.googleapis.com/token"  # noqa: S105
    client_id: str = ""
    client_secret: SecretStr = SecretStr("")
    refresh_token: SecretStr = SecretStr("")
    login_customer_id: str = ""
    developer_token: SecretStr = SecretStr("")


class MetaSettings(BaseModel):
    base_url: str = "https://graph.facebook.com"
    api_version: str = "v26.0"
    access_token: SecretStr = SecretStr("")


class TikTokSettings(BaseModel):
    # The sandbox host; production accounts use https://business-api.tiktok.com instead.
    base_url: str = "https://sandbox-ads.tiktok.com"
    access_token: SecretStr = SecretStr("")


class NbuSettings(BaseModel):
    base_url: str = "https://bank.gov.ua"


class BigQuerySettings(BaseModel):
    project: str = Field(default="", pattern=_PROJECT)
    # The US multi-region, so loads from a free-tier bucket in a US region work.
    location: str = "US"
    landing_dataset: str = Field(default="adspend_landing", pattern=_DATASET)
    # Where dbt builds the models; read by transform/profiles.yml.
    analytics_dataset: str = Field(default="adspend_analytics", pattern=_DATASET)


class GcsSettings(BaseModel):
    bucket: str = Field(default="", pattern=_BUCKET)
    prefix: str = Field(default="raw", pattern=r"^[A-Za-z0-9._/-]+$")


class AppSettings(BaseModel):
    # The app's address. Empty: the clients and budgets come from the files instead, and no
    # pacing is sent anywhere.
    url: str = ""
    # Whom the identity token is for; the app's address unless the app was told otherwise.
    audience: str = ""
    # The token a local app accepts (its ADSPEND_WEB_API_TOKEN). Empty on Google Cloud, where
    # the job proves itself with its service account's identity token instead.
    token: SecretStr = SecretStr("")

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _service_url(value, "the app's address")


class ErpNextSettings(BaseModel):
    # The site's address, such as https://erp.agency.ua; http://localhost:8080 for the local one.
    url: str = ""
    # The company the invoices are for, as ERPNext names it.
    company: str = ""
    # The billing user's key and secret, which `adspend erpnext setup` writes to a file.
    api_key: str = ""
    api_secret: SecretStr = SecretStr("")
    # A System Manager's key and secret, for `adspend erpnext setup` alone.
    admin_api_key: str = ""
    admin_api_secret: SecretStr = SecretStr("")
    # The user the billing run signs in as; setup creates it with the billing role alone.
    billing_user: str = Field(default="adspend-billing@example.com", pattern=_EMAIL)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _service_url(value, "ERPNext's address")


class BillingSettings(BaseModel):
    # Days past a month's end that the warehouse must run through before the month is billed:
    # the daily run fetches recent days again, as the platforms revise them.
    settle_days: int = Field(default=3, ge=0, le=28)


class GeminiSettings(BaseModel):
    # A key from Google AI Studio. Never in git: .env, or Secret Manager on Google Cloud.
    api_key: SecretStr = SecretStr("")
    model: str = Field(default=DEFAULT_MODEL, pattern=r"^[a-z0-9][a-z0-9.-]*$")
    # Gemini 3 models take a thinking level; leave it empty for a model that does not.
    thinking: Thinking = "low"
    timeout_s: float = Field(default=60.0, gt=0)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ADSPEND_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    mode: Literal["synthetic", "live"] = "synthetic"
    fake_ads_url: str = "http://127.0.0.1:8070"
    accounts_file: Path = Path("config/accounts.synthetic.toml")
    budgets_file: Path = Path("config/budgets.synthetic.csv")
    data_dir: Path = Path("data")
    # The dbt project that `adspend daily` builds; its profiles.yml lives in the same folder.
    transform_dir: Path = Path("transform")
    http_timeout_s: float = Field(default=60.0, gt=0)
    retry_attempts: int = Field(default=5, ge=1)
    concurrency: int = Field(default=4, ge=1)
    google_ads: GoogleAdsSettings = Field(default_factory=GoogleAdsSettings)
    meta: MetaSettings = Field(default_factory=MetaSettings)
    tiktok: TikTokSettings = Field(default_factory=TikTokSettings)
    nbu: NbuSettings = Field(default_factory=NbuSettings)
    warehouse: Literal["duckdb", "bigquery"] = "duckdb"
    archive: Literal["local", "gcs"] = "local"
    bigquery: BigQuerySettings = Field(default_factory=BigQuerySettings)
    gcs: GcsSettings = Field(default_factory=GcsSettings)
    app: AppSettings = Field(default_factory=AppSettings)
    erpnext: ErpNextSettings = Field(default_factory=ErpNextSettings)
    billing: BillingSettings = Field(default_factory=BillingSettings)
    gemini: GeminiSettings = Field(default_factory=GeminiSettings)

    def google_ads_config(self) -> GoogleAdsConfig:
        google = self.google_ads
        if self.mode == "synthetic":
            return GoogleAdsConfig(
                base_url=self.fake_ads_url,
                api_version=google.api_version,
                token_url=f"{self.fake_ads_url}/token",
                client_id=_SYNTHETIC_CREDENTIAL,
                client_secret=_SYNTHETIC_CREDENTIAL,
                refresh_token=_SYNTHETIC_CREDENTIAL,
            )
        _require(
            "live mode",
            _ACCOUNTS_DOC,
            ADSPEND_GOOGLE_ADS__CLIENT_ID=google.client_id,
            ADSPEND_GOOGLE_ADS__CLIENT_SECRET=google.client_secret.get_secret_value(),
            ADSPEND_GOOGLE_ADS__REFRESH_TOKEN=google.refresh_token.get_secret_value(),
        )
        return GoogleAdsConfig(
            base_url=google.base_url,
            api_version=google.api_version,
            token_url=google.token_url,
            client_id=google.client_id,
            client_secret=google.client_secret.get_secret_value(),
            refresh_token=google.refresh_token.get_secret_value(),
            login_customer_id=google.login_customer_id.replace("-", "") or None,
            developer_token=google.developer_token.get_secret_value() or None,
        )

    def meta_config(self) -> MetaConfig:
        if self.mode == "synthetic":
            return MetaConfig(self.fake_ads_url, self.meta.api_version, _SYNTHETIC_CREDENTIAL)
        token = self.meta.access_token.get_secret_value()
        _require("live mode", _ACCOUNTS_DOC, ADSPEND_META__ACCESS_TOKEN=token)
        return MetaConfig(self.meta.base_url, self.meta.api_version, token)

    def tiktok_config(self) -> TikTokConfig:
        if self.mode == "synthetic":
            return TikTokConfig(self.fake_ads_url, _SYNTHETIC_CREDENTIAL)
        token = self.tiktok.access_token.get_secret_value()
        _require("live mode", _ACCOUNTS_DOC, ADSPEND_TIKTOK__ACCESS_TOKEN=token)
        return TikTokConfig(self.tiktok.base_url, token)

    def nbu_config(self) -> NbuConfig:
        return NbuConfig(self.fake_ads_url if self.mode == "synthetic" else self.nbu.base_url)

    def bigquery_project(self) -> str:
        _require(
            "The BigQuery warehouse",
            _GOOGLE_CLOUD_DOC,
            ADSPEND_BIGQUERY__PROJECT=self.bigquery.project,
        )
        return self.bigquery.project

    def erpnext_config(self) -> ErpNextConfig:
        """The billing user's key, for the billing run."""
        erpnext = self.erpnext
        secret = erpnext.api_secret.get_secret_value()
        _require(
            "Billing",
            _ERPNEXT_DOC,
            ADSPEND_ERPNEXT__URL=erpnext.url,
            ADSPEND_ERPNEXT__COMPANY=erpnext.company,
            ADSPEND_ERPNEXT__API_KEY=erpnext.api_key,
            ADSPEND_ERPNEXT__API_SECRET=secret,
        )
        return ErpNextConfig(erpnext.url, erpnext.api_key, secret)

    def erpnext_admin_config(self) -> ErpNextConfig:
        """An administrator's key, for setting ERPNext up."""
        erpnext = self.erpnext
        secret = erpnext.admin_api_secret.get_secret_value()
        _require(
            "Setting ERPNext up",
            _ERPNEXT_DOC,
            ADSPEND_ERPNEXT__URL=erpnext.url,
            ADSPEND_ERPNEXT__COMPANY=erpnext.company,
            ADSPEND_ERPNEXT__ADMIN_API_KEY=erpnext.admin_api_key,
            ADSPEND_ERPNEXT__ADMIN_API_SECRET=secret,
        )
        return ErpNextConfig(erpnext.url, erpnext.admin_api_key, secret)

    def gemini_config(self) -> GeminiConfig:
        key = self.gemini.api_key.get_secret_value()
        _require("The assistant", _ASSISTANT_DOC, ADSPEND_GEMINI__API_KEY=key)
        return GeminiConfig(api_key=key, model=self.gemini.model, thinking=self.gemini.thinking)

    def gcs_bucket(self) -> str:
        _require(
            "The Cloud Storage archive", _GOOGLE_CLOUD_DOC, ADSPEND_GCS__BUCKET=self.gcs.bucket
        )
        return self.gcs.bucket


def load_settings() -> Settings:
    """The settings, or a ConfigError that names each variable that is wrong.

    A missing .env is fine, but a file that ADSPEND_ENV_FILE names has to exist: without it, a
    job would run without its credentials.
    """
    env_file = os.environ.get("ADSPEND_ENV_FILE") or None
    if env_file is not None and not Path(env_file).is_file():
        raise ConfigError(f"ADSPEND_ENV_FILE names {env_file}, which is not a file")
    try:
        return Settings(_env_file=env_file or ".env")
    except ValidationError as e:
        problems = "; ".join(
            f"ADSPEND_{'__'.join(str(part) for part in item['loc']).upper()}: {item['msg']}"
            for item in e.errors()
        )
        raise ConfigError(f"invalid settings: {problems}") from e


def _service_url(value: str, what: str) -> str:
    value = value.rstrip("/")
    if value and not _SERVICE_URL.fullmatch(value):
        raise ValueError(
            f"{what} is https://host, or http://localhost or http://127.0.0.1 with a port, "
            "without a path; credentials never go out over plain HTTP"
        )
    return value


def _require(purpose: str, doc: str, **values: str) -> None:
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError(
            f"{purpose} needs {', '.join(missing)} in .env or the environment; see {doc}"
        )
