"""Identify the checkout and the eligible per-worktree Markdown scan index."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from markdown_git_query import find_git_program, run_git_query, safe_index_prefix
from markdown_git_records import (
    IndexEntry,
    IndexEntryCollector,
    MarkdownGitError,
    parse_worktree_status,
)

_INDEX_NAME = re.compile(r"(?:index(?:\.lock)?|next-index-[0-9]+\.lock)")
_GIT_PATH_ADVICE = "so check the git program on PATH"


def has_own_git_entry(root: Path) -> bool:
    """Distinguish a source archive from an unreadable or unsupported Git marker."""
    entry = root / ".git"
    try:
        checked = os.lstat(entry)
    except FileNotFoundError:
        return False
    if entry.is_junction() or not (stat.S_ISDIR(checked.st_mode) or stat.S_ISREG(checked.st_mode)):
        raise MarkdownGitError("this root's .git entry is not a regular file or directory")
    return True


def decode_git_absolute_path(output: bytes, *, purpose: str, top_level: bool = False) -> Path:
    """Decode Git's path with at most one final LF removed."""
    raw = output.removesuffix(b"\n")
    suffix = f", {_GIT_PATH_ADVICE}" if top_level else ""
    if not raw:
        raise MarkdownGitError(f"Git {purpose} returned an empty path")
    if b"\0" in raw:
        raise MarkdownGitError(
            f"Git {purpose} returned a path containing NUL {raw[:200]!r}{suffix}"
        )
    try:
        text = raw.decode("utf-8") if os.name == "nt" else os.fsdecode(raw)
    except UnicodeDecodeError as error:
        raise MarkdownGitError(
            f"Git {purpose} returned invalid UTF-8 at byte offset {error.start}{suffix}"
        ) from error
    path = Path(text)
    if not path.is_absolute():
        raise MarkdownGitError(f"Git {purpose} returned a relative path {text[:200]!a}{suffix}")
    return path


def _directory_status(path: Path) -> os.stat_result:
    status = os.stat(path)
    if not stat.S_ISDIR(status.st_mode):
        raise MarkdownGitError("Git resolution did not identify a directory")
    if not status.st_ino:
        raise MarkdownGitError("Git directory identity is unavailable")
    return status


def verify_top_level(root: Path, output: bytes) -> None:
    """Require Git to have resolved the same verified native directory as this checkout."""
    top = decode_git_absolute_path(output, purpose="top-level discovery", top_level=True)
    if not os.path.samestat(_directory_status(root), _directory_status(top)):
        raise MarkdownGitError("Git reported a different worktree than the trusted checkout")


def choose_inherited_index(
    inherited: str | None, entry_base: Path, git_directory: Path
) -> Path | None:
    """Accept only eligible names directly inside the checked worktree Git directory."""
    if not inherited:
        return None
    candidate = Path(inherited)
    if not candidate.is_absolute():
        if candidate.drive or candidate.root:
            return None
        candidate = entry_base / candidate
    if not _INDEX_NAME.fullmatch(candidate.name):
        return None
    try:
        if not os.path.samestat(
            _directory_status(candidate.parent), _directory_status(git_directory)
        ):
            return None
    except FileNotFoundError, NotADirectoryError, ValueError, MarkdownGitError:
        return None
    selected = git_directory / candidate.name
    try:
        finding = os.lstat(selected)
    except FileNotFoundError, NotADirectoryError, ValueError:
        return None
    if not stat.S_ISREG(finding.st_mode) or selected.is_junction():
        return None
    return selected


def _index_signature(path: Path) -> tuple[int, int, int, int, int]:
    status = os.lstat(path)
    if not stat.S_ISREG(status.st_mode) or not status.st_ino or path.is_junction():
        raise MarkdownGitError(
            "the checked Git index is not an identifiable regular nonsymlink file"
        )
    return (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)


@dataclass(frozen=True)
class GitInventory:
    """Pinned Git query inputs and the selected worktree's staged records."""

    root: Path
    program: Path
    safe_prefix: tuple[str, ...]
    index: Path | None
    entries: dict[bytes, list[IndexEntry]]
    index_signature: tuple[int, int, int, int, int] | None = None

    def _verify_index(self) -> None:
        assert self.index is not None
        if _index_signature(self.index) != self.index_signature:
            raise MarkdownGitError("the checked Git index changed during explicit classification")

    def worktree_status(self, selected_links: Iterable[bytes]) -> dict[bytes, list[bytes]]:
        """Read native type changes for these guarded regular files with link stages."""
        keys = dict.fromkeys(selected_links)
        if not keys:
            return {}
        self._verify_index()
        names = [key.decode("utf-8") if os.name == "nt" else os.fsdecode(key) for key in keys]
        output = run_git_query(
            self.program,
            self.root,
            [
                *self.safe_prefix,
                "-c",
                "core.precomposeunicode=false",
                "diff-files",
                "--name-status",
                "-z",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=all",
                "--diff-filter=TU",
                "--",
                *names,
            ],
            index=self.index,
            reject_stderr=True,
        )
        self._verify_index()
        changes = parse_worktree_status(output)
        if not changes.keys() <= keys.keys():
            raise MarkdownGitError("Git returned worktree statuses outside the checked selection")
        return changes


def load_git_inventory(
    root: Path, entry_base: Path, inherited_index: str | None, matches: Callable[[bytes], bool]
) -> GitInventory | None:
    """Check the entire index once and keep only requested candidate records."""
    if not has_own_git_entry(root):
        return None
    program = find_git_program()
    verify_top_level(root, run_git_query(program, root, ["rev-parse", "--show-toplevel"]))
    prefix = tuple(safe_index_prefix(program, root))
    reported = run_git_query(program, root, ["rev-parse", "--absolute-git-dir"])
    git_directory = decode_git_absolute_path(reported, purpose="Git directory discovery").resolve(
        strict=True
    )
    if not stat.S_ISDIR(os.lstat(git_directory).st_mode):
        raise MarkdownGitError("Git directory discovery did not identify a directory")
    selected = choose_inherited_index(inherited_index, entry_base, git_directory)
    if selected is None:
        selected = git_directory / "index"
        try:
            status = os.lstat(selected)
        except FileNotFoundError:
            return GitInventory(root, program, prefix, None, {})
        if not stat.S_ISREG(status.st_mode) or selected.is_junction():
            raise MarkdownGitError("the default Git index is not a regular nonsymlink file")
    signature = _index_signature(selected)
    collector = IndexEntryCollector(matches)
    run_git_query(
        program,
        root,
        [*prefix, "ls-files", "--stage", "-z"],
        index=selected,
        receive_stdout=collector.receive,
    )
    if _index_signature(selected) != signature:
        raise MarkdownGitError("the checked Git index changed while Git listed its entries")
    return GitInventory(root, program, prefix, selected, collector.finish(), signature)
