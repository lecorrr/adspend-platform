"""Responses as received, one gzipped JSON Lines file per run, account and window.

The archive lets a window be parsed again after a mapping fix without calling the platform.
Numbers that arrived as JSON floats are written as strings, so they stay exact.
"""

import gzip
import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from adspend.core.dates import DateWindow
from adspend.core.models import RawPage, Run


class LocalRawArchive:
    def __init__(self, root: Path) -> None:
        self._root = root

    def write(self, run: Run, name: str, window: DateWindow, pages: Sequence[RawPage]) -> str:
        directory = self._root / name / f"{window.start}_{window.end}"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{run.id}.jsonl.gz"
        # Written beside and then renamed, so a crash never leaves a half file under the name.
        partial = path.with_name(path.name + ".partial")
        try:
            with gzip.open(partial, "wt", encoding="utf-8") as out:
                for page in pages:
                    out.write(json.dumps(_record(page), default=_exact, ensure_ascii=False) + "\n")
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        partial.replace(path)
        return str(path)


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
