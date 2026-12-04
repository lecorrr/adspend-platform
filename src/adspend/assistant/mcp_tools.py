"""The data tools of an MCP server, as the loop's toolbox.

The server is reached by URL over Streamable HTTP, as the app reaches the one on Cloud Run with
an identity token in its headers, or in process, as the command line and the evals run it on the
local warehouse. Either way the loop sees the same tools.

A tool that fails on its arguments or its data answers with an error result, which goes to the
model; a server that cannot be reached is a ConnectorError, which goes to whoever asked.
"""

import time
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from typing import Final

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import MCPServer
from mcp.shared.exceptions import MCPError

from adspend.assistant.types import Json, ToolCall, ToolResult, ToolSpec
from adspend.core.errors import ConnectorError

SOURCE: Final = "the warehouse's MCP server"


class McpToolbox:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def specs(self) -> tuple[ToolSpec, ...]:
        with _converted("listing the tools"):
            listed = await self._client.list_tools()
        return tuple(
            ToolSpec(
                name=tool.name,
                description=tool.description or "",
                parameters=tool.input_schema,
            )
            for tool in listed.tools
        )

    async def call(self, call: ToolCall) -> ToolResult:
        started = time.monotonic()
        with _converted(f"calling {call.name}"):
            result = await self._client.call_tool(call.name, dict(call.arguments))
        ms = round((time.monotonic() - started) * 1000)
        text = "\n".join(getattr(block, "text", "") for block in result.content).strip()
        if result.is_error:
            return ToolResult(call=call, ok=False, content=text or "the tool failed", ms=ms)
        content: Json = result.structured_content if result.structured_content else text
        return ToolResult(call=call, ok=True, content=content, ms=ms)


@asynccontextmanager
async def connect(
    server: MCPServer | str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout_s: float = 30.0,
) -> AsyncIterator[McpToolbox]:
    """The toolbox of a server given by its URL, or of one run in this process.

    The client runs its own tasks, which would wrap an error of the question itself in an
    exception group; such an error is raised again as it was, once the client has closed.
    """
    failed: Exception | None = None
    if isinstance(server, MCPServer):
        async with Client(server, read_timeout_seconds=timeout_s) as client:
            try:
                yield McpToolbox(client)
            except Exception as e:  # noqa: BLE001 - raised again below, unchanged
                failed = e
    else:
        http = httpx2.AsyncClient(headers=dict(headers or {}), timeout=httpx2.Timeout(timeout_s))
        transport = streamable_http_client(server, http_client=http)
        with _converted(f"talking to {server}"):
            async with http, Client(transport, read_timeout_seconds=timeout_s) as client:
                try:
                    yield McpToolbox(client)
                except Exception as e:  # noqa: BLE001 - raised again below, unchanged
                    failed = e
    if failed is not None:
        raise failed


@contextmanager
def _converted(doing: str) -> Iterator[None]:
    try:
        yield
    except* httpx2.HTTPError as unreachable:
        first = unreachable.exceptions[0]
        raise ConnectorError(SOURCE, f"{doing}: {first}", transient=True) from unreachable
    except* MCPError as refused:
        problem = refused.exceptions[0]
        raise ConnectorError(SOURCE, f"{doing}: {problem}", transient=False) from refused
