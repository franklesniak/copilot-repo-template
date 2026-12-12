"""Compare a retained style guide to its recorded import using Git storage bytes."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

ORIGIN_PATH = "docs/upstream-style-guides.md"
LANGUAGE_HEADINGS = {"powershell": "PowerShell", "terraform": "Terraform"}
GITHUB_BASE_URL = "https://github.com/"
GUIDE_DESTINATIONS = {
    language: f".github/instructions/{language}.instructions.md" for language in LANGUAGE_HEADINGS
}
CANDIDATE_PATHS = {ORIGIN_PATH, *GUIDE_DESTINATIONS.values()}
MAXIMUM_BLOB_BYTES = 1024 * 1024
BLOB_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
VERSION = r"[0-9]+\.[0-9]+\.[0-9]{8}\.[0-9]+"
LAST_UPDATED = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"


class ProvenanceError(ValueError):
    """The selected source or candidate cannot be verified."""


@dataclass(frozen=True)
class GuideOrigin:
    """An immutable upstream object and its approved reconstruction inputs."""

    repository: str
    revision: str
    source_path: str
    destination: str
    imported_blob: str
    imported_version: str | None
    imported_date: str | None
    local_difference: str | None = None


@dataclass(frozen=True)
class Comparison:
    """The verified relationship between one candidate blob and the import."""

    status: Literal["unchanged", "metadata-only", "different"]
    candidate_blob: str
    imported_blob: str


def markdown_field(entry: str, name: str, pattern: str, *, required: bool = True) -> str | None:
    """Read one exact origin record field and reject repetitions or invalid values."""
    prefix = f"- **{name}:** "
    fields = [line.removeprefix(prefix) for line in entry.split("\n") if line.startswith(prefix)]
    if not fields and not required:
        return None
    if len(fields) != 1 or (match := re.fullmatch(pattern, fields[0])) is None:
        raise ProvenanceError(f"The origin must have one valid {name} field.")
    return match.group(1)


def read_local_difference(entry: str) -> str | None:
    """Read the exact optional action note without inferring it from nested prose."""
    label = "- **Deliberate local content differences:**"
    fields = [
        line[len(label) + 1 :]
        for line in entry.split("\n")
        if line == label or line.startswith((f"{label} ", f"{label}\t"))
    ]
    if len(fields) > 1:
        raise ProvenanceError(
            "The origin must have one valid Deliberate local content differences field."
        )
    if fields and fields[0].strip():
        return fields[0]
    return None


def read_origin(
    content: bytes, language: str, *, include_local_difference: bool = False
) -> GuideOrigin:
    """Verify source and destination, with an optional exact adoption action note."""
    try:
        text = content.decode("utf-8")
    except UnicodeError as error:
        raise ProvenanceError("The origin record must use UTF-8.") from error
    language_heading = LANGUAGE_HEADINGS.get(language)
    if language_heading is None:
        raise ProvenanceError(f"Unknown vendored language {language!r}.")
    sections = re.findall(
        rf"^## {language_heading}\r?\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    )
    if len(sections) != 1:
        raise ProvenanceError(f"Expected one retained {language_heading} origin entry.")
    entry = sections[0].replace("\r\n", "\n")
    repository = markdown_field(
        entry,
        "Source repository",
        r"\[([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\]\(https://github\.com/\1\)\.",
    )
    revision = markdown_field(entry, "Source commit", r"`([0-9a-f]{40})`\.")
    imported_blob = markdown_field(entry, "Imported consumer Git blob", r"`([0-9a-f]{40})`\.")
    assert repository is not None and revision is not None and imported_blob is not None
    upstream_prefix = re.escape(f"{GITHUB_BASE_URL}{repository}/blob/{revision}/")
    source_path = markdown_field(
        entry,
        "Imported consumer path",
        rf"\[`([A-Za-z0-9_./-]+\.md)`\]\({upstream_prefix}\1\)\.",
    )
    assert source_path is not None
    if any(part in {"", ".", ".."} for part in source_path.split("/")):
        raise ProvenanceError("The imported path must be relative to the source repository.")
    destination = GUIDE_DESTINATIONS[language]
    destination_pattern = re.escape(destination)
    markdown_field(entry, "Destination", rf"\[`({destination_pattern})`\]\(\.\./\1\)\.")
    return GuideOrigin(
        repository,
        revision,
        source_path,
        destination,
        imported_blob,
        markdown_field(entry, "Imported Version", rf"`({VERSION})`\.", required=False),
        markdown_field(entry, "Imported Last Updated", rf"`({LAST_UPDATED})`\.", required=False),
        read_local_difference(entry) if include_local_difference else None,
    )


def next_nonblank(lines: list[bytes], start: int) -> int:
    """Return the first row after a run of blank Markdown lines."""
    while start < len(lines) and not lines[start].strip(b" \t\r"):
        start += 1
    return start


def header_fields(lines: list[bytes]) -> tuple[tuple[int, bytes], tuple[int, bytes]]:
    """Locate the canonical Version and Last Updated values in the document header."""
    start = 0
    if lines[0].removesuffix(b"\r") == b"---":
        for start in range(1, len(lines)):
            if lines[start].removesuffix(b"\r") == b"---":
                start += 1
                break
        else:
            raise ProvenanceError("The initial document header is incomplete.")
    start = next_nonblank(lines, start)
    while start < len(lines) and lines[start].startswith(b"<!--"):
        while start < len(lines) and b"-->" not in lines[start]:
            start += 1
        if start == len(lines) or lines[start].split(b"-->", 1)[1].strip(b" \t\r"):
            raise ProvenanceError("The initial document comment is incomplete.")
        start = next_nonblank(lines, start + 1)
    if start == len(lines) or not lines[start].startswith(b"# "):
        raise ProvenanceError("The document title must precede the Version line.")
    version_row = next_nonblank(lines, start + 1)
    if (
        version_row == len(lines)
        or (
            version := re.fullmatch(
                rb"\*\*Version:\*\* (" + VERSION.encode("ascii") + rb")\r?", lines[version_row]
            )
        )
        is None
    ):
        raise ProvenanceError("Expected a document-level Version line after the title.")
    metadata = next_nonblank(lines, version_row + 1)
    if metadata == len(lines) or lines[metadata].removesuffix(b"\r") != b"## Metadata":
        raise ProvenanceError("Expected the document-level Metadata section after Version.")
    dates: list[tuple[int, bytes]] = []
    for row in range(metadata + 1, len(lines)):
        line = lines[row].removesuffix(b"\r")
        if not line.strip(b" \t"):
            continue
        if not line.startswith(b"- **"):
            break
        if line.startswith(b"- **Last Updated:**"):
            matched = re.fullmatch(
                rb"- \*\*Last Updated:\*\* (" + LAST_UPDATED.encode("ascii") + rb")", line
            )
            if matched is None:
                raise ProvenanceError("The document-level Last Updated bullet is invalid.")
            dates.append((row, matched.group(1)))
    if len(dates) != 1:
        raise ProvenanceError("Expected exactly one Last Updated bullet in Metadata.")
    return (version_row, version.group(1)), dates[0]


def restore_imported_header(content: bytes, origin: GuideOrigin) -> bytes:
    """Restore only the recorded values while retaining all other stored bytes."""
    if origin.imported_version is None or origin.imported_date is None:
        raise ProvenanceError("The origin record does not contain both imported metadata values.")
    lines = content.split(b"\n")
    version, date = header_fields(lines)
    for (row, old), imported in ((version, origin.imported_version), (date, origin.imported_date)):
        lines[row] = lines[row].replace(old, imported.encode("ascii"), 1)
    return b"\n".join(lines)


def upstream_blob_id(content: bytes) -> str:
    """Compute the Git SHA-1 object ID used by the recorded upstream import."""
    header = f"blob {len(content)}\0".encode("ascii")
    return hashlib.sha1(header + content, usedforsecurity=False).hexdigest()


def compare(
    content: bytes, origin: GuideOrigin, *, verify_metadata_only: bool = False
) -> Comparison:
    """Verify unchanged bytes or a requested exact metadata-only reconstruction."""
    candidate = upstream_blob_id(content)
    if candidate == origin.imported_blob:
        return Comparison("unchanged", candidate, origin.imported_blob)
    if (
        verify_metadata_only
        and upstream_blob_id(restore_imported_header(content, origin)) == origin.imported_blob
    ):
        return Comparison("metadata-only", candidate, origin.imported_blob)
    return Comparison("different", candidate, origin.imported_blob)


class GitCandidates:
    """Read a candidate from Git without updating the destination, index or object store."""

    def __init__(self, root: Path, *, committed_paths: Collection[str] = CANDIDATE_PATHS) -> None:
        self.root = root.resolve(strict=True)
        self.committed_paths = frozenset(committed_paths)
        self.environment = {
            key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")
        }
        self.environment.update(
            GIT_NO_LAZY_FETCH="1",
            GIT_OPTIONAL_LOCKS="0",
            GIT_TERMINAL_PROMPT="0",
        )
        if (
            Path(os.fsdecode(self.git("rev-parse", "--show-toplevel").rstrip())).resolve()
            != self.root
        ):
            raise ProvenanceError("Select the exact root of the candidate checkout.")

    def git(
        self,
        *args: str,
        data: bytes | None = None,
        object_environment: dict[str, str] | None = None,
    ) -> bytes:
        """Run a bounded local Git query against this exact checkout."""
        environment = self.environment | (object_environment or {})
        try:
            result = subprocess.run(
                [
                    "git",
                    "--no-replace-objects",
                    "--literal-pathspecs",
                    "-c",
                    "core.fsmonitor=false",
                    "-C",
                    str(self.root),
                    *args,
                ],
                input=data,
                capture_output=True,
                check=False,
                timeout=20,
                env=environment,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ProvenanceError(f"Git {args[0]} did not complete.") from error
        if result.returncode:
            raise ProvenanceError(f"Git {args[0]} failed with exit status {result.returncode}.")
        return result.stdout

    def commit(self, revision: str) -> str:
        """Resolve the selected revision to an unambiguous commit object."""
        commit = self.git("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")
        return commit.decode("ascii").strip()

    def blob(self, oid: str, *, object_environment: dict[str, str] | None = None) -> bytes:
        """Read a known Git blob without text normalization."""
        if BLOB_ID.fullmatch(oid) is None:
            raise ProvenanceError("Git did not return an object ID.")
        size = self.git("cat-file", "-s", oid, object_environment=object_environment)
        if int(size) > MAXIMUM_BLOB_BYTES:
            raise ProvenanceError("The stored candidate exceeds the verifier's byte limit.")
        return self.git("cat-file", "blob", oid, object_environment=object_environment)

    def committed(self, path: str, commit: str) -> bytes:
        """Read the selected path's literal stored bytes at the pinned commit."""
        if path not in self.committed_paths or BLOB_ID.fullmatch(commit) is None:
            raise ProvenanceError("Select a supported path and a pinned commit.")
        entry = self.git("ls-tree", "-z", commit, "--", path)
        match = re.fullmatch(rb"100(?:644|755) blob ([0-9a-f]+)\t([^\0]+)\0", entry)
        if match is None or match.group(2) != path.encode("utf-8"):
            raise ProvenanceError(f"The commit does not contain a regular candidate at {path}.")
        return self.blob(match.group(1).decode("ascii"))

    def working(self, relative: str) -> bytes:
        """Use Git's path conversion on the live candidate and read the resulting blob."""
        if relative not in CANDIDATE_PATHS:
            raise ProvenanceError("Select a supported origin or destination path.")
        path = self.root / relative
        if path.resolve() != path or not path.is_file():
            raise ProvenanceError(f"Expected a regular checkout candidate at {relative}.")
        with path.open("rb") as stream:
            content = stream.read(MAXIMUM_BLOB_BYTES + 1)
        if len(content) > MAXIMUM_BLOB_BYTES:
            raise ProvenanceError("The working candidate exceeds the verifier's byte limit.")
        attributes = self.git("check-attr", "-z", "filter", "--", relative).split(b"\0")
        if (
            len(attributes) != 4
            or attributes[:2] != [relative.encode("utf-8"), b"filter"]
            or attributes[2] not in {b"unspecified", b"unset"}
            or attributes[3]
        ):
            raise ProvenanceError("The candidate uses a Git clean filter.")
        common = Path(
            os.fsdecode(
                self.git("rev-parse", "--path-format=absolute", "--git-common-dir").rstrip()
            )
        )
        with TemporaryDirectory(prefix="vendored-guide-objects-") as folder:
            temporary = Path(folder) / "objects"
            temporary.mkdir()
            alternate = (common / "objects").as_posix()
            escaped = alternate.replace("\\", "\\\\").replace('"', '\\"')
            overrides = {
                "GIT_OBJECT_DIRECTORY": str(temporary),
                "GIT_ALTERNATE_OBJECT_DIRECTORIES": f'"{escaped}"',
            }
            oid = self.git(
                "hash-object",
                "-w",
                f"--path={relative}",
                "--stdin",
                data=content,
                object_environment=overrides,
            )
            return self.blob(oid.decode("ascii").strip(), object_environment=overrides)


def verify(root: Path, language: str, revision: str | None, metadata_only: bool) -> Comparison:
    """Verify an exact candidate and origin record from the same Git snapshot."""
    git = GitCandidates(root)
    if revision is None:
        origin = read_origin(git.working(ORIGIN_PATH), language)
        content = git.working(origin.destination)
    else:
        commit = git.commit(revision)
        origin = read_origin(git.committed(ORIGIN_PATH, commit), language)
        content = git.committed(origin.destination, commit)
    return compare(content, origin, verify_metadata_only=metadata_only)


def main() -> int:
    """Report the relationship to the pinned import without updating the repository."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=LANGUAGE_HEADINGS)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--revision", help="Read stored bytes at this commit instead of the checkout."
    )
    parser.add_argument(
        "--metadata-only",
        action="store_true",
        help="Compare after restoring the imported metadata values in memory.",
    )
    args = parser.parse_args()
    try:
        comparison = verify(args.repo_root, args.language, args.revision, args.metadata_only)
    except (OSError, ProvenanceError) as error:
        print(f"Origin verification failed. {error}", file=sys.stderr)
        return 1
    print(
        f"Candidate {comparison.candidate_blob} is {comparison.status} against import {comparison.imported_blob}."
    )
    return int(comparison.status == "different")


if __name__ == "__main__":
    raise SystemExit(main())
