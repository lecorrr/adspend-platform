"""The assistant's commands: `adspend mcp` serves the warehouse's tools.

The MCP SDK comes with the mcp extra, which the job's image and a base install leave out; the
commands import it when they run, so every other command starts without it.
"""

import argparse
import logging
import os
from collections.abc import Callable
from contextlib import closing
from typing import TYPE_CHECKING, Any

from adspend import __version__, wiring
from adspend.core.errors import ConfigError
from adspend.core.ports import WarehouseReader
from adspend.settings import Settings

if TYPE_CHECKING:
    from mcp.server import MCPServer

log = logging.getLogger(__name__)

MCP_EXTRA = "the MCP server needs its extra: uv sync --extra mcp"
_MCP_PORT = 8090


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


def _server_builder() -> Callable[[WarehouseReader], "MCPServer"]:
    try:
        from adspend.warehouse_tools import build_server
    except ImportError as e:
        raise ConfigError(MCP_EXTRA) from e
    return build_server
