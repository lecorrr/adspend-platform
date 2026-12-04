"""`adspend mcp`, `adspend ask` and `adspend eval`, with a fake Gemini API and the real tools over
the eval warehouse."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.server import MCPServer

from adspend import assistant_cli, cli
from tests.assistant_fakes import FakeGemini, function_call, gemini_error, gemini_turn
from tests.google_fakes import FakeBigQuery
from tests.support import EVAL_CASES

Main = Callable[..., tuple[int, str, str]]


@pytest.fixture
def main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Main:
    def run(*args: str) -> tuple[int, str, str]:
        code = cli.main(list(args))
        out, err = capsys.readouterr()
        return code, out, err

    return run


@pytest.fixture
def gemini(monkeypatch: pytest.MonkeyPatch, eval_warehouse: Path) -> FakeGemini:
    """The commands' Gemini, answering from a list; the warehouse is the eval one."""
    fake = FakeGemini([])
    monkeypatch.setattr(assistant_cli._Assistant, "http", lambda self: fake.client())
    monkeypatch.setenv("ADSPEND_DATA_DIR", str(eval_warehouse.parent))
    monkeypatch.setenv("ADSPEND_GEMINI__API_KEY", "test-key")
    return fake


def _answer(text: str, status: str = "answered") -> dict[str, Any]:
    return gemini_turn(function_call("answer", {"status": status, "text": text}))


def test_ask_answers_from_the_warehouse_and_says_what_it_took(
    main: Main, gemini: FakeGemini
) -> None:
    gemini.answers += [
        gemini_turn(function_call("list_clients", {}, "c1")),
        gemini_turn(
            function_call(
                "monthly_report",
                {"first_month": "2026-11", "last_month": "2026-11", "client_ids": ["kvitka"]},
                "c2",
            )
        ),
        _answer("Kvitka Flowers spent 530,660.29 UAH in November 2026, 3% above budget."),
    ]

    code, out, _ = main(
        "ask", "How much did Kvitka spend in November?", "--today", "2026-12-04", "--trace"
    )

    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "Kvitka Flowers spent 530,660.29 UAH in November 2026, 3% above budget."
    assert lines[2].startswith("answered, gemini-3.5-flash-lite, 3 model calls, 2 tool calls, ")
    assert lines[3] == "not found in the tool results: 3%"
    assert lines[4].startswith("turn 1: ")
    assert "ok   monthly_report({'first_month': '2026-11'" in out
    # The second request carried the tool's result back to the model.
    second = gemini.body(2)["contents"][-1]["parts"][0]["functionResponse"]
    assert second["name"] == "monthly_report"
    assert second["response"]["result"]["months"][0]["spend_uah"] == "530660.29"
    assert (
        "Today is 2026-12-04, a Friday" in gemini.body(0)["systemInstruction"]["parts"][0]["text"]
    )


def test_ask_without_a_reply_in_time_fails(main: Main, gemini: FakeGemini) -> None:
    gemini.answers += [gemini_turn(function_call("list_clients", {}))] * 6

    code, out, _ = main("ask", "Anything?")

    assert code == 1
    assert out.startswith("(no reply: no reply after 6 turns of the model)")


def test_ask_without_a_key_says_where_to_put_one(
    main: Main, monkeypatch: pytest.MonkeyPatch, eval_warehouse: Path
) -> None:
    monkeypatch.setenv("ADSPEND_DATA_DIR", str(eval_warehouse.parent))

    code, _, err = main("ask", "How much?")

    assert code == 2
    assert "The assistant needs ADSPEND_GEMINI__API_KEY" in err
    assert "docs/setup/assistant.md" in err


def test_ask_through_a_server_that_is_down_says_so(main: Main, gemini: FakeGemini) -> None:
    code, _, err = main("ask", "How much?", "--mcp-url", "http://127.0.0.1:9/mcp")

    assert code == 2
    assert "the warehouse's MCP server: talking to http://127.0.0.1:9/mcp" in err


def test_ask_with_a_refused_key_says_so(main: Main, gemini: FakeGemini) -> None:
    gemini.answers.append(gemini_error(403, "Permission denied"))

    code, _, err = main("ask", "How much?")

    assert code == 2
    assert "error: Gemini: the API key was refused: Permission denied" in err


def test_eval_runs_the_chosen_cases_and_writes_the_report(
    main: Main, gemini: FakeGemini, tmp_path: Path
) -> None:
    gemini.answers += [_answer("I can only answer questions about ad spend.", "out_of_scope")] * 2
    results = tmp_path / "run" / "results.jsonl"

    code, out, _ = main(
        "eval",
        "--cases",
        str(EVAL_CASES),
        "--case",
        "poem",
        "--case",
        "capital",
        "--resume",
        str(results),
        "--per-minute",
        "600",
    )

    assert code == 0, out
    assert (
        out.splitlines()[0]
        == "poem,capital: 2 of 2, 100.0% (95% interval 34.2% to 100.0%) trials passed"
    )
    report = (tmp_path / "run" / "report.md").read_text(encoding="utf-8")
    assert "Model gemini-3.5-flash-lite, prompt 2026-12-04.1, warehouse as of 2026-12-04" in report
    assert len(results.read_text(encoding="utf-8").splitlines()) == 2


def test_eval_stops_on_a_used_up_daily_quota_and_says_how_to_carry_on(
    main: Main, gemini: FakeGemini, tmp_path: Path
) -> None:
    daily = gemini_error(
        429,
        "Quota exceeded",
        {
            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
            "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}],
        },
    )
    gemini.answers += [_answer("Not my job.", "out_of_scope"), daily]
    results = tmp_path / "results.jsonl"

    code, out, _ = main(
        "eval",
        "--cases",
        str(EVAL_CASES),
        "--case",
        "poem",
        "--case",
        "capital",
        "--resume",
        str(results),
        "--per-minute",
        "600",
    )

    assert code == 1
    assert "1 of 1, 100.0%" in out
    assert "stopped: Gemini: the daily quota is used up: Quota exceeded" in out
    assert f"carry on with: adspend eval --split dev --resume {results}" in out


def test_eval_refuses_a_warehouse_of_another_day(
    main: Main, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, eval_warehouse: Path
) -> None:
    other = tmp_path / "data"
    other.mkdir()
    (other / "analytics.duckdb").write_bytes(eval_warehouse.read_bytes())
    monkeypatch.setenv("ADSPEND_DATA_DIR", str(other))
    monkeypatch.setenv("ADSPEND_GEMINI__API_KEY", "test-key")
    cases = tmp_path / "cases.toml"
    cases.write_text(
        EVAL_CASES.read_text(encoding="utf-8").replace("as_of = 2026-12-04", "as_of = 2026-12-10"),
        encoding="utf-8",
    )

    code, _, err = main("eval", "--cases", str(cases))

    assert code == 2
    assert "the warehouse runs through 2026-12-03, not 2026-12-09" in err
    assert "make eval-data" in err


def test_eval_on_bigquery_is_refused(main: Main, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADSPEND_WAREHOUSE", "bigquery")
    monkeypatch.setenv("ADSPEND_GEMINI__API_KEY", "test-key")

    code, _, err = main("eval", "--cases", str(EVAL_CASES))

    assert code == 2
    assert "the evals run on the local eval warehouse" in err


@pytest.mark.parametrize(
    ("args", "env", "transport", "options"),
    [
        ((), {}, "stdio", {}),
        (
            ("--http",),
            {"PORT": "8123"},
            "streamable-http",
            {"host": "127.0.0.1", "port": 8123, "stateless_http": True, "json_response": True},
        ),
        (
            ("--http", "--host", "0.0.0.0", "--port", "9000"),  # noqa: S104
            {},
            "streamable-http",
            {"host": "0.0.0.0", "port": 9000, "stateless_http": True, "json_response": True},  # noqa: S104
        ),
    ],
)
def test_mcp_serves_the_tools_over_stdio_or_http(
    main: Main,
    monkeypatch: pytest.MonkeyPatch,
    eval_warehouse: Path,
    args: tuple[str, ...],
    env: dict[str, str],
    transport: str,
    options: dict[str, object],
) -> None:
    served: list[tuple[str, dict[str, object]]] = []

    def serve(self: MCPServer, transport: str = "stdio", **kwargs: object) -> None:
        served.append((transport, kwargs))

    monkeypatch.setattr(MCPServer, "run", serve)
    monkeypatch.setenv("ADSPEND_DATA_DIR", str(eval_warehouse.parent))
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    code, out, _ = main("mcp", *args)

    assert code == 0
    # Over stdio, stdout is the protocol's: nothing else is printed there.
    assert out == ""
    assert served == [(transport, options)]


def test_mcp_on_bigquery_reads_the_analytics_dataset(
    main: Main, monkeypatch: pytest.MonkeyPatch
) -> None:
    warehouse = FakeBigQuery()
    served: list[str] = []
    monkeypatch.setattr("google.cloud.bigquery.Client", lambda **_: warehouse)
    monkeypatch.setattr(
        MCPServer, "run", lambda self, transport="stdio", **_: served.append(transport)
    )
    monkeypatch.setenv("ADSPEND_WAREHOUSE", "bigquery")
    monkeypatch.setenv("ADSPEND_BIGQUERY__PROJECT", "adspend-demo")
    monkeypatch.setenv("ADSPEND_BIGQUERY__ANALYTICS_DATASET", "reports")

    code, _, _ = main("mcp")

    assert (code, served) == (0, ["stdio"])
    # The server closes its reader, and with it the BigQuery client, when it stops.
    assert warehouse.closed


def test_mcp_without_the_models_says_to_build_them(main: Main, tmp_path: Path) -> None:
    code, _, err = main("mcp")

    assert code == 2
    assert "does not exist; build the models first" in err
