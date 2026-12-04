"""Readies a new ERPNext site for billing's development and tests: the setup wizard for the
agency's company in hryvnias, its fiscal years, and an administrator's API key in a file only its
owner can read.

For the ERPNext of `make erpnext-up` and of CI, never a real one: it signs in with the
Administrator's password, ERPNEXT_ADMIN_PASSWORD or the local stack's "admin". Running it again
changes nothing that is in place and keeps a key that still works.

    uv run python scripts/erpnext_dev_site.py [--url URL] [--year 2026 ...]
"""

import argparse
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

COMPANY = "Adspend Agency"
_WIZARD = {
    "language": "English",
    "country": "Ukraine",
    "timezone": "Europe/Kyiv",
    "currency": "UAH",
    "company_name": COMPANY,
    "company_abbr": "AA",
    "chart_of_accounts": "Standard",
}
_KEY_LINES = ("ADSPEND_ERPNEXT__ADMIN_API_KEY", "ADSPEND_ERPNEXT__ADMIN_API_SECRET")


class Failed(Exception):
    pass


def main() -> int:
    this_year = datetime.now(tz=UTC).year
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument(
        "--year",
        type=int,
        action="append",
        help="a fiscal year to have, repeatable (default: last, this and next year)",
    )
    parser.add_argument("--key-file", type=Path, default=Path("data/erpnext-admin.env"))
    parser.add_argument("--wait", type=int, default=600, help="seconds to wait for the site")
    args = parser.parse_args()
    years = sorted(set(args.year or [this_year - 1, this_year, this_year + 1]) | {this_year})
    password = os.environ.get("ERPNEXT_ADMIN_PASSWORD", "admin")
    try:
        with httpx.Client(base_url=args.url, timeout=300) as client:
            _wait(client, args.wait)
            _sign_in(client, password)
            _wizard(client, this_year)
            for year in years:
                _fiscal_year(client, year)
            _admin_key(client, args.url, args.key_file)
    except (Failed, httpx.HTTPError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def _wait(client: httpx.Client, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            if client.get("/api/method/ping", timeout=10).status_code == 200:
                print(f"ok   {client.base_url} answers")
                return
        except httpx.TransportError:
            pass
        if time.monotonic() > deadline:
            raise Failed(f"{client.base_url} did not answer within {seconds} s")
        time.sleep(5)


def _sign_in(client: httpx.Client, password: str) -> None:
    answer = client.post("/api/method/login", data={"usr": "Administrator", "pwd": password})
    if answer.status_code != 200:
        raise Failed(f"signing in as Administrator: HTTP {answer.status_code}")


def _data(answer: httpx.Response, what: str) -> object:
    if answer.status_code != 200:
        raise Failed(f"{what}: HTTP {answer.status_code}: {answer.text[:300]}")
    return answer.json().get("data")


def _wizard(client: httpx.Client, year: int) -> None:
    """The company, its chart of accounts and this year; a site set up already says ok."""
    wizard = {**_WIZARD, "fy_start_date": f"{year}-01-01", "fy_end_date": f"{year}-12-31"}
    done = _data(
        client.post(
            "/api/v2/method/frappe.desk.page.setup_wizard.setup_wizard.setup_complete",
            json={"args": wizard},
        ),
        "the setup wizard",
    )
    if not isinstance(done, dict) or done.get("status") != "ok":
        raise Failed(f"the setup wizard did not finish: {done}")
    print(f"ok   setup wizard: {COMPANY} in UAH")


def _fiscal_year(client: httpx.Client, year: int) -> None:
    """A calendar year for invoices dated in it; ERPNext refuses dates outside its years."""
    if client.get(f"/api/v2/document/Fiscal Year/{year}").status_code == 200:
        print(f"ok   fiscal year {year}: in place")
        return
    values = {
        "year": str(year),
        "year_start_date": f"{year}-01-01",
        "year_end_date": f"{year}-12-31",
    }
    _data(client.post("/api/v2/document/Fiscal Year", json=values), f"fiscal year {year}")
    print(f"ok   fiscal year {year}: created")


def _admin_key(client: httpx.Client, url: str, path: Path) -> None:
    if _works(url, path):
        print(f"ok   administrator's key in {path}: works, kept")
        return
    keys = _data(
        client.post(
            "/api/v2/method/frappe.core.doctype.user.user.generate_keys",
            json={"user": "Administrator"},
        ),
        "the administrator's key",
    )
    if not isinstance(keys, dict):
        raise Failed(f"generate_keys answered {type(keys).__name__}, not the keys")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(f"{_KEY_LINES[0]}={keys['api_key']}\n{_KEY_LINES[1]}={keys['api_secret']}\n")
    print(f"ok   administrator's key: written to {path}, readable by you alone")


def _works(url: str, path: Path) -> bool:
    """Whether the key in the file still signs in, as the Administrator."""
    if not path.is_file():
        return False
    values = dict(
        line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line
    )
    key, secret = (values.get(name, "") for name in _KEY_LINES)
    answer = httpx.post(
        f"{url}/api/v2/method/frappe.auth.get_logged_user",
        headers={"Authorization": f"token {key}:{secret}"},
        timeout=30,
    )
    return answer.status_code == 200 and answer.json().get("data") == "Administrator"


if __name__ == "__main__":
    raise SystemExit(main())
