"""Check fixed input spellings and acquire designated read-only repository data.

This standard-library helper does not inspect Git or load target-repository
code. Callers retain their own parsing, mode selection and error domains.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
from pathlib import Path, PurePosixPath
from unicodedata import normalize


class FixedInputSpellingError(ValueError):
    """A fixed input spelling or its safe filesystem lookup cannot be verified."""


def spelling_key(name: str) -> str:
    """Compare names without losing the directory's original spelling."""
    return normalize("NFD", normalize("NFD", name).casefold())


def safe_os_reason(error: OSError) -> str:
    """Describe an operating-system cause without exception filenames or text."""
    reason = "I/O error"
    if isinstance(error.errno, int):
        try:
            reason = os.strerror(error.errno)
        except OverflowError, ValueError:
            pass
    return f"{type(error).__name__}: {reason}"


def relative_location(root: Path, directory: Path) -> str:
    """Return a safe checked directory location for a filesystem diagnostic."""
    try:
        return directory.relative_to(root).as_posix()
    except ValueError:
        return "."


def directory_entries(root: Path, directory: Path) -> list[Path]:
    """Distinguish ordinary missing/non-directory input from listing failure."""
    try:
        status = directory.lstat()
        reject_link(root, directory, status)
        if not stat.S_ISDIR(status.st_mode):
            return []
        if not directory.resolve().is_relative_to(root):
            raise FixedInputSpellingError("An input directory escapes the repository root.")
        return list(directory.iterdir())
    except FileNotFoundError, NotADirectoryError:
        return []
    except OSError as error:
        location = relative_location(root, directory)
        raise FixedInputSpellingError(
            f"Cannot list input directory {location}: {safe_os_reason(error)}."
        ) from error


def reject_link(root: Path, path: Path, status: os.stat_result) -> None:
    """Refuse a reached repository link before it can affect normalization."""
    if stat.S_ISLNK(status.st_mode) or path.is_junction():
        raise FixedInputSpellingError(
            f"Symlinked validator input: {relative_location(root, path)}."
        )


def windows_alias_entry(
    root: Path, lookup: Path, entries: list[Path], *, intermediate: bool
) -> list[Path]:
    """Identify an ordinary host alias only through one stable listed entry."""
    location = relative_location(root, lookup.parent)
    try:
        status = lookup.lstat()
    except FileNotFoundError, NotADirectoryError:
        return []
    except OSError as error:
        raise FixedInputSpellingError(
            f"Cannot inspect input directory {location}: {safe_os_reason(error)}."
        ) from error
    try:
        reject_link(root, lookup, status)
        if intermediate and not stat.S_ISDIR(status.st_mode):
            return []
        matches = []
        if status.st_ino:
            for entry in entries:
                observed = entry.lstat()
                if (
                    not stat.S_ISLNK(observed.st_mode)
                    and not entry.is_junction()
                    and stat.S_IFMT(observed.st_mode) == stat.S_IFMT(status.st_mode)
                    and os.path.samestat(status, observed)
                ):
                    matches.append(entry)
        if len(matches) == 1:
            current = lookup.lstat()
            observed = matches[0].lstat()
            if (
                current.st_ino
                and os.path.samestat(status, current)
                and os.path.samestat(current, observed)
                and stat.S_IFMT(status.st_mode) == stat.S_IFMT(current.st_mode)
                and stat.S_IFMT(current.st_mode) == stat.S_IFMT(observed.st_mode)
                and not lookup.is_junction()
                and not matches[0].is_junction()
            ):
                return matches
    except OSError as error:
        raise FixedInputSpellingError(
            f"Cannot inspect input directory {location}: {safe_os_reason(error)}."
        ) from error
    raise FixedInputSpellingError(
        f"Cannot determine input spelling in {location}: ambiguous or unavailable file identity."
    )


def ordinary_external_target(target: Path) -> Path:
    """Decode ordinary external Windows targets without changing an input suffix."""
    value = str(target)
    if os.name == "nt" and value.startswith(("\\\\.\\", "\\??\\")):
        raise FixedInputSpellingError("Unsupported input ancestor link namespace.")
    if os.name == "nt" and value.startswith("\\\\?\\"):
        tail = value[4:]
        if tail[:4].casefold() == "unc\\":
            return Path("\\\\" + tail[4:])
        if len(tail) >= 3 and tail[0].isalpha() and tail[1:3] == ":\\":
            return Path(tail)
        raise FixedInputSpellingError("Unsupported input ancestor link namespace.")
    return target


def check_anchor(path: Path) -> None:
    """Keep input interpretation independent of ambient Windows drive state."""
    if os.name == "nt" and ((path.drive and not path.root) or (path.root and not path.drive)):
        raise FixedInputSpellingError("An input path must be relative or fully absolute.")


def external_prefix(path: Path) -> Path:
    """Canonicalize an inspected external prefix, never a reached input suffix."""
    try:
        return ordinary_external_target(path.resolve(strict=True))
    except OSError as error:
        raise FixedInputSpellingError(
            f"Cannot inspect input ancestor .: {safe_os_reason(error)}."
        ) from error
    except RuntimeError as error:
        raise FixedInputSpellingError("Cannot resolve input ancestor . (RuntimeError).") from error


def checked_input_value(raw_path: str | Path) -> str:
    """Admit the original value before constructing an input Path or doing I/O."""
    value = str(raw_path)
    if "\0" in value:
        raise FixedInputSpellingError("An input path contains a NUL character.")
    return value


def directory_step(
    root: Path, directories: list[Path], part: str, *, intermediate: bool
) -> tuple[list[Path], bool]:
    """Inspect one repository component without following any matching link."""
    matches: list[Path] = []
    host_changed = False
    for directory in directories:
        lexical_directory = Path(os.path.abspath(directory))
        lookup = Path(os.path.abspath(lexical_directory / part))
        if lookup.parent != lexical_directory or not lookup.is_relative_to(root):
            raise FixedInputSpellingError("An input component escapes its checked directory.")
        host_changed = host_changed or lookup.name != part
        entries = directory_entries(root, directory)
        exact = [entry for entry in entries if entry.name == part]
        selected = exact or [
            entry for entry in entries if spelling_key(entry.name) == spelling_key(lookup.name)
        ]
        if os.name == "nt" and not selected:
            selected = windows_alias_entry(root, lookup, entries, intermediate=intermediate)
            host_changed = host_changed or bool(selected)
        for entry in selected:
            try:
                status = entry.lstat()
                reject_link(root, entry, status)
                if not entry.resolve().is_relative_to(root):
                    raise FixedInputSpellingError("An input entry escapes the repository root.")
            except FileNotFoundError, NotADirectoryError:
                continue
            except OSError as error:
                location = relative_location(root, directory)
                raise FixedInputSpellingError(
                    f"Cannot inspect input directory {location}: {safe_os_reason(error)}."
                ) from error
            matches.append(entry)
    return matches, host_changed


def is_selected_root_directory(root: Path, selected: Path, status: os.stat_result) -> bool:
    """Recognize an ordinary root alias without resolving its requested suffix."""
    try:
        root_status = root.lstat()
        reject_link(root, root, root_status)
        for observed in (root_status, status):
            if not stat.S_ISDIR(observed.st_mode) or not observed.st_ino:
                raise FixedInputSpellingError(
                    "Cannot determine input ancestor identity: unavailable directory identity."
                )
        if not os.path.samestat(root_status, status):
            return False
        current_root = root.lstat()
        current_selected = selected.lstat()
        reject_link(root, root, current_root)
        if (
            not stat.S_ISDIR(current_root.st_mode)
            or not stat.S_ISDIR(current_selected.st_mode)
            or selected.is_junction()
            or not os.path.samestat(root_status, current_root)
            or not os.path.samestat(status, current_selected)
            or not os.path.samestat(current_root, current_selected)
        ):
            raise FixedInputSpellingError(
                "Cannot determine input ancestor identity: directory identity changed."
            )
        return True
    except OSError as error:
        raise FixedInputSpellingError(
            f"Cannot inspect input ancestor .: {safe_os_reason(error)}."
        ) from error


def observed_input_spellings(
    root: Path, requested: Path, *, allow_external: bool
) -> tuple[str, set[str], bool] | None:
    """Walk raw components, preserving parent cancellation and reached boundaries.

    Outside ancestors may be aliases, so inspect them one at a time. Once the
    selected repository is reached, its entries are checked without following
    links. Leaving it through ordinary parents does not erase prior checks.
    Missing and non-directory frames remain reversible on either side.
    """
    current = Path(requested.anchor) if requested.is_absolute() else root
    pending = list(requested.parts[1:] if requested.is_absolute() else requested.parts)
    if requested.is_absolute() and os.name == "nt":
        current = external_prefix(current)
    levels: list[list[Path]] | None = [[root]] if current == root else None
    normalized: list[str] = []
    host_changes = [False]
    seen: set[tuple[str, tuple[str, ...]]] = set()
    links = 0
    while True:
        if levels is None and current.is_relative_to(root):
            # A canonical external prefix can land below the selected root.
            # Replay its repository components; none are implicitly checked.
            pending = [*current.relative_to(root).parts, *pending]
            current = root
            levels = [[root]]
            normalized = []
            host_changes = [False]
        if not pending:
            break
        component = pending.pop(0)
        if levels is not None:
            if component == "..":
                if normalized:
                    normalized.pop()
                    levels.pop()
                    host_changes.pop()
                else:
                    if not allow_external:
                        raise FixedInputSpellingError("An input path escapes the repository root.")
                    levels = None
                    current = root.parent
                continue
            matches, changed = directory_step(
                root, levels[-1], component, intermediate=bool(pending)
            )
            levels.append(matches)
            normalized.append(component)
            host_changes.append(host_changes[-1] or changed)
            continue
        if component == "..":
            current = current.parent
            continue
        selected = current / component
        if selected.is_relative_to(root):
            pending = [*selected.relative_to(root).parts, *pending]
            current = root
            levels = [[root]]
            normalized = []
            host_changes = [False]
            continue
        try:
            status = selected.lstat()
        except FileNotFoundError, NotADirectoryError:
            current = selected
            continue
        except OSError as error:
            raise FixedInputSpellingError(
                f"Cannot inspect input ancestor .: {safe_os_reason(error)}."
            ) from error
        try:
            if stat.S_ISLNK(status.st_mode) or selected.is_junction():
                if links == 40:
                    raise FixedInputSpellingError("Input ancestor aliases exceed the link limit.")
                links += 1
                target = ordinary_external_target(selected.readlink())
                check_anchor(target)
                if not target.is_absolute():
                    target = selected.parent / target
                pending = [*target.parts[1:], *pending]
                current = Path(target.anchor)
                if os.name == "nt":
                    current = external_prefix(current)
                identity = (str(current), tuple(pending))
                if identity in seen:
                    raise FixedInputSpellingError("Input ancestor aliases contain a cycle.")
                seen.add(identity)
                continue
        except OSError as error:
            raise FixedInputSpellingError(
                f"Cannot inspect input ancestor .: {safe_os_reason(error)}."
            ) from error
        if stat.S_ISDIR(status.st_mode) and is_selected_root_directory(root, selected, status):
            # Keep pending untouched: the repository walk must inspect its raw suffix.
            current = root
            continue
        current = (
            external_prefix(selected)
            if os.name == "nt" and stat.S_ISDIR(status.st_mode)
            else selected
        )
    if current == root and levels is None:
        levels = [[root]]
    if levels is None:
        if allow_external:
            return None
        raise FixedInputSpellingError("An input path escapes the repository root.")
    expected = PurePosixPath(*normalized).as_posix()
    observed = {entry.relative_to(root).as_posix() for entry in levels[-1]}
    return expected, observed, host_changes[-1]


def _spelling_refusal(
    expected: str, spelling: str | None, *, host_changed: bool = False
) -> FixedInputSpellingError:
    """Keep safe correction guidance shared by spelling checks and checked reads."""
    if spelling is None:
        return FixedInputSpellingError(
            f"Incorrect spelling for {expected!r}: observed spelling cannot be established. "
            "Preserve existing entries and inspect the input option or declaration."
        )
    remedy = (
        "Correct the input option or declaration to use the observed spelling. "
        "The host normalizes the requested spelling."
        if host_changed
        else "Do not overwrite an existing entry. For a tracked path, use git mv through "
        "an unused temporary path, then rename to the expected spelling only when that "
        "destination is unused. For an untracked path, use a filesystem rename through "
        "an unused temporary path. Preserve distinct existing entries."
    )
    return FixedInputSpellingError(
        f"Incorrect spelling for {expected!r}: found {spelling!r}. {remedy}"
    )


def refuse_misspelled_input(
    root: Path, raw_path: str | Path, *, allow_external: bool = False
) -> None:
    """Refuse a misspelled fixed repository input before its caller uses it.

    The explicit external-file route is inspected until its final boundary is
    known. Reached repository links are refused even through an external alias.
    """
    value = checked_input_value(raw_path)
    requested = Path(value)
    check_anchor(requested)
    requested = ordinary_external_target(requested)
    try:
        root = root.resolve()
    except OSError as error:
        raise FixedInputSpellingError(
            f"Cannot inspect input directory .: {safe_os_reason(error)}."
        ) from error
    except RuntimeError as error:
        raise FixedInputSpellingError("Cannot resolve input directory . (RuntimeError).") from error
    observation = observed_input_spellings(root, requested, allow_external=allow_external)
    if observation is None:
        return
    expected, observed, host_changed = observation
    for spelling in sorted(observed - {expected}):
        raise _spelling_refusal(expected, spelling, host_changed=host_changed)


def _checked_input_parts(relative_path: str) -> tuple[str, ...]:
    """Accept exact, traversal-free repository-relative input spellings."""
    value = checked_input_value(relative_path)
    parts = tuple(value.split("/"))
    if "\\" in value or ":" in value or any(part in {"", ".", ".."} for part in parts):
        raise FixedInputSpellingError("Expected an exact repository-relative input path.")
    return parts


def _contained_input_target(root: Path, path: Path) -> Path:
    """Resolve a separately checked spelling without changing acquisition spelling."""
    target = path.resolve(strict=True)
    if not target.is_relative_to(root):
        raise FixedInputSpellingError("The checked input target escapes the repository root.")
    return target


def _checked_input_entry(
    root: Path, parts: tuple[str, ...], *, allow_contained_junctions: bool
) -> tuple[Path, os.stat_result] | None:
    """Inspect reached lexical entries before following any permitted junction."""
    current = root
    for index, part in enumerate(parts):
        try:
            entries = list(current.iterdir())
        except OSError as error:
            location = relative_location(root, current)
            raise FixedInputSpellingError(
                f"Cannot list input directory {location}: {safe_os_reason(error)}."
            ) from error
        names = {entry.name for entry in entries}
        current = current / part
        if part not in names:
            expected = PurePosixPath(*parts[: index + 1]).as_posix()
            matches = sorted(name for name in names if spelling_key(name) == spelling_key(part))
            if matches:
                observed: str | None = relative_location(root, current.parent / matches[0])
                raise _spelling_refusal(expected, observed)
            try:
                current.lstat()
            except FileNotFoundError, ValueError:
                return None
            except OSError as error:
                too_long = os.name == "posix" and error.errno == errno.ENAMETOOLONG
                invalid_name = os.name == "nt" and getattr(error, "winerror", None) == 123
                if too_long or invalid_name:
                    return None
                raise
            aliases = windows_alias_entry(
                root, current, entries, intermediate=index < len(parts) - 1
            )
            observed = relative_location(root, aliases[0]) if aliases else None
            raise _spelling_refusal(expected, observed, host_changed=bool(aliases))
        try:
            info = current.lstat()
        except ValueError as error:
            location = relative_location(root, current)
            raise FixedInputSpellingError(
                f"Cannot inspect checked input {location} ({type(error).__name__})."
            ) from error
        if stat.S_ISLNK(info.st_mode):
            raise FixedInputSpellingError("The checked input contains a symbolic link.")
        junction = current.is_junction()
        reparse = bool(
            getattr(info, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        )
        if junction:
            if not allow_contained_junctions or index == len(parts) - 1:
                raise FixedInputSpellingError("The checked input contains a refused junction.")
            _contained_input_target(root, current)
        elif reparse:
            raise FixedInputSpellingError("The checked input contains an unknown reparse point.")
        if index < len(parts) - 1:
            if not stat.S_ISDIR(info.st_mode):
                raise FixedInputSpellingError("The checked input has a non-directory parent.")
            _contained_input_target(root, current)
        elif not stat.S_ISREG(info.st_mode):
            raise FixedInputSpellingError("The checked input is not a regular file.")
        else:
            return current, info
    raise FixedInputSpellingError("Expected a nonempty checked input path.")


def _checked_input_identity(info: os.stat_result) -> tuple[int, int]:
    """Require the native file identifier rather than size/timestamp similarity."""
    if info.st_ino == 0:
        raise FixedInputSpellingError("The checked input's native identity is unavailable.")
    return info.st_dev, info.st_ino


def _opened_input_final_path(descriptor: int) -> Path:
    """Query the opened object, never substitute resolution of its requested name."""
    if sys.platform == "win32":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        query = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
        query.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        query.restype = wintypes.DWORD
        handle = msvcrt.get_osfhandle(descriptor)
        capacity = 512
        for _ in range(3):
            buffer = ctypes.create_unicode_buffer(capacity)
            length = query(handle, buffer, capacity, 0)
            if length == 0:
                raise ctypes.WinError(ctypes.get_last_error())
            if length < capacity:
                return ordinary_external_target(Path(buffer.value))
            if length > 32768:
                break
            capacity = length
        raise FixedInputSpellingError("The opened input's final path cannot be established.")
    if sys.platform.startswith("linux"):
        return Path(os.readlink(f"/proc/self/fd/{descriptor}"))
    if sys.platform == "darwin":
        import fcntl

        # Apple's F_GETPATH uses a MAXPATHLEN (1024-byte) output buffer.
        result = fcntl.fcntl(descriptor, 50, bytes(1024))
        return Path(os.fsdecode(result.split(b"\0", 1)[0]))
    raise FixedInputSpellingError("Opened input final-path verification is unavailable.")


def read_checked_input_text(
    root: Path, relative_path: str, *, allow_contained_junctions: bool = False
) -> str | None:
    """Read a verified original spelling, or return None for a no-entry outcome.

    An unlisted lookup returns None when its status check raises FileNotFoundError
    or ValueError, reports ENAMETOOLONG on POSIX, or reports Windows error 123.
    A failed status or access check for a listed entry is a refusal.

    A path value error from strict repository-root resolution is a refusal.

    This separate acquisition API leaves the existing spelling-only policy intact.
    Contained Windows junctions need explicit caller designation. Every opened
    object must prove native identity and final-path containment before any read.

    Raises:
        FixedInputSpellingError: Acquisition is unsafe or unverifiable, or a
            handled filesystem or resolution operation fails.
        UnicodeDecodeError: Acquired content is not UTF-8.
    """
    descriptor = -1
    try:
        parts = _checked_input_parts(relative_path)
        try:
            trusted_root = root.resolve(strict=True)
        except (OSError, ValueError) as error:
            if isinstance(error, OSError):
                raise
            raise FixedInputSpellingError(
                f"Cannot resolve the repository root ({type(error).__name__})."
            ) from error
        checked = _checked_input_entry(
            trusted_root, parts, allow_contained_junctions=allow_contained_junctions
        )
        if checked is None:
            return None
        lexical, before = checked
        target = _contained_input_target(trusted_root, lexical)
        identity = _checked_input_identity(before)
        if _checked_input_identity(target.stat()) != identity:
            raise FixedInputSpellingError("The checked input's target identity changed.")
        flags = (
            os.O_RDONLY
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOINHERIT", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        if os.name == "posix":
            nonblocking = getattr(os, "O_NONBLOCK", None)
            no_follow = getattr(os, "O_NOFOLLOW", None)
            if not isinstance(nonblocking, int) or not isinstance(no_follow, int):
                raise FixedInputSpellingError("Safe checked-input open flags are unavailable.")
            flags |= nonblocking | no_follow
        descriptor = os.open(lexical, flags)
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise FixedInputSpellingError("The opened input is not a regular file.")
        if _checked_input_identity(opened) != identity:
            raise FixedInputSpellingError("The opened input's native identity changed.")
        final_path = _opened_input_final_path(descriptor)
        if not final_path.is_absolute():
            raise FixedInputSpellingError("The opened input has no absolute final path.")
        final_target = _contained_input_target(trusted_root, final_path)
        if _checked_input_identity(final_target.stat()) != identity:
            raise FixedInputSpellingError("The opened input's final-path identity changed.")
        rechecked = _checked_input_entry(
            trusted_root, parts, allow_contained_junctions=allow_contained_junctions
        )
        if rechecked is None or _checked_input_identity(rechecked[1]) != identity:
            raise FixedInputSpellingError("The checked original input identity changed.")
        if _checked_input_identity(lexical.stat()) != identity:
            raise FixedInputSpellingError("The checked original input identity changed.")
        with os.fdopen(descriptor, "r", encoding="utf-8-sig") as stream:
            descriptor = -1
            return stream.read()
    except FixedInputSpellingError as error:
        raise FixedInputSpellingError(f"Cannot read {relative_path!r}: {error}") from error
    except OSError as error:
        raise FixedInputSpellingError(
            f"Cannot read {relative_path!r}: {safe_os_reason(error)}."
        ) from error
    except RuntimeError as error:
        raise FixedInputSpellingError(
            f"Cannot resolve checked input {relative_path!r} (RuntimeError)."
        ) from error
    finally:
        if descriptor >= 0:
            os.close(descriptor)
