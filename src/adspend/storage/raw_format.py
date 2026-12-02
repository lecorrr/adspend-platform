"""The raw archive's format, shared by the local and the Cloud Storage archive.

One gzipped JSON Lines file per run, account and window, one line per page as received. Numbers
that arrived as JSON floats are written as strings, so they stay exact.
"""

import gzip
import json
from collections.abc import Sequence
from decimal import Decimal

from adspend.core.dates import DateWindow
from adspend.core.models import RawPage, Run


def archive_path(name: str, window: DateWindow, run: Run) -> str:
    """`<name>/<start>_<end>/<run id>.jsonl.gz`; run ids sort by time."""
    return f"{name}/{window.start}_{window.end}/{run.id}.jsonl.gz"


def encode_pages(pages: Sequence[RawPage]) -> bytes:
    lines = "".join(
        json.dumps(_record(page), default=_exact, ensure_ascii=False) + "\n" for page in pages
    )
    return gzip.compress(lines.encode("utf-8"), mtime=0)


def _record(page: RawPage) -> dict[str, object]:
    return {
        "method": page.method,
        "path": page.path,
        "params": dict(page.params),
        "status": page.status,
        "received_at": page.received_at.isoformat(),
        "body": page.body,
    }


def _exact(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"cannot archive a {type(value).__name__}")
