"""Offline acceptance checks for exact vendored style-guide provenance."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from tests._pytest_compat import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIRECTORY = ROOT / ".github" / "scripts"
if str(SCRIPT_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIRECTORY))

import verify_vendored_style_guide as provenance  # noqa: E402

pytestmark = pytest.mark.upstream_template_only

ORIGIN_BYTES = (ROOT / provenance.ORIGIN_PATH).read_bytes()
IMPORTED_BLOBS = {
    "powershell": "534762988c0634d34c01059c9acb310e14c24371",
    "terraform": "df24a7ec737ee085e8880d55a0e7fc7cfaaf8489",
}
# These expected imports were independently checked at the two pinned source commits.
IMPORTED_VERSIONS = {"powershell": b"2.23.20260726.0", "terraform": b"2.8.20261122.0"}
IMPORTED_DATES = {"powershell": b"2026-07-26", "terraform": b"2026-11-22"}
NEW_VERSION = b"2.90.20261129.0"
NEW_DATE = b"2026-11-29"
DATE_LINE = b"- **Last Updated:** " + NEW_DATE
QUOTED_EXAMPLE = b"\n> **Version:** " + NEW_VERSION + b"\n> " + DATE_LINE + b"\n"
BODY_CHANGE = b"\nDeliberate change to the vendored guidance.\n"


def git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    """Use a real repository with deterministic local Git configuration."""
    environment = {
        key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")
    }
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Provenance Test",
            "-c",
            "user.email=provenance@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        input=data,
        capture_output=True,
        check=True,
        timeout=30,
        env=environment,
    ).stdout


def import_fixture(language: str) -> tuple[provenance.GuideOrigin, bytes, bytes]:
    """Read the actual guide and derive an authorized-looking header case on a copy."""
    origin = provenance.read_origin(ORIGIN_BYTES, language)
    source = (ROOT / origin.destination).read_bytes()
    assert origin.imported_blob == IMPORTED_BLOBS[language]
    assert provenance.compare(source, origin).status == "unchanged"
    version_line = b"**Version:** " + IMPORTED_VERSIONS[language]
    date_line = b"- **Last Updated:** " + IMPORTED_DATES[language]
    assert source.count(version_line) == source.count(date_line) == 1
    derivative = source.replace(version_line, b"**Version:** " + NEW_VERSION, 1)
    derivative = derivative.replace(date_line, DATE_LINE, 1)
    assert derivative != source
    return origin, source, derivative


@pytest.mark.parametrize("language", ["powershell", "terraform"])
def test_retained_import_and_blob_comparison(language: str) -> None:
    """Each actual import accepts header-only changes and rejects extra body bytes."""
    origin, source, derivative = import_fixture(language)
    assert provenance.restore_imported_header(derivative, origin) == source
    assert provenance.compare(derivative, origin).status == "different"
    assert (
        provenance.compare(derivative, origin, verify_metadata_only=True).status == "metadata-only"
    )
    custom = derivative + BODY_CHANGE
    assert custom.startswith(derivative) and custom != derivative
    assert provenance.restore_imported_header(custom, origin) == source + BODY_CHANGE
    assert provenance.compare(custom, origin, verify_metadata_only=True).status == "different"


@pytest.mark.parametrize(
    ("field", "case", "diagnostic"),
    [
        (b"**Version:** " + NEW_VERSION, "missing", "Version line"),
        (b"**Version:** " + NEW_VERSION, "duplicate", "Metadata section"),
        (b"**Version:** " + NEW_VERSION, "misplaced", "Version line"),
        (DATE_LINE, "missing", "exactly one Last Updated"),
        (DATE_LINE, "duplicate", "exactly one Last Updated"),
        (DATE_LINE, "misplaced", "exactly one Last Updated"),
    ],
)
def test_requires_canonical_document_fields(field: bytes, case: str, diagnostic: str) -> None:
    """A quoted or relocated field cannot stand in for the document-level value."""
    origin, source, derivative = import_fixture("powershell")
    origin = replace(origin, imported_blob=provenance.upstream_blob_id(source + QUOTED_EXAMPLE))
    derivative += QUOTED_EXAMPLE
    assert (
        provenance.compare(derivative, origin, verify_metadata_only=True).status == "metadata-only"
    )
    replacement = field + b"\n" + field if case == "duplicate" else b""
    bad = derivative.replace(field, replacement, 1)
    if case == "misplaced":
        bad += b"\n" + field + b"\n"
    assert QUOTED_EXAMPLE in bad and bad != derivative
    with pytest.raises(provenance.ProvenanceError, match=diagnostic):
        provenance.compare(bad, origin, verify_metadata_only=True)


def test_reconstruction_preserves_quoted_examples() -> None:
    """Restoring the two document fields retains exact metadata-looking example bytes."""
    origin, source, derivative = import_fixture("terraform")
    source += QUOTED_EXAMPLE
    derivative += QUOTED_EXAMPLE
    origin = replace(origin, imported_blob=provenance.upstream_blob_id(source))
    restored = provenance.restore_imported_header(derivative, origin)
    assert restored == source and restored.endswith(QUOTED_EXAMPLE)
    assert (
        provenance.compare(derivative, origin, verify_metadata_only=True).status == "metadata-only"
    )
    custom = derivative + BODY_CHANGE
    assert QUOTED_EXAMPLE in custom
    assert provenance.compare(custom, origin, verify_metadata_only=True).status == "different"


@pytest.mark.parametrize("field", [b"Imported Version", b"Imported Last Updated"])
def test_metadata_only_requires_both_pinned_values(field: bytes) -> None:
    """An older origin record still identifies an exact unchanged import."""
    origin, source, derivative = import_fixture("powershell")
    assert (
        provenance.compare(derivative, origin, verify_metadata_only=True).status == "metadata-only"
    )
    record = b"\n".join(line for line in ORIGIN_BYTES.split(b"\n") if field not in line)
    assert record != ORIGIN_BYTES
    older = provenance.read_origin(record, "powershell")
    assert provenance.compare(source, older, verify_metadata_only=True).status == "unchanged"
    with pytest.raises(provenance.ProvenanceError, match="both imported metadata values"):
        provenance.compare(derivative, older, verify_metadata_only=True)


@pytest.mark.parametrize("language", ["powershell", "terraform"])
def test_exact_checkout_conversion_and_committed_bytes(tmp_path: Path, language: str) -> None:
    """Use checkout path conversion, immutable commit bytes, and read-only verification."""
    origin, source, derivative = import_fixture(language)
    git(tmp_path, "init", "--quiet")
    (tmp_path / ".gitattributes").write_bytes(b"*.md text eol=lf\n")
    origins = tmp_path / provenance.ORIGIN_PATH
    origins.parent.mkdir(parents=True)
    origins.write_bytes(ORIGIN_BYTES)
    guide = tmp_path / origin.destination
    guide.parent.mkdir(parents=True)
    guide.write_bytes(source)
    git(tmp_path, "add", "--", ".")
    git(tmp_path, "commit", "--quiet", "-m", "Record import")
    original_head = git(tmp_path, "rev-parse", "HEAD").strip()
    index = tmp_path / ".git" / "index"
    index_bytes = index.read_bytes()
    objects = tmp_path / ".git" / "objects"
    entries_before = set(objects.rglob("*"))

    crlf_import = source.replace(b"\n", b"\r\n")
    guide.write_bytes(crlf_import)
    assert crlf_import != source
    assert provenance.verify(tmp_path, language, None, False).status == "unchanged"
    assert provenance.verify(tmp_path, language, "HEAD", False).status == "unchanged"
    crlf_derivative = derivative.replace(b"\n", b"\r\n")
    guide.write_bytes(crlf_derivative)
    assert provenance.verify(tmp_path, language, None, True).status == "metadata-only"
    assert provenance.verify(tmp_path, language, "HEAD", True).status == "unchanged"
    assert guide.read_bytes() == crlf_derivative
    assert git(tmp_path, "rev-parse", "HEAD").strip() == original_head

    live_custom = crlf_derivative + BODY_CHANGE.replace(b"\n", b"\r\n")
    guide.write_bytes(live_custom)
    assert provenance.verify(tmp_path, language, None, True).status == "different"
    assert provenance.verify(tmp_path, language, "HEAD", True).status == "unchanged"
    assert guide.read_bytes() == live_custom
    assert index.read_bytes() == index_bytes
    assert set(objects.rglob("*")) == entries_before

    guide.write_bytes(derivative)
    git(tmp_path, "add", "--", origin.destination)
    git(tmp_path, "commit", "--quiet", "-m", "Store LF metadata-only derivative")
    derivative_revision = git(tmp_path, "rev-parse", "HEAD").decode("ascii").strip()
    assert git(tmp_path, "show", f"{derivative_revision}:{origin.destination}") == derivative
    committed_derivative = provenance.verify(tmp_path, language, derivative_revision, True)
    assert committed_derivative.status == "metadata-only"
    cli = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIRECTORY / "verify_vendored_style_guide.py"),
            language,
            "--repo-root",
            str(tmp_path),
            "--revision",
            derivative_revision,
            "--metadata-only",
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert cli.returncode == 0, cli.stdout + cli.stderr
    assert f" is metadata-only against import {origin.imported_blob}." in cli.stdout

    # Deliberately insert bytes Git would have normalized in an ordinary checkout.
    committed_custom = derivative.replace(b"\n", b"\r\n", 1)
    assert committed_custom != derivative
    candidate = (
        git(tmp_path, "hash-object", "-w", "--no-filters", "--stdin", data=committed_custom)
        .decode("ascii")
        .strip()
    )
    git(tmp_path, "update-index", "--cacheinfo", f"100644,{candidate},{origin.destination}")
    git(tmp_path, "commit", "--quiet", "-m", "Store one literal CRLF")
    assert git(tmp_path, "cat-file", "blob", candidate) == committed_custom
    actual = provenance.verify(tmp_path, language, "HEAD", True)
    assert actual.candidate_blob == candidate and actual.status == "different"
