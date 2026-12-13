"""Stream Git inventory and retain evidence for selected template paths."""

import os
from pathlib import Path

import instruction_contract_core as core


class SelectedInventory:
    """Accumulate evidence only for exact files and directory targets in the request."""

    def __init__(self, files: set[str], directories: set[str]) -> None:
        self.directories = {os.fsencode(path) for path in directories}
        self.spellings = {os.fsencode(path): path for path in files | directories}
        self.capacity = max(map(len, self.spellings), default=0) + 1
        self.pending = bytearray()
        self.matched: set[bytes] = set()

    def record(self, prefix: bytes) -> None:
        if not prefix:
            raise ValueError("Git inventory contained an empty path record.")
        if prefix in self.spellings:
            self.matched.add(prefix)
        while b"/" in prefix:
            prefix = prefix.rsplit(b"/", 1)[0]
            if prefix in self.directories:
                self.matched.add(prefix)

    def consume(self, chunk: bytes) -> None:
        pieces = chunk.split(b"\0")
        for piece in pieces[:-1]:
            self.pending.extend(piece[: self.capacity - len(self.pending)])
            self.record(bytes(self.pending))
            self.pending.clear()
        self.pending.extend(pieces[-1][: self.capacity - len(self.pending)])

    def finish(self) -> set[str]:
        if self.pending:
            raise ValueError("Git inventory ended before the last path record was terminated.")
        return {self.spellings[path] for path in self.matched}


def selected_git_paths(root: Path, files: set[str], directories: set[str]) -> set[str]:
    """Obtain complete Git visibility for requested paths without buffering the full inventory."""
    if not files and not directories:
        return set()
    try:
        prefix = core.git_inventory_safe_prefix(root)
        top = core.decode_git_output(
            core.run_bounded_git(
                root, [*prefix, "rev-parse", "--show-toplevel"], require_empty_stderr=True
            ),
            "top-level discovery",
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
    matched = SelectedInventory(files, directories)
    try:
        core.run_bounded_git(
            root,
            [*prefix, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            receive_stdout=matched.consume,
            require_empty_stderr=True,
        )
    except core.InstructionContractValidationError as error:
        raise core.InstructionContractValidationError(
            f"Git could not verify the requested template link inventory. {error}"
        ) from error
    try:
        return matched.finish()
    except ValueError as error:
        raise core.InstructionContractValidationError(str(error)) from error
