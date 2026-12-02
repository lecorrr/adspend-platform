"""The raw archive on the local disk; see raw_format for the layout.

The archive lets a window be parsed again after a mapping fix without calling the platform.
"""

from collections.abc import Sequence
from pathlib import Path

from adspend.core.dates import DateWindow
from adspend.core.models import RawPage, Run
from adspend.storage.raw_format import archive_path, encode_pages


class LocalRawArchive:
    def __init__(self, root: Path) -> None:
        self._root = root

    def write(self, run: Run, name: str, window: DateWindow, pages: Sequence[RawPage]) -> str:
        data = encode_pages(pages)
        path = self._root / archive_path(name, window, run)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Written beside and then renamed, so a crash never leaves a half file under the name.
        partial = path.with_name(path.name + ".partial")
        try:
            partial.write_bytes(data)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        partial.replace(path)
        return str(path)
