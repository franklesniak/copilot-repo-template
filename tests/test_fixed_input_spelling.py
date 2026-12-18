"""Exercise directory spelling checks and their selected-root boundaries."""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path
from typing import Any
from unicodedata import normalize

from tests._pytest_compat import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1] / ".github" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import fixed_input_spelling as spelling  # noqa: E402


def write_input(root: Path, relative: str = "config/Rules.json") -> Path:
    """Write a regular untracked input under its declared spelling."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n", encoding="utf-8")
    return path


def directory_link(link: Path, target: Path) -> None:
    """Create the actual fixture link or report the missing host capability."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"Directory symlink unavailable: {type(error).__name__}")


@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_exact_untracked_input_and_genuine_absence(tmp_path: Path, absolute: bool) -> None:
    """Correctly spelled untracked inputs need no Git metadata; absence is ordinary."""
    target = write_input(tmp_path)
    for relative in ("config/Rules.json", "config/absent.json", "missing/absent.json"):
        requested = tmp_path / relative if absolute else relative
        spelling.refuse_misspelled_input(tmp_path, requested)
    assert target.read_text(encoding="utf-8") == "{}\n"
    assert not (tmp_path / ".git").exists()


@pytest.mark.parametrize(
    ("declared", "observed"),
    [
        ("config/Rules.json", "Config/Rules.json"),
        ("config/Rules.json", "config/rules.json"),
        ("config/Caf\u00e9.json", "config/CAF\u00c9.json"),
        ("config/Caf\u00e9.json", "config/" + normalize("NFD", "Caf\u00e9.json")),
    ],
    ids=["parent-case", "leaf-case", "unicode-case", "unicode-normalization"],
)
def test_observed_directory_spelling_is_checked_before_use(
    tmp_path: Path, declared: str, observed: str
) -> None:
    """Compare actual directory names even when the host accepts the declaration."""
    target = write_input(tmp_path, observed)
    actual = next(target.parent.iterdir()).name
    if actual == Path(declared).name and target.parent.name == Path(declared).parent.name:
        pytest.skip("Filesystem stores this declaration with the expected spelling.")
    with pytest.raises(spelling.FixedInputSpellingError, match="Incorrect spelling") as caught:
        spelling.refuse_misspelled_input(tmp_path, declared)
    message = str(caught.value)
    assert "Do not overwrite" in message
    assert str(tmp_path) not in message
    assert target.read_text(encoding="utf-8") == "{}\n"


def test_exact_entry_wins_without_conflating_distinct_siblings(tmp_path: Path) -> None:
    """A genuinely distinct exact entry remains usable alongside a folded sibling."""
    target = write_input(tmp_path)
    other = target.with_name("rules.json")
    if other.exists():
        pytest.skip("Filesystem aliases these two names.")
    other.write_text("different\n", encoding="utf-8")
    spelling.refuse_misspelled_input(tmp_path, "config/Rules.json")
    assert target.read_text(encoding="utf-8") == "{}\n"
    assert other.read_text(encoding="utf-8") == "different\n"


@pytest.mark.parametrize("frame", ["directory", "missing", "file"], ids=str)
@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_safe_parent_cancellation_preserves_ordinary_resolution(
    tmp_path: Path, frame: str, absolute: bool
) -> None:
    """Canceled ordinary directory, missing and file components keep prior behavior."""
    write_input(tmp_path)
    if frame == "directory":
        (tmp_path / "Canceled").mkdir()
    elif frame == "file":
        (tmp_path / "Canceled").write_text("unused\n", encoding="utf-8")
    relative = "Canceled/../config/Rules.json"
    spelling.refuse_misspelled_input(tmp_path, str(tmp_path / relative) if absolute else relative)
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("frame", ["missing", "file"], ids=str)
def test_absolute_canceled_external_ancestor_preserves_input(tmp_path: Path, frame: str) -> None:
    """Canceled outside frames do not prevent entry to the selected repository."""
    root = tmp_path / "repository"
    root.mkdir()
    write_input(root)
    if frame == "file":
        (tmp_path / "canceled").write_text("unused\n", encoding="utf-8")
    requested = str(tmp_path / "canceled") + "/../repository/config/Rules.json"
    spelling.refuse_misspelled_input(root, requested)


def test_parent_cancellation_does_not_hide_effective_misspelling(tmp_path: Path) -> None:
    """Normalize canceled frames while still checking the effective declaration."""
    write_input(tmp_path, "Config/Rules.json")
    with pytest.raises(spelling.FixedInputSpellingError, match="Incorrect spelling"):
        spelling.refuse_misspelled_input(tmp_path, "missing/../config/Rules.json")


def test_canceled_frame_restores_all_folded_directory_branches(tmp_path: Path) -> None:
    """A parent pop restores every prior candidate rather than choosing a branch."""
    first = tmp_path / "Config"
    first.mkdir()
    other = tmp_path / "CONFIG"
    if other.exists():
        pytest.skip("Filesystem aliases these distinct directory spellings.")
    other.mkdir()
    write_input(tmp_path, "Config/Rules.json")
    write_input(tmp_path, "CONFIG/Rules.json")
    with pytest.raises(spelling.FixedInputSpellingError, match="Incorrect spelling"):
        spelling.refuse_misspelled_input(tmp_path, "config/missing/../Rules.json")
    write_input(tmp_path, "Exact.json")
    spelling.refuse_misspelled_input(tmp_path, "config/missing/../../Exact.json")


@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_external_files_require_explicit_route(tmp_path: Path, absolute: bool) -> None:
    """Explicit external data remains usable without treating it as repository input."""
    root = tmp_path / "repository"
    root.mkdir()
    external = write_input(tmp_path / "external")
    requested = external if absolute else "../external/config/Rules.json"
    with pytest.raises(spelling.FixedInputSpellingError, match="escapes"):
        spelling.refuse_misspelled_input(root, requested)
    spelling.refuse_misspelled_input(root, requested, allow_external=True)
    spelling.refuse_misspelled_input(root, external.with_name("absent.json"), allow_external=True)


@pytest.mark.parametrize("canceled", [False, True], ids=["reached", "canceled"])
def test_repository_directory_links_are_never_canceled(tmp_path: Path, canceled: bool) -> None:
    """No-follow checks occur when a repository link is reached, before parents."""
    root = tmp_path / "repository"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    write_input(root)
    directory_link(root / "linked", external)
    requested = "linked/../config/Rules.json" if canceled else "linked/file.json"
    with pytest.raises(spelling.FixedInputSpellingError, match="Symlinked"):
        spelling.refuse_misspelled_input(root, requested, allow_external=True)


def test_external_ancestor_alias_preserves_repository_suffix(tmp_path: Path) -> None:
    """An external alias to the repository cannot erase a suffix spelling error."""
    root = tmp_path / "repository"
    root.mkdir()
    write_input(root, "Config/Rules.json")
    alias = tmp_path / "alias"
    directory_link(alias, root)
    with pytest.raises(spelling.FixedInputSpellingError, match="Incorrect spelling"):
        spelling.refuse_misspelled_input(root, alias / "config/Rules.json", allow_external=True)


def test_external_ancestor_alias_cannot_hide_reached_repository_link(tmp_path: Path) -> None:
    """Entering by an outside alias still checks a repository link leading outside."""
    root = tmp_path / "repository"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    directory_link(root / "linked", external)
    alias = tmp_path / "alias"
    directory_link(alias, root)
    with pytest.raises(spelling.FixedInputSpellingError, match="Symlinked"):
        spelling.refuse_misspelled_input(root, alias / "linked/data.json", allow_external=True)


def test_relative_external_route_may_leave_and_reenter_normally(tmp_path: Path) -> None:
    """Permitted parent exits do not permanently lock external data to the root."""
    root = tmp_path / "repository"
    root.mkdir()
    write_input(root)
    alias = tmp_path / "alias"
    directory_link(alias, root)
    spelling.refuse_misspelled_input(
        root, "missing/../../alias/config/Rules.json", allow_external=True
    )


def test_external_alias_to_descendant_replays_checked_prefix(tmp_path: Path) -> None:
    """A permitted ancestor alias below root still checks every effective component."""
    root = tmp_path / "repository"
    root.mkdir()
    target = write_input(root)
    alias = tmp_path / "alias"
    directory_link(alias, target.parent)
    spelling.refuse_misspelled_input(root, alias / target.name, allow_external=True)
    with pytest.raises(spelling.FixedInputSpellingError, match="Incorrect spelling"):
        spelling.refuse_misspelled_input(root, alias / target.name.upper(), allow_external=True)


@pytest.mark.parametrize("error_kind", ["permission", "generic", "fallback"], ids=str)
def test_listing_failure_retains_safe_cause(
    tmp_path: Path, monkeypatch: Any, error_kind: str
) -> None:
    """Listing errors name the checked relative directory without exception paths."""
    write_input(tmp_path)
    original = Path.iterdir
    private_name = str(tmp_path / "unrelated-private-file")
    cause: OSError
    if error_kind == "permission":
        cause = PermissionError(errno.EACCES, "untrusted exception detail", private_name)
    elif error_kind == "generic":
        cause = OSError(errno.EIO, "untrusted exception detail", private_name)
    else:
        cause = OSError(None, "untrusted exception detail", private_name)

    def fail_selected(directory: Path):
        if directory == tmp_path / "config":
            raise cause
        return original(directory)

    monkeypatch.setattr(Path, "iterdir", fail_selected)
    with pytest.raises(
        spelling.FixedInputSpellingError, match="Cannot list input directory config"
    ) as caught:
        spelling.refuse_misspelled_input(tmp_path, "config/Rules.json")
    assert caught.value.__cause__ is cause
    message = str(caught.value)
    assert type(cause).__name__ in message
    assert (os.strerror(cause.errno) if isinstance(cause.errno, int) else "I/O error") in message
    assert private_name not in message
    assert "untrusted exception detail" not in message
    assert str(tmp_path) not in message


def test_invalid_string_admission_precedes_input_lookup(tmp_path: Path, monkeypatch: Any) -> None:
    """Reject invalid input values before any provider filesystem lookup."""

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Filesystem lookup preceded input admission.")

    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(Path, "iterdir", forbidden)
    monkeypatch.setattr(Path, "lstat", forbidden)
    with pytest.raises(spelling.FixedInputSpellingError, match="NUL"):
        spelling.refuse_misspelled_input(tmp_path, "config/" + chr(0) + ".json")


@pytest.mark.skipif(os.name != "nt", reason="Windows ordinary filename aliases")
def test_windows_ordinary_alias_is_identified_in_actual_fixture(tmp_path: Path) -> None:
    """A real host alias is matched to its directory entry before caller use."""
    target = write_input(tmp_path)
    requested = tmp_path / "config/Rules.json."
    if not requested.exists() or not requested.samefile(target):
        pytest.skip("This actual fixture does not accept the ordinary filename alias.")
    with pytest.raises(spelling.FixedInputSpellingError, match="Incorrect spelling") as caught:
        spelling.refuse_misspelled_input(tmp_path, "config/Rules.json.")
    assert "Correct the input option" in str(caught.value)


def ordinary_root_alias(root: Path, monkeypatch: Any) -> Path:
    """Model only POSIX lookup of an ordinary root alias, without link resolution."""
    alias = root.with_name(root.name.upper())
    assert alias != root
    original = Path.lstat

    def lookup(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        return original(root if path == alias else path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lookup)
    return alias


@pytest.mark.skipif(os.name != "posix", reason="Controlled POSIX ordinary directory lookup")
@pytest.mark.parametrize("boundary", ["spelling", "link"], ids=str)
def test_ordinary_root_alias_preserves_repository_suffix_policy(
    tmp_path: Path, monkeypatch: Any, boundary: str
) -> None:
    """A reached ordinary root identity must activate spelling and no-follow checks."""
    root = tmp_path / "repository"
    root.mkdir()
    if boundary == "spelling":
        write_input(root)
        suffix, diagnostic = "config/rules.json", "Incorrect spelling"
    else:
        outside = tmp_path / "external"
        outside.mkdir()
        directory_link(root / "linked", outside)
        suffix, diagnostic = "linked/data.json", "Symlinked"
    alias = ordinary_root_alias(root, monkeypatch)
    with pytest.raises(spelling.FixedInputSpellingError, match=diagnostic):
        spelling.refuse_misspelled_input(root, alias / suffix, allow_external=True)


@pytest.mark.skipif(os.name != "posix", reason="Controlled POSIX ordinary directory lookup")
def test_ordinary_root_alias_keeps_exact_absent_and_external_routes(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Identity matching preserves supported inputs without listing outside ancestors."""
    root = tmp_path / "repository"
    root.mkdir()
    write_input(root)
    external = write_input(tmp_path / "external")
    assert root.stat().st_dev == external.parent.stat().st_dev
    assert not root.samefile(external.parent)
    alias = ordinary_root_alias(root, monkeypatch)
    original = Path.iterdir

    def checked_listing(path: Path) -> Any:
        assert path.is_relative_to(root), "Outside ancestors need search permission only."
        return original(path)

    monkeypatch.setattr(Path, "iterdir", checked_listing)
    for suffix in ("config/Rules.json", "config/absent.json", "missing/../config/Rules.json"):
        spelling.refuse_misspelled_input(root, alias / suffix, allow_external=True)
    spelling.refuse_misspelled_input(root, external, allow_external=True)
    spelling.refuse_misspelled_input(root, "../external/config/Rules.json", allow_external=True)
    spelling.refuse_misspelled_input(root, "../REPOSITORY/config/Rules.json", allow_external=True)


@pytest.mark.parametrize("side", ["root", "selected"], ids=str)
def test_ordinary_directory_identity_unavailable_is_not_external_success(
    tmp_path: Path, monkeypatch: Any, side: str
) -> None:
    """An unavailable identity refuses classification instead of bypassing the root."""
    root = tmp_path / "repository"
    root.mkdir()
    selected = tmp_path / "external"
    selected.mkdir()
    original = Path.lstat
    unavailable = root if side == "root" else selected

    def lookup(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        result = original(path, *args, **kwargs)
        if path == unavailable:
            fields = list(result)
            fields[1] = 0
            return os.stat_result(fields)
        return result

    monkeypatch.setattr(Path, "lstat", lookup)
    with pytest.raises(spelling.FixedInputSpellingError, match="unavailable directory identity"):
        spelling.refuse_misspelled_input(root, selected / "data.json", allow_external=True)


@pytest.mark.skipif(os.name != "posix", reason="Controlled POSIX ordinary directory lookup")
def test_ordinary_root_alias_rechecks_identity_before_transition(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A changed selected directory cannot release a successful external route."""
    root = tmp_path / "repository"
    root.mkdir()
    write_input(root)
    alias = root.with_name("REPOSITORY")
    original = Path.lstat
    calls = 0

    def lookup(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        nonlocal calls
        result = original(root if path == alias else path, *args, **kwargs)
        if path == alias:
            calls += 1
            if calls > 1:
                fields = list(result)
                fields[1] += 1
                return os.stat_result(fields)
        return result

    monkeypatch.setattr(Path, "lstat", lookup)
    with pytest.raises(spelling.FixedInputSpellingError, match="directory identity changed"):
        spelling.refuse_misspelled_input(root, alias / "config/Rules.json", allow_external=True)
    assert calls == 2


def test_ordinary_root_identity_lookup_preserves_safe_cause(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """An identity lookup error retains its cause without exposing private details."""
    root = tmp_path / "repository"
    root.mkdir()
    selected = tmp_path / "external"
    selected.mkdir()
    status = selected.lstat()
    cause = PermissionError(errno.EACCES, "private detail", str(tmp_path / "private-name"))
    original = Path.lstat

    def lookup(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if path == root:
            raise cause
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lookup)
    with pytest.raises(
        spelling.FixedInputSpellingError, match="Cannot inspect input ancestor"
    ) as caught:
        spelling.is_selected_root_directory(root, selected, status)
    assert caught.value.__cause__ is cause
    assert "PermissionError" in str(caught.value)
    assert "private" not in str(caught.value)
    assert str(tmp_path) not in str(caught.value)


@pytest.mark.parametrize("relationship", ["same", "different-inode", "different-device"], ids=str)
def test_ordinary_directory_identity_allows_zero_device_number(
    tmp_path: Path, monkeypatch: Any, relationship: str
) -> None:
    """Device zero remains a valid identity field; it does not conflate distinct inodes."""
    root = tmp_path / "repository"
    root.mkdir()
    selected = tmp_path / "external"
    selected.mkdir()
    original = Path.lstat

    def lookup(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        actual = root if path == selected and relationship != "different-inode" else path
        result = original(actual, *args, **kwargs)
        if path in (root, selected):
            fields = list(result)
            fields[2] = 0
            if path == selected and relationship == "different-device":
                fields[2] = 1
            return os.stat_result(fields)
        return result

    monkeypatch.setattr(Path, "lstat", lookup)
    assert spelling.is_selected_root_directory(root, selected, selected.lstat()) is (
        relationship == "same"
    )
