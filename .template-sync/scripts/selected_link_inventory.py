"""Stream Git inventory and retain evidence for selected template paths."""

import os
from pathlib import Path

import instruction_contract_core as core

GIT_PATH_STATUS_TAGS = frozenset({b"H ", b"S ", b"M ", b"? "})
INVALID_PATH_COMPONENTS = frozenset({b"", b".", b".."})


class GitInventoryRecordError(ValueError):
    """A known structural error in an otherwise selected Git inventory."""


def git_path_spelling(path: str) -> str:
    """Translate an OS-origin path into reversible Git byte spelling."""
    if os.name == "nt":
        raw = path.encode("utf-8", errors="surrogatepass")
    else:
        raw = os.fsencode(path)
    return raw.decode("utf-8", errors="surrogateescape")


class SelectedInventory:
    """Accumulate evidence only for exact files and directory targets in the request."""

    def __init__(self, files: set[str], directories: set[str]) -> None:
        self.spellings = {
            path.encode("utf-8", errors="surrogateescape"): path for path in files | directories
        }
        self.directories = {key for key, path in self.spellings.items() if path in directories}
        self.capacity = max(map(len, self.spellings), default=0) + 1
        self.tag = bytearray()
        self.pending = bytearray()
        self.component_prefix = b""
        self.matched: set[bytes] = set()

    def record(self, prefix: bytes) -> None:
        if self.tag and len(self.tag) != 2:
            raise GitInventoryRecordError("Git inventory contained an incomplete path status tag.")
        if not prefix:
            raise GitInventoryRecordError("Git inventory contained an empty path record.")
        if not self.component_prefix and self.tag == b"? ":
            # Git lists an embedded untracked repository as an opaque directory.
            # That boundary reports no file or descendant.
            return
        if self.component_prefix in INVALID_PATH_COMPONENTS:
            raise GitInventoryRecordError("Git inventory contained an invalid path component.")
        if prefix in self.spellings:
            self.matched.add(prefix)
        while b"/" in prefix:
            prefix = prefix.rsplit(b"/", 1)[0]
            if prefix in self.directories:
                self.matched.add(prefix)
            strict = prefix + b"/"
            if strict in self.directories:
                self.matched.add(strict)

    def consume_fragment(self, piece: bytes) -> None:
        """Read the tag and validate all path components, even beyond the matching prefix."""
        remaining_tag = 2 - len(self.tag)
        if remaining_tag:
            self.tag.extend(piece[:remaining_tag])
            if len(self.tag) < 2:
                return
            if bytes(self.tag) not in GIT_PATH_STATUS_TAGS:
                raise GitInventoryRecordError("Git inventory contained an invalid path status tag.")
            piece = piece[remaining_tag:]
        self.pending.extend(piece[: self.capacity - len(self.pending)])
        components = piece.split(b"/")
        # Three bytes distinguish a valid long component from an empty, dot, or dot-dot component.
        first = (self.component_prefix + components[0][:3])[:3]
        if len(components) == 1:
            self.component_prefix = first
            return
        if first in INVALID_PATH_COMPONENTS or any(
            component in INVALID_PATH_COMPONENTS for component in components[1:-1]
        ):
            raise GitInventoryRecordError("Git inventory contained an invalid path component.")
        self.component_prefix = components[-1][:3]

    def consume(self, chunk: bytes) -> None:
        pieces = chunk.split(b"\0")
        for piece in pieces[:-1]:
            self.consume_fragment(piece)
            self.record(bytes(self.pending))
            self.tag.clear()
            self.pending.clear()
            self.component_prefix = b""
        self.consume_fragment(pieces[-1])

    def finish(self) -> set[str]:
        if self.tag or self.pending:
            raise GitInventoryRecordError(
                "Git inventory ended before the last path record was terminated."
            )
        return {self.spellings[path] for path in self.matched}


def selected_git_paths(root: Path, files: set[str], directories: set[str]) -> set[str]:
    """Stream complete visibility for requested paths in reversible Git spelling.

    A trailing slash on a directory request requires a visible descendant.
    Other directory requests also accept an exact entry.
    """
    if not files and not directories:
        return set()
    try:
        prefix = core.git_inventory_safe_prefix(root)
        raw_top = core.run_bounded_git(
            root, [*prefix, "rev-parse", "--show-toplevel"], require_empty_stderr=True
        )
        top = (
            core.decode_git_output(raw_top, "top-level discovery")
            if os.name == "nt"
            else os.fsdecode(raw_top)
        ).rstrip("\r\n")
    except core.InstructionContractValidationError as error:
        raise core.InstructionContractValidationError(
            f"Git could not verify the worktree for the template link inventory. {error}"
        ) from error
    if not top or any(char in top for char in "\r\n\0") or not Path(top).is_absolute():
        raise core.InstructionContractValidationError(
            "Git inventory returned an invalid validation root."
        )
    try:
        observed_root = Path(top).resolve(strict=True)
        expected_root = root.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise core.InstructionContractValidationError(
            "Git inventory could not resolve the validation root."
        ) from error
    if observed_root != expected_root:
        raise core.InstructionContractValidationError(
            "Git inventory did not resolve to the validation root."
        )
    try:
        matched = SelectedInventory(files, directories)
    except UnicodeEncodeError as error:
        raise core.InstructionContractValidationError(
            "Git inventory could not encode a requested Git path."
        ) from error
    try:
        core.run_bounded_git(
            root,
            [*prefix, "ls-files", "-t", "-z", "--cached", "--others", "--exclude-standard"],
            receive_stdout=matched.consume,
            require_empty_stderr=True,
        )
    except core.InstructionContractValidationError as error:
        cause = error.__cause__
        detail = f"{error} {cause}" if isinstance(cause, GitInventoryRecordError) else str(error)
        raise core.InstructionContractValidationError(
            f"Git could not verify the requested template link inventory. {detail}"
        ) from error
    try:
        return matched.finish()
    except ValueError as error:
        raise core.InstructionContractValidationError(str(error)) from error
