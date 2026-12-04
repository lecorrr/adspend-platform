"""The assistant's commands: `adspend mcp` serves the warehouse's tools, `adspend ask` puts one
question to the assistant, and `adspend eval` runs the eval set on the eval warehouse.

The MCP SDK and the HTTP client Gemini is called with come with the mcp and assistant extras,
which the job's image and a base install leave out; the commands import them when they run, so
every other command starts without them.
"""

import argparse
import logging
import os
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio

from adspend import __version__, wiring
from adspend.assistant.loop import Answer, ask
from adspend.assistant.types import Model, Toolbox
from adspend.core.dates import AGENCY_TIMEZONE, local_today
from adspend.core.errors import ConfigError
from adspend.core.ports import WarehouseReader
from adspend.evals.cases import Case, EvalSet, parse_eval_set
from adspend.evals.report import Run, rate, report
from adspend.evals.runner import (
    PacedModel,
    RunStopped,
    Trial,
    read_trials,
    run_cases,
    write_trial,
)
from adspend.settings import Settings
from adspend.storage.duckdb_warehouse import DuckDBWarehouse

if TYPE_CHECKING:
    import httpx2
    from mcp.server import MCPServer

log = logging.getLogger(__name__)

MCP_EXTRA = "the MCP server needs its extra: uv sync --extra mcp"
ASSISTANT_EXTRA = "the assistant needs its extras: uv sync --extra assistant --extra mcp"
_MCP_PORT = 8090
# The free tier's limit per minute for the Flash-Lite models, with room to spare.
_PER_MINUTE = 10


def add_commands(commands: Any) -> None:
    mcp = commands.add_parser(
        "mcp", help="serve the warehouse's read-only tools over MCP: stdio, or HTTP with --http"
    )
    mcp.add_argument("--http", action="store_true", help="serve Streamable HTTP at /mcp")
    mcp.add_argument("--host", default="127.0.0.1", help="the address to serve HTTP on")
    mcp.add_argument(
        "--port", type=int, help=f"the port to serve HTTP on (default: $PORT, or {_MCP_PORT})"
    )
    mcp.set_defaults(handler=_mcp)

    question = commands.add_parser("ask", help="ask the assistant a question about the warehouse")
    question.add_argument("question")
    question.add_argument(
        "--mcp-url",
        help="the warehouse's MCP server, such as http://127.0.0.1:8090/mcp "
        "(default: one run in this process)",
    )
    question.add_argument(
        "--today", type=date.fromisoformat, help="today, YYYY-MM-DD (default: today in Kyiv)"
    )
    question.add_argument(
        "--trace", action="store_true", help="also show the tools called and what it took"
    )
    question.set_defaults(handler=_ask)

    evals = commands.add_parser("eval", help="run the assistant's eval set on the eval warehouse")
    evals.add_argument("--cases", type=Path, default=Path("evals/cases.toml"))
    evals.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    evals.add_argument("--case", action="append", default=[], help="only this case (repeatable)")
    evals.add_argument("--trials", type=_positive, default=1, help="times to ask each question")
    evals.add_argument(
        "--per-minute",
        type=_positive,
        default=_PER_MINUTE,
        help=f"the most model calls a minute (default {_PER_MINUTE})",
    )
    evals.add_argument("--resume", type=Path, help="carry on with this results file")
    evals.set_defaults(handler=_eval)


def _mcp(args: argparse.Namespace, settings: Settings) -> int:
    build_server = _server_builder()
    with closing(wiring.warehouse_reader(settings)) as reader:
        server = build_server(reader)
        if not args.http:
            # stdout carries the protocol: nothing else may be printed.
            server.run("stdio")
            return 0
        port = args.port or int(os.environ.get("PORT", _MCP_PORT))
        log.info("MCP server %s on http://%s:%d/mcp", __version__, args.host, port)
        # Stateless with plain JSON answers: any instance can serve any request.
        server.run(
            "streamable-http", host=args.host, port=port, stateless_http=True, json_response=True
        )
    return 0


def _ask(args: argparse.Namespace, settings: Settings) -> int:
    parts = _Assistant(settings)
    today: date = args.today or local_today(datetime.now(tz=UTC), AGENCY_TIMEZONE)

    async def go() -> Answer:
        async with AsyncExitStack() as stack:
            model = parts.model(await stack.enter_async_context(parts.http()))
            if args.mcp_url:
                toolbox = await stack.enter_async_context(parts.connect(args.mcp_url))
            else:
                reader = stack.enter_context(closing(wiring.warehouse_reader(settings)))
                toolbox = await stack.enter_async_context(parts.connect(parts.server(reader)))
            return await ask(args.question, model=model, toolbox=toolbox, today=today)

    answer = anyio.run(go)
    print(answer.text or f"(no reply: {answer.stopped})")
    print()
    tools = sum(len(step.results) for step in answer.steps)
    tokens = answer.usage.input_tokens + answer.usage.output_tokens
    print(
        f"{answer.status.value}, {answer.model}, {len(answer.steps)} model calls, "
        f"{tools} tool calls, {answer.ms / 1000:.1f} s, {tokens:,} tokens"
    )
    if answer.unsupported:
        print(f"not found in the tool results: {', '.join(answer.unsupported)}")
    if args.trace:
        _print_trace(answer)
    return 1 if answer.stopped else 0


def _print_trace(answer: Answer) -> None:
    for number, step in enumerate(answer.steps, start=1):
        usage = step.usage
        print(
            f"turn {number}: {step.ms} ms, {usage.input_tokens} in, {usage.output_tokens} out, "
            f"{usage.thinking_tokens} thinking"
        )
        for result in step.results:
            mark = "ok  " if result.ok else "FAIL"
            print(f"  {mark} {result.call.name}({dict(result.call.arguments)}) {result.ms} ms")
            if not result.ok:
                print(f"       {result.content}")


def _eval(args: argparse.Namespace, settings: Settings) -> int:
    parts = _Assistant(settings)
    eval_set = parse_eval_set(wiring.read_text(args.cases, "eval cases"), str(args.cases))
    cases = eval_set.selected(args.split, tuple(args.case))
    if settings.warehouse != "duckdb":
        raise ConfigError("the evals run on the local eval warehouse: ADSPEND_WAREHOUSE=duckdb")
    warehouse = DuckDBWarehouse(settings.data_dir / "analytics.duckdb")
    _check_eval_warehouse(warehouse, eval_set)
    results = args.resume or _results_path(settings, settings.gemini.model)
    results.parent.mkdir(parents=True, exist_ok=True)
    earlier = read_trials(results)
    stopped = ""

    async def go() -> list[Trial]:
        async with parts.http() as http:
            model = PacedModel(parts.model(http), args.per_minute)
            async with parts.connect(parts.server(warehouse)) as toolbox:
                return await run_cases(
                    cases,
                    args.trials,
                    _asker(model, toolbox, eval_set.as_of),
                    warehouse.values,
                    write_trial(results),
                    done=[trial.key for trial in earlier],
                )

    try:
        anyio.run(go)
    except RunStopped as e:
        stopped = str(e)
    trials = read_trials(results)
    run = Run(
        model=settings.gemini.model,
        prompt_version=next((t.prompt_version for t in trials if t.prompt_version), "-"),
        as_of=eval_set.as_of,
        split=",".join(args.case) or args.split,
        trials=args.trials,
    )
    path = results.with_name("report.md")
    path.write_text(report(run, cases, trials), encoding="utf-8")
    wanted = {case.id for case in cases}
    kept = [trial for trial in trials if trial.case in wanted]
    print(f"{run.split}: {rate(sum(t.passed for t in kept), len(kept))} trials passed")
    print(f"report:  {path}")
    print(f"results: {results}")
    if stopped:
        print(f"stopped: {stopped}")
        print(f"carry on with: adspend eval --split {args.split} --resume {results}")
        return 1
    return 0


class _Assistant:
    """The parts that need the extras, imported once a command needs them."""

    def __init__(self, settings: Settings) -> None:
        try:
            import httpx2

            from adspend.assistant.gemini import Gemini
            from adspend.assistant.mcp_tools import connect
        except ImportError as e:
            raise ConfigError(ASSISTANT_EXTRA) from e
        self._settings = settings
        self._httpx2 = httpx2
        self._gemini = Gemini
        self.connect: Callable[..., AbstractAsyncContextManager[Toolbox]] = connect
        self.server = _server_builder()
        # Asked for before anything runs, so a missing key is the first thing said.
        self._config = settings.gemini_config()

    def http(self) -> "httpx2.AsyncClient":
        return self._httpx2.AsyncClient(
            timeout=self._httpx2.Timeout(self._settings.gemini.timeout_s),
            headers={"User-Agent": f"adspend-platform/{__version__}"},
        )

    def model(self, http: "httpx2.AsyncClient") -> Model:
        return self._gemini(self._config, http)


def _server_builder() -> Callable[[WarehouseReader], "MCPServer"]:
    try:
        from adspend.warehouse_tools import build_server
    except ImportError as e:
        raise ConfigError(MCP_EXTRA) from e
    return build_server


def _asker(model: Model, toolbox: Toolbox, today: date) -> Callable[[Case], Awaitable[Answer]]:
    async def answer(case: Case) -> Answer:
        return await ask(
            case.question, model=model, toolbox=toolbox, today=today, history=case.turns
        )

    return answer


def _check_eval_warehouse(warehouse: DuckDBWarehouse, eval_set: EvalSet) -> None:
    """The cases' figures hold for one day's warehouse; any other would grade wrong answers."""
    through = warehouse.through_day()
    wanted = eval_set.as_of - timedelta(days=1)
    if through != wanted:
        raise ConfigError(
            f"the warehouse runs through {through or 'no day'}, not {wanted}; "
            "build the eval warehouse first: make eval-data"
        )


def _results_path(settings: Settings, model: str) -> Path:
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
    return settings.data_dir / "evals" / f"{stamp}-{model}" / "results.jsonl"


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, not {value}")
    return number
