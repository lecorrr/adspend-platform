"""The toolbox over Streamable HTTP, against the warehouse's tools served by uvicorn in a thread:
the way the app reaches the server on Cloud Run."""

import json
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

from adspend.assistant.mcp_tools import connect
from adspend.assistant.types import ToolCall
from adspend.core.errors import ConfigError, ConnectorError
from adspend.storage.duckdb_warehouse import DuckDBWarehouse
from adspend.warehouse_tools import build_server


@pytest.fixture(scope="module")
def served(eval_warehouse: Path) -> Iterator[str]:
    """The tools on a free local port, stateless and with JSON answers, as `adspend mcp --http`
    serves them."""
    app = build_server(DuckDBWarehouse(eval_warehouse)).streamable_http_app(
        stateless_http=True, json_response=True, host="127.0.0.1"
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            pytest.fail("the MCP server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


async def test_the_tools_are_listed_and_called_over_http(served: str) -> None:
    async with connect(f"{served}/mcp", headers={"Authorization": "Bearer x"}) as toolbox:
        specs = await toolbox.specs()
        result = await toolbox.call(ToolCall("pacing", {"client_ids": ["kvitka"]}))
        failed = await toolbox.call(ToolCall("pacing", {"client_ids": ["acme"]}))

    assert [spec.name for spec in specs][:2] == ["list_clients", "monthly_report"]
    assert specs[1].parameters["required"] == ["first_month", "last_month"]
    assert result.ok
    assert '"spend_to_date_uah": "67735.03"' in json.dumps(result.content)
    assert not failed.ok
    assert "no client has the id 'acme'" in str(failed.content)


async def _list_then_fail(url: str) -> None:
    async with connect(url) as toolbox:
        await toolbox.specs()
        raise ConfigError("the question's own")


async def test_an_error_of_the_question_itself_comes_out_as_it_was(served: str) -> None:
    with pytest.raises(ConfigError, match="the question's own"):
        await _list_then_fail(f"{served}/mcp")


async def test_a_path_with_no_server_behind_it_is_a_connector_error(served: str) -> None:
    with pytest.raises(ConnectorError, match="the warehouse's MCP server") as raised:
        await _list_then_fail(f"{served}/nothing-here")

    assert f"{served}/nothing-here" in str(raised.value)
