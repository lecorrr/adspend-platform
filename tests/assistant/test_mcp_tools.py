"""The toolbox over Streamable HTTP, against the warehouse's tools served by uvicorn in a thread:
the way the app reaches the server on Cloud Run."""

import json

import pytest

from adspend.assistant.mcp_tools import connect
from adspend.assistant.types import ToolCall
from adspend.core.errors import ConfigError, ConnectorError
from tests.conftest import McpServer


async def test_the_tools_are_listed_and_called_over_http(warehouse_mcp: McpServer) -> None:
    async with connect(warehouse_mcp.url, headers={"Authorization": "Bearer x"}) as toolbox:
        specs = await toolbox.specs()
        result = await toolbox.call(ToolCall("pacing", {"client_ids": ["kvitka"]}))
        failed = await toolbox.call(ToolCall("pacing", {"client_ids": ["acme"]}))

    assert [spec.name for spec in specs][:2] == ["list_clients", "monthly_report"]
    assert specs[1].parameters["required"] == ["first_month", "last_month"]
    assert result.ok
    assert '"spend_to_date_uah": "67735.03"' in json.dumps(result.content)
    assert not failed.ok
    assert "no client has the id 'acme'" in str(failed.content)
    assert warehouse_mcp.authorizations[-1] == "Bearer x"


async def _list_then_fail(url: str) -> None:
    async with connect(url) as toolbox:
        await toolbox.specs()
        raise ConfigError("the question's own")


async def test_an_error_of_the_question_itself_comes_out_as_it_was(
    warehouse_mcp: McpServer,
) -> None:
    with pytest.raises(ConfigError, match="the question's own"):
        await _list_then_fail(warehouse_mcp.url)


async def test_a_path_with_no_server_behind_it_is_a_connector_error(
    warehouse_mcp: McpServer,
) -> None:
    elsewhere = warehouse_mcp.url.replace("/mcp", "/nothing-here")
    with pytest.raises(ConnectorError, match="the warehouse's MCP server") as raised:
        await _list_then_fail(elsewhere)

    assert elsewhere in str(raised.value)
