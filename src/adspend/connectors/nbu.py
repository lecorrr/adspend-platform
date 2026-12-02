"""Official hryvnia exchange rates from the National Bank of Ukraine's public API.

Ad accounts bill in their own currencies; the warehouse converts spend with these rates.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import httpx
from pydantic import TypeAdapter, ValidationError

from adspend.connectors.http import (
    Http,
    Model,
    decode_json,
    is_transient_status,
    raw_page,
    send_request,
)
from adspend.core.dates import DateWindow
from adspend.core.errors import ConnectorError, ResponseShapeError
from adspend.core.models import FxRate, JsonValue, RawPage

SOURCE = "nbu"


@dataclass(frozen=True, slots=True)
class NbuConfig:
    base_url: str


class _Rate(Model):
    cc: str
    rate: Decimal


_RATES = TypeAdapter(tuple[_Rate, ...])


class NbuRates:
    def __init__(self, config: NbuConfig, http: Http) -> None:
        self._config = config
        self._http = http

    async def rates(
        self, window: DateWindow, currencies: frozenset[str]
    ) -> tuple[tuple[FxRate, ...], tuple[RawPage, ...]]:
        """The rate of each currency on each day; the hryvnia itself is 1 so joins stay uniform."""
        rates: list[FxRate] = []
        pages: list[RawPage] = []
        for day in window.each_day():
            published, page = await self._day(day)
            pages.append(page)
            for currency in sorted(currencies):
                if currency == "UAH":
                    rates.append(FxRate(day, "UAH", Decimal(1)))
                    continue
                if currency not in published:
                    raise ResponseShapeError(SOURCE, f"no {currency} rate for {day}")
                rates.append(FxRate(day, currency, published[currency]))
        return tuple(rates), tuple(pages)

    async def _day(self, day: date) -> tuple[dict[str, Decimal], RawPage]:
        # The API takes a bare `json` flag; httpx would send it as `json=`.
        url = (
            f"{self._config.base_url}/NBUStatService/v1/statdirectory/exchange"
            f"?date={day:%Y%m%d}&json"
        )

        async def send() -> tuple[httpx.Request, httpx.Response, JsonValue]:
            request = self._http.client.build_request("GET", url)
            response = await send_request(SOURCE, self._http.client, request)
            if response.status_code != 200:
                raise ConnectorError(
                    SOURCE,
                    f"HTTP {response.status_code} for {day}",
                    transient=is_transient_status(response.status_code),
                )
            return request, response, decode_json(SOURCE, response)

        request, response, body = await self._http.call(SOURCE, send)
        try:
            items = _RATES.validate_python(body)
        except ValidationError as e:
            raise ResponseShapeError(SOURCE, f"unexpected rates for {day}: {e}") from e
        return {item.cc: item.rate for item in items}, raw_page(
            request, response, body, self._http.now()
        )
