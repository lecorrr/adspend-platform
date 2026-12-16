"""The restore drill for the app's database at Neon: a restore rehearsed against production.

It reads every table of production in one snapshot, then asks Neon's API for a branch of
production as it was at the moment of that snapshot: the point-in-time restore a real incident
would use, without touching production. It checks that the branch holds the same tables and the
same rows, migrations included, times each step, and deletes the branch.

    NEON_API_KEY=... uv run python scripts/restore_drill.py --project-id PROJECT

The key comes from the environment only, never from the command line; NEON_PROJECT_ID may stand
in for --project-id. Exit codes: 0 the copy matches production, 1 it differs, 2 the drill could
not run (Neon's API, a connection, or a branch it could not delete).
"""

import argparse
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import psycopg
from psycopg import sql

API = "https://console.neon.tech/api/v2"
# Neon project IDs are lowercase words and digits joined by hyphens, such as "cool-forest-12345".
_PROJECT_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# Answers worth another try: the project is locked by another operation, too many requests, or
# the API is briefly unavailable. Neon's documentation calls all three safe to retry.
_RETRIED = frozenset({423, 429, 503})
_ATTEMPTS = 5
# Operations end finished or skipped when they worked, failed, error or cancelled when not.
_DONE = frozenset({"finished", "skipped"})
_FAILED = frozenset({"failed", "error", "cancelled"})
_POLL_S = 1.0
_WAIT_S = 300.0
# A branch at a moment a second old may find Neon's history not yet written up to it.
_SETTLE_S = 2.0
_CONNECT_TIMEOUT_S = 10
_STATEMENT_TIMEOUT = "60s"

Connection = psycopg.Connection[tuple[Any, ...]]
Connect = Callable[[str], Connection]


class DrillError(Exception):
    """The drill could not do its job; the message says what to look at."""


@dataclass(frozen=True)
class Table:
    rows: int
    # The md5 of its rows' md5s, sorted: equal only when every row is.
    digest: str


@dataclass(frozen=True)
class Snapshot:
    taken_at: datetime
    tables: Mapping[str, Table]

    @property
    def rows(self) -> int:
        return sum(table.rows for table in self.tables.values())


@dataclass(frozen=True)
class Branch:
    id: str
    name: str
    operations: tuple[str, ...] = ()


@dataclass(frozen=True)
class Timer:
    clock: Callable[[], float] = field(default=time.monotonic)
    sleep: Callable[[float], None] = field(default=time.sleep)


class Neon:
    """The few calls of Neon's API the drill needs, for one project."""

    def __init__(self, client: httpx.Client, project_id: str, timer: Timer | None = None) -> None:
        self._client = client
        self._project = project_id
        self._timer = timer or Timer()

    def default_branch(self) -> Branch:
        branches = _list(self._request("GET", "/branches"), "branches")
        defaults = [branch for branch in branches if branch.get("default") is True]
        if len(defaults) != 1:
            raise DrillError(f"Neon names {len(defaults)} default branches for the project, not 1")
        return Branch(_text(defaults[0], "id"), _text(defaults[0], "name"))

    def database(self, branch: Branch, wanted: str | None) -> tuple[str, str]:
        """The database's name and its owner, the role the app connects as."""
        found = _list(self._request("GET", f"/branches/{branch.id}/databases"), "databases")
        owners = {_text(database, "name"): _text(database, "owner_name") for database in found}
        if wanted is None and len(owners) == 1:
            wanted = next(iter(owners))
        if wanted is None or wanted not in owners:
            names = ", ".join(sorted(owners)) or "none"
            raise DrillError(f"name the app's database with --database; the branch has: {names}")
        return wanted, owners[wanted]

    def create_branch(self, parent: Branch, at: datetime, name: str) -> Branch:
        body = {
            "branch": {"parent_id": parent.id, "parent_timestamp": rfc3339(at), "name": name},
            "endpoints": [{"type": "read_write"}],
        }
        answer = self._request("POST", "/branches", body)
        created = answer.get("branch")
        if not isinstance(created, dict):
            raise DrillError("Neon's answer to the new branch names no branch")
        operations = tuple(_text(operation, "id") for operation in _list(answer, "operations"))
        return Branch(_text(created, "id"), _text(created, "name"), operations)

    def wait(self, operations: Sequence[str]) -> None:
        deadline = self._timer.clock() + _WAIT_S
        for operation_id in operations:
            while not self._is_done(operation_id):
                if self._timer.clock() > deadline:
                    raise DrillError(f"Neon's operations were not done within {_WAIT_S:.0f} s")
                self._timer.sleep(_POLL_S)

    def connection_uri(self, branch: Branch, database: str, role: str) -> str:
        params = {
            "branch_id": branch.id,
            "database_name": database,
            "role_name": role,
            "pooled": "false",
        }
        uri = _text(self._request("GET", "/connection_uri", params=params), "uri")
        if not uri.startswith(("postgresql://", "postgres://")):
            raise DrillError("Neon's connection URI is not a postgresql:// URI")
        return uri

    def delete_branch(self, branch: Branch) -> None:
        answer = self._request("DELETE", f"/branches/{branch.id}")
        self.wait([_text(operation, "id") for operation in _list(answer, "operations")])

    def _is_done(self, operation_id: str) -> bool:
        operation = self._request("GET", f"/operations/{operation_id}").get("operation")
        if not isinstance(operation, dict):
            raise DrillError("Neon's answer about an operation names no operation")
        status = _text(operation, "status")
        if status in _FAILED:
            raise DrillError(f"Neon's {operation.get('action', 'operation')} ended {status}")
        return status in _DONE

    def _request(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None = None,
        params: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"/projects/{self._project}{path}"
        attempt = 1
        while True:
            try:
                answer = self._client.request(method, url, json=body, params=params)
            except httpx.TransportError as e:
                raise DrillError(f"Neon's API could not be reached: {e}") from e
            if answer.status_code not in _RETRIED or attempt == _ATTEMPTS:
                return _parse(answer, method, path, self._project)
            self._timer.sleep(2.0 ** (attempt - 1))
            attempt += 1


def _parse(answer: httpx.Response, method: str, path: str, project: str) -> dict[str, Any]:
    if answer.status_code == 401:
        raise DrillError("Neon refused the API key in NEON_API_KEY")
    if answer.status_code == 404 and path == "/branches":
        raise DrillError(f"Neon has no project {project} that this key can see")
    if answer.is_error:
        raise DrillError(f"Neon answered {answer.status_code} to {method} {path}: {_why(answer)}")
    try:
        parsed = answer.json()
    except ValueError as e:
        raise DrillError(f"Neon's answer to {method} {path} is not JSON") from e
    if not isinstance(parsed, dict):
        raise DrillError(f"Neon's answer to {method} {path} is not a JSON object")
    return parsed


def _why(answer: httpx.Response) -> str:
    try:
        message = answer.json().get("message")
    except (ValueError, AttributeError):
        message = None
    return message if isinstance(message, str) and message else answer.reason_phrase


def _list(answer: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    found = answer.get(key)
    if not isinstance(found, list) or not all(isinstance(item, dict) for item in found):
        raise DrillError(f"Neon's answer has no list of {key}")
    return found


def _text(item: Mapping[str, Any], key: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value:
        raise DrillError(f"Neon's answer has no {key}")
    return value


def rfc3339(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


# Reading and comparing


def read_snapshot(connection: Connection) -> Snapshot:
    """Every table of the public schema, its rows counted and hashed, in one read-only snapshot."""
    connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    connection.read_only = True
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(_STATEMENT_TIMEOUT))
        )
        # The snapshot is taken here, at the transaction's first query.
        cursor.execute("SELECT now()")
        taken_at = _first(cursor.fetchone())
        cursor.execute(
            "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public'"
            " ORDER BY tablename"
        )
        names = [str(row[0]) for row in cursor.fetchall()]
        tables = {}
        for name in names:
            cursor.execute(
                sql.SQL(
                    "SELECT count(*), md5(coalesce("
                    "string_agg(md5(t::text), '' ORDER BY md5(t::text)), '')) FROM {} AS t"
                ).format(sql.Identifier("public", name))
            )
            row = cursor.fetchone()
            if row is None:
                raise DrillError(f"{name}: no answer to its count")
            tables[name] = Table(int(row[0]), str(row[1]))
    if not isinstance(taken_at, datetime):
        raise DrillError("the database's clock gave no time")
    return Snapshot(taken_at, tables)


def _first(row: tuple[Any, ...] | None) -> Any:
    if row is None:
        raise DrillError("the database gave no answer")
    return row[0]


def differences(production: Snapshot, copy: Snapshot) -> list[str]:
    """What the copy lacks or has beyond production, one line per table."""
    ours, theirs = production.tables, copy.tables
    found = [f"{name}: missing from the copy" for name in sorted(ours.keys() - theirs.keys())]
    found += [f"{name}: only in the copy" for name in sorted(theirs.keys() - ours.keys())]
    for name in sorted(ours.keys() & theirs.keys()):
        if ours[name].rows != theirs[name].rows:
            found.append(
                f"{name}: the copy has {_rows(theirs[name].rows)}, production"
                f" {_rows(ours[name].rows)}"
            )
        elif ours[name].digest != theirs[name].digest:
            found.append(f"{name}: as many rows as production, but not the same ones")
    return found


def _rows(count: int) -> str:
    return f"{count:,} row" if count == 1 else f"{count:,} rows"


def connect(uri: str) -> Connection:
    return psycopg.connect(uri, connect_timeout=_CONNECT_TIMEOUT_S)


def read_when_ready(uri: str, connector: Connect, timer: Timer) -> Snapshot:
    """Reads the database once it takes connections: a new branch's compute needs a moment."""
    deadline = timer.clock() + _WAIT_S
    while True:
        try:
            connection = connector(uri)
        except psycopg.OperationalError as e:
            if timer.clock() > deadline:
                raise DrillError(
                    f"the database took no connection within {_WAIT_S:.0f} s: {e}"
                ) from e
            timer.sleep(_POLL_S)
            continue
        with connection:
            try:
                return read_snapshot(connection)
            except psycopg.Error as e:
                raise DrillError(f"reading the database failed: {e}") from e


# The drill


def drill(neon: Neon, database: str | None, connector: Connect, timer: Timer) -> int:
    production = neon.default_branch()
    name, role = neon.database(production, database)
    reference = read_when_ready(neon.connection_uri(production, name, role), connector, timer)
    moment = reference.taken_at.astimezone(UTC)
    print(
        f"restore drill: {production.name} has {len(reference.tables)} tables and"
        f" {reference.rows:,} rows at {moment:%Y-%m-%d %H:%M:%S} UTC"
    )
    timer.sleep(_SETTLE_S)
    branch_name = f"restore-drill-{moment:%Y%m%d-%H%M%S}"
    started = timer.clock()
    try:
        branch = neon.create_branch(production, reference.taken_at, branch_name)
    except DrillError as e:
        raise DrillError(
            f"{e}; if Neon's console shows a branch {branch_name}, delete it there"
        ) from e
    try:
        found = _restore(neon, branch, reference, (name, role), connector, timer, started)
    finally:
        deleted = _delete(neon, branch)
    if found:
        print("restore drill: the copy differs from production:", file=sys.stderr)
        for line in found:
            print(f"  {line}", file=sys.stderr)
    else:
        print(
            f"restore drill: the copy matches production: {len(reference.tables)} tables,"
            " every row the same"
        )
    if not deleted:
        return 2
    print(f"restore drill: the branch {branch.name} is deleted")
    return 1 if found else 0


def _restore(
    neon: Neon,
    branch: Branch,
    reference: Snapshot,
    database: tuple[str, str],
    connector: Connect,
    timer: Timer,
    started: float,
) -> list[str]:
    neon.wait(branch.operations)
    ready = timer.clock()
    print(f"restore drill: the branch {branch.name} was ready after {ready - started:.1f} s")
    copy = read_when_ready(neon.connection_uri(branch, *database), connector, timer)
    read = timer.clock()
    print(
        f"restore drill: its data was read {read - ready:.1f} s later,"
        f" {read - started:.1f} s after the restore began"
    )
    return differences(reference, copy)


def _delete(neon: Neon, branch: Branch) -> bool:
    try:
        neon.delete_branch(branch)
    except DrillError as e:
        print(
            f"restore drill: the branch {branch.name} could not be deleted ({e});"
            " delete it on the Branches page of Neon's console",
            file=sys.stderr,
        )
        return False
    return True


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] = os.environ,
    transport: httpx.BaseTransport | None = None,
    connector: Connect = connect,
    timer: Timer | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="Rehearse a restore of the app's database.")
    parser.add_argument(
        "--project-id",
        default=environ.get("NEON_PROJECT_ID", ""),
        help="the Neon project's ID, from its Settings page; NEON_PROJECT_ID by default",
    )
    parser.add_argument("--database", help="the app's database, when the branch has more than one")
    args = parser.parse_args(argv)
    key = environ.get("NEON_API_KEY", "").strip()
    try:
        if not key:
            raise DrillError(
                "NEON_API_KEY is not set: a key from Neon's console, Account settings, API keys"
            )
        project = str(args.project_id).strip()
        if not _PROJECT_ID.fullmatch(project):
            raise DrillError(
                "--project-id or NEON_PROJECT_ID is not a Neon project ID such as"
                " cool-forest-12345; it is on the project's Settings page"
            )
        headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        with httpx.Client(
            base_url=API, headers=headers, timeout=30.0, transport=transport
        ) as client:
            timer = timer or Timer()
            return drill(Neon(client, project, timer), args.database, connector, timer)
    except DrillError as e:
        print(f"restore drill: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
