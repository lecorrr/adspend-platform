"""`adspend mcp` over the eval warehouse, and over BigQuery."""

from collections.abc import Callable
from pathlib import Path

import pytest
from mcp.server import MCPServer

from adspend import cli
from tests.google_fakes import FakeBigQuery

Main = Callable[..., tuple[int, str, str]]


@pytest.fixture
def main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Main:
    def run(*args: str) -> tuple[int, str, str]:
        code = cli.main(list(args))
        out, err = capsys.readouterr()
        return code, out, err

    return run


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
