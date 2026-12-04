"""The ERPNext sites the billing tests run against: the fake, always, and a real ERPNext when
ADSPEND_TEST_ERPNEXT_URL and its company and administrator key are set (`make erpnext-test`).

A test gets an empty site from the fake, but a real site keeps what earlier runs made, so every
test names its clients afresh. What a person does in ERPNext's desk (submit, cancel, save a
change) the real site does with the administrator's key.
"""

import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from tests.erpnext_fake import ADMIN_KEY, FakeFrappe

# Read when the tests are collected, before each test's isolation clears ADSPEND_ variables.
REAL_URL = os.environ.get("ADSPEND_TEST_ERPNEXT_URL", "")
REAL_COMPANY = os.environ.get("ADSPEND_TEST_ERPNEXT_COMPANY", "")
REAL_ADMIN_KEY = (
    os.environ.get("ADSPEND_TEST_ERPNEXT_ADMIN_API_KEY", ""),
    os.environ.get("ADSPEND_TEST_ERPNEXT_ADMIN_API_SECRET", ""),
)
FAKE_URL = "http://erpnext.test"


@dataclass
class Site:
    url: str
    company: str
    admin_key: tuple[str, str]
    # Set for the fake; a real site is reached over the network.
    fake: FakeFrappe | None = None

    @asynccontextmanager
    async def client(self) -> AsyncIterator[httpx.AsyncClient]:
        transport = self.fake.transport() if self.fake is not None else None
        async with httpx.AsyncClient(transport=transport, timeout=60) as client:
            yield client

    def name(self, prefix: str) -> str:
        """A client id no earlier run on this site used."""
        return prefix if self.fake is not None else f"{prefix}-{uuid.uuid4().hex[:8]}"

    async def submit(self, invoice: str) -> None:
        if self.fake is not None:
            self.fake.submit(invoice)
        else:
            await self._admin("POST", f"/Sales%20Invoice/{quote(invoice, safe='')}/method/submit")

    async def cancel(self, invoice: str) -> None:
        if self.fake is not None:
            self.fake.cancel(invoice)
        else:
            await self._admin("POST", f"/Sales%20Invoice/{quote(invoice, safe='')}/method/cancel")

    async def edit(self, doctype: str, name: str, **values: Any) -> None:
        """Saves a change as the administrator, the way a person does in the desk."""
        if self.fake is not None:
            self.fake.edit(doctype, name, **values)
        else:
            path = f"/{quote(doctype, safe='')}/{quote(name, safe='')}"
            await self._admin("PUT", path, values)

    async def read(self, doctype: str, name: str) -> dict[str, Any]:
        if self.fake is not None:
            return self.fake.docs[doctype][name]
        path = f"/{quote(doctype, safe='')}/{quote(name, safe='')}"
        answer: dict[str, Any] = await self._admin("GET", path)
        return answer

    async def _admin(self, verb: str, path: str, body: dict[str, Any] | None = None) -> Any:
        key, secret = self.admin_key
        async with self.client() as client:
            response = await client.request(
                verb,
                f"{self.url}/api/v2/document{path}",
                json=body,
                headers={"Authorization": f"token {key}:{secret}"},
            )
        response.raise_for_status()
        return response.json().get("data")


def fake_site() -> Site:
    return Site(FAKE_URL, "Adspend Agency", ADMIN_KEY, FakeFrappe())


def real_site() -> Site | None:
    if not (REAL_URL and REAL_COMPANY and all(REAL_ADMIN_KEY)):
        return None
    return Site(REAL_URL.rstrip("/"), REAL_COMPANY, REAL_ADMIN_KEY)
