"""The raw archive in a Cloud Storage bucket, in the same layout and format as on disk.

Objects are created and never overwritten: a run id is unique, so an existing object under the
same name means something else wrote it, and it is left alone.
"""

from collections.abc import Sequence

import google.cloud.storage as gcs
from google.api_core import exceptions as google_errors

from adspend.core.dates import DateWindow
from adspend.core.errors import StorageError
from adspend.core.models import RawPage, Run
from adspend.storage.raw_format import archive_path, encode_pages


class GcsRawArchive:
    def __init__(self, bucket: gcs.Bucket, prefix: str = "raw") -> None:
        self._bucket = bucket
        self._prefix = prefix.strip("/")

    def write(self, run: Run, name: str, window: DateWindow, pages: Sequence[RawPage]) -> str:
        path = f"{self._prefix}/{archive_path(name, window, run)}"
        location = f"gs://{self._bucket.name}/{path}"
        data = encode_pages(pages)
        try:
            # if_generation_match=0 creates only, which also makes the upload safe to retry.
            self._bucket.blob(path).upload_from_string(
                data, content_type="application/gzip", if_generation_match=0
            )
        except google_errors.PreconditionFailed as e:
            raise StorageError(f"Cloud Storage: {location} already exists") from e
        except google_errors.GoogleAPIError as e:
            raise StorageError(f"Cloud Storage: writing {location} failed: {e}") from e
        return location
