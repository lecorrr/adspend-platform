"""What the Terraform must keep that `terraform validate` cannot see: the cloud reads each secret
at a version named in git, and every name in that list is a secret the Terraform makes."""

import re

from tests.support import ROOT

INFRA = ROOT / "infra"
_SECRET_ID = re.compile(r'^\s*secret_id\s*=\s*"([^"]+)"', re.MULTILINE)
_VERSION_ENTRY = re.compile(r'^\s*"([^"]+)"\s*=\s*(\S+)\s*$', re.MULTILINE)
_LATEST = re.compile(r'version\s*=\s*"latest"')


def _terraform() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(INFRA.glob("*.tf"))}


def test_no_secret_is_read_as_latest() -> None:
    assert [name for name, text in _terraform().items() if _LATEST.search(text)] == []


def test_each_pinned_version_is_a_whole_number_of_a_secret_the_terraform_makes() -> None:
    files = _terraform()
    made = {secret for text in files.values() for secret in _SECRET_ID.findall(text)}
    pinned = dict(_VERSION_ENTRY.findall(files["secrets.tf"]))

    assert pinned, "secrets.tf names no versions"
    assert set(pinned) <= made
    assert all(re.fullmatch(r"[1-9]\d*", version) for version in pinned.values())
