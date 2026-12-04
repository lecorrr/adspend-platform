"""The warehouse as MCP tools: what the assistant, or any MCP client, may read.

Few tools, each with one job and read-only: the clients, their months with budgets, this month's
pacing, a client's days, and its campaigns. Arguments are checked before a query runs, and a
mistake the caller can fix comes back as a tool error that says how; an unknown client lists the
known ones. A warehouse that cannot be read is reported without its internals, which stay in the
log. Every result says through which day the data runs.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import date, timedelta
from typing import Annotated, Final, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from adspend import __version__
from adspend.core.errors import AdspendError
from adspend.core.pacing import PacingRowIn
from adspend.core.platforms import Platform
from adspend.core.ports import WarehouseReader
from adspend.core.warehouse import (
    MAX_CAMPAIGNS,
    MAX_DAYS,
    MAX_MONTHS,
    BudgetRow,
    CampaignOrder,
    CampaignRow,
    ClientInfo,
    DayRow,
    MonthRow,
)

log = logging.getLogger(__name__)

NAME: Final = "adspend-warehouse"
_INSTRUCTIONS = """\
Read-only reports from a digital marketing agency's ad spend warehouse: its clients' spend and \
results on Google Ads, Meta and TikTok, their monthly budgets and this month's pacing. Amounts \
are in hryvnias (UAH) at the National Bank of Ukraine's daily rate; ratios are ratios, so a CTR \
of 0.0138 is 1.38%. The data covers complete days only. Start with list_clients: the other \
tools take a client's id."""
_READ = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)
_MONTH = r"^\d{4}-(0[1-9]|1[0-2])$"

ClientIds = Annotated[
    tuple[str, ...],
    Field(description="Ids from list_clients; leave empty for every client.", max_length=50),
]
ClientId = Annotated[str, Field(description="A client's id from list_clients.")]
FirstDay = Annotated[date, Field(description="The first day, YYYY-MM-DD.")]
LastDay = Annotated[
    date, Field(description=f"The last day, YYYY-MM-DD; at most {MAX_DAYS} days from the first.")
]


class ClientsResult(BaseModel):
    through_day: date | None = Field(description="The last complete day in the warehouse.")
    currency: Literal["UAH"] = "UAH"
    clients: list[ClientInfo]


class MonthsResult(BaseModel):
    through_day: date | None = Field(
        description="The last complete day; the month it falls in is reported up to it."
    )
    months: list[MonthRow]
    budgets: list[BudgetRow] = Field(
        description="Each client's budget for the months asked, future ones included."
    )


class PacingResult(BaseModel):
    clients: list[PacingRowIn]


class DaysResult(BaseModel):
    through_day: date | None
    days: list[DayRow]


class CampaignsResult(BaseModel):
    through_day: date | None
    campaigns: list[CampaignRow]


def build_server(reader: WarehouseReader) -> MCPServer:
    """The tools over this reader. The server neither opens nor closes the reader."""
    server = MCPServer(NAME, instructions=_INSTRUCTIONS, version=__version__)
    tools = _Tools(reader)
    for tool in (
        tools.list_clients,
        tools.monthly_report,
        tools.pacing,
        tools.daily_spend,
        tools.top_campaigns,
    ):
        server.add_tool(tool, annotations=_READ, structured_output=True)
    return server


class _Tools:
    def __init__(self, reader: WarehouseReader) -> None:
        self._reader = reader

    def list_clients(self) -> ClientsResult:
        """The agency's clients: id, name, whether the app lists them now, and the first and last
        complete day with campaign data.

        Call it first. The other tools take a client's id, and a question names a client by its
        name, in any language or spelling. It also says through which day the data runs.
        """
        return ClientsResult(
            through_day=self._read(self._reader.through_day),
            clients=list(self._read(self._reader.clients)),
        )

    def monthly_report(
        self,
        first_month: Annotated[str, Field(pattern=_MONTH, description="The first month, YYYY-MM.")],
        last_month: Annotated[
            str,
            Field(
                pattern=_MONTH,
                description=f"The last month, YYYY-MM; at most {MAX_MONTHS} months in all.",
            ),
        ],
        client_ids: ClientIds = (),
        by_platform: Annotated[
            bool, Field(description="One row per platform, not one per client and month.")
        ] = False,
    ) -> MonthsResult:
        """Each client's months: spend, impressions, clicks, conversions and their value in UAH,
        CTR, cost per click, cost per conversion and ROAS, and the month's budget.

        The month of the last complete day is reported up to that day. A month without data has
        no row; budgets are listed for every month asked, future ones included.
        """
        first, last = _month(first_month), _month(last_month)
        if last < first:
            raise ToolError(f"last_month {last_month} comes before first_month {first_month}")
        if _months_between(first, last) > MAX_MONTHS:
            raise ToolError(f"ask for at most {MAX_MONTHS} months at a time")
        wanted = self._clients(client_ids)
        one = wanted[0] if len(wanted) == 1 else None
        months = self._read(lambda: self._reader.months(one, first, last, by_platform))
        budgets = self._read(lambda: self._reader.budgets(one, first, last))
        return MonthsResult(
            through_day=self._read(self._reader.through_day),
            months=[row for row in months if not wanted or row.client_id in wanted],
            budgets=[row for row in budgets if not wanted or row.client_id in wanted],
        )

    def pacing(self, client_ids: ClientIds = ()) -> PacingResult:
        """This month's spend so far against each client's budget, through the last complete day.

        pacing is the spend to date divided by the budget's share for the days elapsed: 1.081
        means 8.1% ahead of an even pace. Within 10% either way is on_track; below is under,
        above is over, and a client without a budget this month is no_budget.
        projected_spend_uah carries the daily average so far to the whole month.
        """
        wanted = self._clients(client_ids)
        rows = self._read(self._reader.pacing)
        return PacingResult(
            clients=[
                PacingRowIn.model_validate(asdict(row))
                for row in rows
                if not wanted or row.client_id in wanted
            ]
        )

    def daily_spend(
        self,
        client_id: ClientId,
        first_day: FirstDay,
        last_day: LastDay,
        platform: Annotated[
            Literal["", "google_ads", "meta", "tiktok"],
            Field(description="One platform only; leave empty for all of them."),
        ] = "",
    ) -> DaysResult:
        """One client's spend, impressions, clicks, conversions and their value per day, over
        its platforms or on one. A day after the last complete day has no row."""
        self._clients([client_id])
        _check_days(first_day, last_day)
        chosen = Platform(platform) if platform else None
        days = self._read(lambda: self._reader.days(client_id, first_day, last_day, chosen))
        return DaysResult(through_day=self._read(self._reader.through_day), days=list(days))

    def top_campaigns(
        self,
        client_id: ClientId,
        first_day: FirstDay,
        last_day: LastDay,
        order_by: Annotated[
            CampaignOrder, Field(description="What ranks the campaigns, the highest first.")
        ] = CampaignOrder.SPEND,
        limit: Annotated[
            int, Field(ge=1, le=MAX_CAMPAIGNS, description="How many campaigns to return.")
        ] = 5,
    ) -> CampaignsResult:
        """One client's campaigns over a span of days, ranked, with the same measures as
        monthly_report. For a month, give its first and last day."""
        self._clients([client_id])
        _check_days(first_day, last_day)
        campaigns = self._read(
            lambda: self._reader.campaigns(client_id, first_day, last_day, order_by, limit)
        )
        return CampaignsResult(
            through_day=self._read(self._reader.through_day), campaigns=list(campaigns)
        )

    def _clients(self, ids: Sequence[str]) -> list[str]:
        """The ids asked for, each checked against the warehouse's clients."""
        if not ids:
            return []
        known = {client.id: client.name for client in self._read(self._reader.clients)}
        unknown = [client_id for client_id in ids if client_id not in known]
        if unknown:
            listed = ", ".join(f"{client_id} ({name})" for client_id, name in known.items())
            raise ToolError(
                f"no client has the id {', '.join(map(repr, unknown))}; "
                f"the clients are: {listed or 'none yet'}"
            )
        return list(dict.fromkeys(ids))

    def _read[T](self, read: Callable[[], T]) -> T:
        try:
            return read()
        except AdspendError as e:
            log.error("the warehouse could not be read: %s", e)
            raise ToolError("the warehouse could not be read just now; try again later") from e


def _month(value: str) -> date:
    year, month = value.split("-")
    return date(int(year), int(month), 1)


def _months_between(first: date, last: date) -> int:
    return (last.year - first.year) * 12 + last.month - first.month + 1


def _check_days(first: date, last: date) -> None:
    if last < first:
        raise ToolError(f"last_day {last} comes before first_day {first}")
    if last - first >= timedelta(days=MAX_DAYS):
        raise ToolError(f"ask for at most {MAX_DAYS} days at a time")
