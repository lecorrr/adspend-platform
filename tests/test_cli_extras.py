"""The command line starts without its optional extras: the job's image has no MCP SDK, and a
base install has none of them. Each command that needs one says which."""

import subprocess
import sys

import pytest

# Runs the command with the given packages missing, as if never installed.
_WITHOUT = """
import importlib.abc
import sys

class Missing(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {missing!r}:
            raise ModuleNotFoundError(f"No module named {{name!r}}", name=name)
        return None

sys.meta_path.insert(0, Missing())
from adspend import cli

raise SystemExit(cli.main(sys.argv[1:]))
"""


def _adspend(*args: str, missing: frozenset[str]) -> subprocess.CompletedProcess[str]:
    code = _WITHOUT.format(missing=set(missing))
    # This interpreter, a fixed program, no shell.
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, *args], capture_output=True, text=True, check=False
    )


_NO_MCP = frozenset({"mcp", "httpx2"})


def test_the_commands_start_without_the_mcp_sdk() -> None:
    done = _adspend("--version", missing=_NO_MCP)

    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("adspend ")


@pytest.mark.parametrize("args", [("mcp",), ("mcp", "--http")])
def test_the_mcp_server_says_which_extra_it_needs(args: tuple[str, ...]) -> None:
    done = _adspend(*args, missing=_NO_MCP)

    assert done.returncode == 2
    assert "error: the MCP server needs its extra: uv sync --extra mcp" in done.stderr


@pytest.mark.parametrize("args", [("ask", "How much?"), ("eval",)])
def test_the_assistant_says_which_extras_it_needs(args: tuple[str, ...]) -> None:
    done = _adspend(*args, missing=frozenset({"httpx2"}))

    assert done.returncode == 2
    assert (
        "error: the assistant needs its extras: uv sync --extra assistant --extra mcp"
        in done.stderr
    )
