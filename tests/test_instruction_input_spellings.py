"""Exercise literal instruction-input spelling and safe Git lookup boundaries."""

from __future__ import annotations

import errno
import importlib
import importlib.util
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from tests import instruction_contract_test_support
from tests._pytest_compat import pytest
from tests.instruction_contract_test_support import (
    FULL_SHA,
    REPO_ROOT,
    SCRIPT_PATH,
    SOURCE_REPO,
    _contracts,
    _run_validator,
    _write_common_contract_repo,
    _write_yaml,
)

anchor_validator = instruction_contract_test_support.anchor_validator
rendered_source_core = instruction_contract_test_support.rendered_source_core


def _git_query_reply(output: bytes, *, receive_stdout: Any = None, **kwargs: Any) -> bytes:
    """Deliver fake Git output through the requested capture or streaming interface."""
    if receive_stdout is None:
        return output
    receive_stdout(output)
    return b""


def _native_short_path(path: Path) -> Path:
    """Obtain a real distinct short spelling of an owned ordinary Windows fixture."""
    if sys.platform != "win32":
        raise AssertionError("Native short paths require Windows.")
    import ctypes
    from ctypes import wintypes

    function = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
    function.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    function.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    length = function(str(path), buffer, len(buffer))
    if not length or length >= len(buffer):
        pytest.skip("Fixture filesystem does not provide a bounded Windows short path")
    result = Path(buffer.value)
    if result.name == path.name:
        pytest.skip("Fixture filesystem does not provide a distinct Windows short name")
    assert result.samefile(path)
    return result


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows short-name capability")
@pytest.mark.parametrize(
    "module", ["validate_instruction_contracts", "validate_downstream_adoption"]
)
@pytest.mark.parametrize(
    "option",
    [
        "--contracts",
        "--contracts-schema",
        "--marker",
        "--marker-schema",
        "--manifest",
        "--manifest-schema",
    ],
)
@pytest.mark.parametrize("location", ["external-ancestor", "root", "directory", "leaf"])
def test_native_short_fixed_option_receiving_boundary(
    tmp_path: Path, monkeypatch: Any, capsys: Any, module: str, option: str, location: str
) -> None:
    """External short prefixes work; reached short components refuse before marker presence."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    ancestor = tmp_path / "Ordinary external ancestor"
    root = ancestor / "Ordinary repository root"
    selected = root / "Ordinary input directory/Ordinary input filename.yml"
    selected.parent.mkdir(parents=True)
    selected.write_text("{}\n", encoding="utf-8")
    root = root.resolve()
    relative = selected.relative_to(root).as_posix()
    if location == "external-ancestor":
        requested = _native_short_path(ancestor) / root.name / relative
    elif location == "root":
        requested = _native_short_path(root) / relative
    elif location == "directory":
        requested = Path(_native_short_path(selected.parent).name) / selected.name
    else:
        requested = Path(selected.parent.name) / _native_short_path(selected).name
    marker = selected if option == "--marker" else root / ".template-sync/marker.yml"
    exists = Path.exists

    class PresenceReached(Exception):
        """Record the actual optional-mode boundary after all six input checks."""

    def stop_at_presence(path: Path, *args: Any, **kwargs: Any) -> bool:
        if path == marker:
            raise PresenceReached
        return exists(path, *args, **kwargs)

    def options(value: str) -> list[str]:
        result = ["--repo-root", str(root), option, value]
        return result + (
            ["--mode", "downstream"] if module == "validate_instruction_contracts" else []
        )

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "exists", stop_at_presence)
        with pytest.raises(PresenceReached):
            validator.main(options(relative))
        if location in {"external-ancestor", "root"}:
            with pytest.raises(PresenceReached):
                validator.main(options(str(requested)))
        else:
            with pytest.raises(SystemExit) as raised:
                validator.main(options(requested.as_posix()))
            assert raised.value.code == 1
            error = capsys.readouterr().err
            assert "Incorrect spelling" in error
            assert relative in error
            assert "Correct the input option or declaration" in error


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows short-name capability")
def test_native_short_external_prefix_keeps_raw_suffix(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any
) -> None:
    """Stop canonicalization at the root and preserve absence and wrong suffix spelling."""
    root = tmp_path / "Ordinary repository root"
    selected = root / "Ordinary input directory/input.yml"
    selected.parent.mkdir(parents=True)
    selected.write_text("fixture\n", encoding="utf-8")
    root = root.resolve()
    short_root = _native_short_path(root)
    core = rendered_source_core
    resolve = Path.resolve

    def external_only(path: Path, *args: Any, **kwargs: Any) -> Path:
        assert not path.is_relative_to(root), "Reached repository suffix was resolved"
        assert path != short_root / selected.parent.name, "Raw suffix was resolved through alias"
        return resolve(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "resolve", external_only)
        assert (
            core.instruction_input_lookup_path(root, str(short_root / "Missing/input.yml"))
            == "Missing/input.yml"
        )
        assert (
            core.instruction_input_lookup_path(
                root, str(short_root / "Ordinary input directory/Input.yml")
            )
            == "Ordinary input directory/Input.yml"
        )
    core.refuse_misspelled_inputs(root, (str(short_root / "Missing/input.yml"),))
    with pytest.raises(core.InstructionContractValidationError, match="Incorrect spelling"):
        core.refuse_misspelled_inputs(
            root, (str(short_root / "Ordinary input directory/Input.yml"),)
        )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows external-prefix resolution")
@pytest.mark.parametrize(
    "module", ["validate_instruction_contracts", "validate_downstream_adoption"]
)
@pytest.mark.parametrize("stage", ["initial-anchor", "restarted-anchor", "ordinary-prefix"])
@pytest.mark.parametrize("reason", ["denied", None])
def test_external_prefix_resolve_failure_stops_receiving_presence(
    tmp_path: Path, monkeypatch: Any, capsys: Any, module: str, stage: str, reason: str | None
) -> None:
    """Each new strict-resolution boundary reports safe failures before suffix or mode use."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    prefix = tmp_path / "ordinary-external-prefix"
    root = prefix / "repository"
    root.mkdir(parents=True)
    root = root.resolve()
    marker = root / "marker.yml"
    requested = marker
    if stage == "restarted-anchor":
        alias = tmp_path / "external-link"
        _input_directory_link(alias, root)
        requested = alias / marker.name
    options = ["--repo-root", str(root), "--marker", str(requested)]
    if module == "validate_instruction_contracts":
        options += ["--mode", "downstream"]
    exists, resolve, lstat = Path.exists, Path.resolve, Path.lstat

    class PresenceReached(Exception):
        """Identify successful arrival at the receiving CLI's optional-mode decision."""

    def presence(path: Path, *args: Any, **kwargs: Any) -> bool:
        if path == marker:
            raise PresenceReached
        return exists(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "exists", presence)
        with pytest.raises(PresenceReached):
            validator.main(options)
    capsys.readouterr()
    anchor_calls = 0
    inspected: set[Path] = set()
    failed: list[Path] = []

    def inspect_external(path: Path, *args: Any, **kwargs: Any) -> Any:
        assert not path.is_relative_to(root), "Failed prefix resolution reached suffix metadata"
        inspected.add(path)
        return lstat(path, *args, **kwargs)

    def fail_resolve(path: Path, *args: Any, **kwargs: Any) -> Path:
        nonlocal anchor_calls
        if kwargs.get("strict"):
            assert not path.is_relative_to(root), "Strict resolution reached the raw suffix"
            if path == Path(root.anchor):
                anchor_calls += 1
            selected = (
                (stage == "initial-anchor" and path == Path(root.anchor) and anchor_calls == 1)
                or (stage == "restarted-anchor" and path == Path(root.anchor) and anchor_calls == 2)
                or (stage == "ordinary-prefix" and path == prefix)
            )
            if selected:
                if stage == "ordinary-prefix":
                    assert (
                        path in inspected
                    ), "Ordinary prefix resolved before its no-follow inspection"
                failed.append(path)
                if reason is not None:
                    raise PermissionError(errno.EACCES, reason, str(tmp_path / "private-canary"))
                raise OSError(errno.EIO, None, str(tmp_path / "private-canary"))
        return resolve(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "exists", presence)
        scoped.setattr(Path, "lstat", inspect_external)
        scoped.setattr(Path, "resolve", fail_resolve)
        with pytest.raises(SystemExit) as raised:
            validator.main(options)
    assert raised.value.code == 1
    assert len(failed) == 1
    error = capsys.readouterr().err
    summary = "PermissionError: denied" if reason is not None else "OSError: I/O error"
    assert f"Cannot inspect input ancestor: {summary}." in error
    assert str(tmp_path) not in error
    assert "private-canary" not in error


@pytest.mark.skipif(sys.platform != "win32", reason="Windows external-prefix replacement")
@pytest.mark.parametrize(
    "module", ["validate_instruction_contracts", "validate_downstream_adoption"]
)
def test_external_prefix_replacement_preserves_receiving_suffix_guard(
    tmp_path: Path, monkeypatch: Any, capsys: Any, module: str
) -> None:
    """A deterministic external replacement cannot erase a reached wrong-case suffix."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    root = tmp_path / "repository"
    root.mkdir()
    root = root.resolve()
    marker = root / "marker.yml"
    marker.write_text("{}\n", encoding="utf-8")
    prefix = tmp_path / "external-prefix"
    prefix.mkdir()
    capability = tmp_path / "link-capability"
    _input_directory_link(capability, root)
    capability.unlink()
    exists, resolve, lstat = Path.exists, Path.resolve, Path.lstat
    inspected = False
    replaced = False

    class PresenceReached(Exception):
        """Prove the canonical positive reaches optional-marker presence."""

    def presence(path: Path, *args: Any, **kwargs: Any) -> bool:
        if path == marker:
            raise PresenceReached
        return exists(path, *args, **kwargs)

    def options(value: str) -> list[str]:
        result = ["--repo-root", str(root), "--marker", value]
        return result + (
            ["--mode", "downstream"] if module == "validate_instruction_contracts" else []
        )

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "exists", presence)
        with pytest.raises(PresenceReached):
            validator.main(options(str(marker)))
    capsys.readouterr()

    def inspected_prefix(path: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal inspected
        status = lstat(path, *args, **kwargs)
        if path == prefix:
            assert stat.S_ISDIR(status.st_mode)
            inspected = True
        return status

    def replace_prefix(path: Path, *args: Any, **kwargs: Any) -> Path:
        nonlocal replaced
        if kwargs.get("strict"):
            assert path not in {
                prefix / "Marker.yml",
                root / "Marker.yml",
            }, "Replacement resolved the reached raw suffix"
            if path == prefix and not replaced:
                assert inspected
                prefix.rename(tmp_path / "retained-external-directory")
                prefix.symlink_to(root, target_is_directory=True)
                replaced = True
        return resolve(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "exists", presence)
        scoped.setattr(Path, "lstat", inspected_prefix)
        scoped.setattr(Path, "resolve", replace_prefix)
        with pytest.raises(SystemExit) as raised:
            validator.main(options(str(prefix / "Marker.yml")))
    assert raised.value.code == 1
    assert replaced
    error = capsys.readouterr().err
    assert "Incorrect spelling for 'Marker.yml': found 'marker.yml'." in error
    assert marker.read_text(encoding="utf-8") == "{}\n"


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows short-name capability")
@pytest.mark.parametrize(
    "fault", ["zero-identity", "changed-identity", "lookup-failure", "link-replacement"]
)
def test_native_short_input_identity_failure_is_safe(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, fault: str
) -> None:
    """Inconclusive native alias metadata fails explicitly without any input use."""
    core = rendered_source_core
    selected = tmp_path / "Ordinary long input filename.yml"
    selected.write_text("private fixture\n", encoding="utf-8")
    short = tmp_path / _native_short_path(selected).name
    core.refuse_misspelled_inputs(tmp_path, (selected.name, "absent.yml"))
    lstat = Path.lstat
    calls = 0
    link_status = None
    if fault == "link-replacement":
        link = tmp_path / "native-replacement-link"
        try:
            link.symlink_to(selected)
        except OSError as error:
            pytest.skip(f"Native file symlink creation unavailable: {type(error).__name__}")
        link_status = link.lstat()
        assert stat.S_ISLNK(link_status.st_mode)

    def injected(path: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        status = lstat(path, *args, **kwargs)
        if path == short:
            calls += 1
            if fault == "lookup-failure":
                raise PermissionError(errno.EACCES, "denied", str(tmp_path / "private-canary"))
            if fault == "link-replacement" and calls > 1:
                assert link_status is not None
                return link_status
            if fault == "zero-identity" or calls > 1:
                return SimpleNamespace(st_mode=status.st_mode, st_dev=status.st_dev, st_ino=0)
        return status

    open_file, is_file = Path.open, Path.is_file

    def no_use(method: Any) -> Any:
        def checked(path: Path, *args: Any, **kwargs: Any) -> Any:
            assert path not in {selected, short}, "Inconclusive input reached presence or opening"
            return method(path, *args, **kwargs)

        return checked

    monkeypatch.setattr(Path, "lstat", injected)
    monkeypatch.setattr(Path, "open", no_use(open_file))
    monkeypatch.setattr(Path, "is_file", no_use(is_file))
    with pytest.raises(core.InstructionContractValidationError) as raised:
        core.refuse_misspelled_inputs(tmp_path, (short.name,))
    assert calls >= (2 if fault in {"changed-identity", "link-replacement"} else 1)
    message = str(raised.value)
    if fault == "lookup-failure":
        assert message == "Cannot inspect input directory .: PermissionError: denied."
    else:
        assert (
            message
            == "Cannot determine input spelling in .: ambiguous or unavailable file identity."
        )
    assert str(tmp_path) not in message
    assert "private-canary" not in message


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows short-name capability")
def test_native_short_hardlink_ambiguity_keeps_exact_priority(
    tmp_path: Path, rendered_source_core: Any
) -> None:
    """Distinct listed hard links make alias mapping ambiguous; both exact names remain usable."""
    selected = tmp_path / "Ordinary long input filename.yml"
    selected.write_text("fixture\n", encoding="utf-8")
    short = _native_short_path(selected).name
    second = tmp_path / "Another ordinary long input filename.yml"
    try:
        second.hardlink_to(selected)
    except OSError as error:
        pytest.skip(f"Fixture hard links unavailable: {type(error).__name__}")
    assert selected.samefile(second)
    assert {selected.name, second.name} == {entry.name for entry in tmp_path.iterdir()}
    core = rendered_source_core
    core.refuse_misspelled_inputs(tmp_path, (selected.name, second.name))
    with pytest.raises(
        core.InstructionContractValidationError, match="ambiguous or unavailable file identity"
    ):
        core.refuse_misspelled_inputs(tmp_path, (short,))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows component spelling normalization")
@pytest.mark.parametrize(
    "module", ["validate_instruction_contracts", "validate_downstream_adoption"]
)
@pytest.mark.parametrize(
    "option",
    [
        "--contracts",
        "--contracts-schema",
        "--marker",
        "--marker-schema",
        "--manifest",
        "--manifest-schema",
    ],
)
@pytest.mark.parametrize("location", ["directory", "leaf"])
@pytest.mark.parametrize("suffix", [".", " "])
def test_transformed_fixed_option_stops_before_presence(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    module: str,
    option: str,
    location: str,
    suffix: str,
) -> None:
    """Both receiving CLIs refuse each transformed fixed slot before marker presence."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    core = importlib.import_module("instruction_contract_core")
    root = tmp_path.resolve()
    selected = root / "custom/input.yml"
    selected.parent.mkdir()
    raw = f"custom{suffix}/input.yml" if location == "directory" else f"custom/input.yml{suffix}"
    options = ["--repo-root", str(root), option, raw]
    if module == "validate_instruction_contracts":
        options += ["--mode", "downstream"]
    marker = selected if option == "--marker" else root / ".template-sync/marker.yml"
    original_exists = Path.exists

    class PresenceReached(Exception):
        """Mark successful passage through the spelling guard."""

    def stop_at_presence(path: Path, *args: Any, **kwargs: Any) -> bool:
        if path == marker:
            raise PresenceReached
        return original_exists(path, *args, **kwargs)

    core.refuse_misspelled_inputs(root, (raw,))
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "exists", stop_at_presence)
        selected.write_text("{}\n", encoding="utf-8")
        exact_options = ["--repo-root", str(root), option, "custom/input.yml"]
        if module == "validate_instruction_contracts":
            exact_options += ["--mode", "downstream"]
        with pytest.raises(PresenceReached):
            validator.main(exact_options)
        with pytest.raises(SystemExit) as raised:
            validator.main(options)
    assert raised.value.code == 1
    error = capsys.readouterr().err
    assert "Incorrect spelling" in error
    assert "Correct the input option or declaration to use the observed spelling" in error
    assert "rename" not in error


@pytest.mark.skipif(sys.platform != "win32", reason="Windows component spelling normalization")
@pytest.mark.parametrize("location", ["directory", "leaf"])
@pytest.mark.parametrize("suffix", [".", " "])
def test_transformed_fixed_input_index_and_association(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, location: str, suffix: str
) -> None:
    """A normalized key preserves each raw spelling for directory and own-index observations."""
    core = rendered_source_core
    root = tmp_path.resolve()
    (root / "custom").mkdir()
    selected = root / "custom/input.yml"
    raw = f"custom{suffix}/input.yml" if location == "directory" else f"custom/input.yml{suffix}"
    assert core.instruction_input_lookup_path(root, raw) == "custom/input.yml"
    core.refuse_misspelled_inputs(root, ("custom/input.yml", raw))
    selected.write_text("{}\n", encoding="utf-8")
    core.refuse_misspelled_inputs(root, ("custom/input.yml",))
    for requested in (raw, raw.replace("custom", "Custom", 1)):
        for requests in [("custom/input.yml", requested), (requested, "custom/input.yml")]:
            with pytest.raises(
                core.InstructionContractValidationError, match="Incorrect spelling"
            ) as raised:
                core.refuse_misspelled_inputs(root, (item for item in requests))
            assert "Correct the input option or declaration" in str(raised.value)
            assert "rename" not in str(raised.value)
    selected.unlink()
    with monkeypatch.context() as scoped:
        scoped.setattr(core, "own_worktree_git_prefix", lambda selected_root: [])
        scoped.setattr(
            core,
            "run_bounded_git",
            lambda selected_root, args, **kwargs: _git_query_reply(b"custom/input.yml\0", **kwargs),
        )
        with pytest.raises(core.InstructionContractValidationError, match="Incorrect spelling"):
            core.refuse_misspelled_inputs(root, (raw,))
        core.refuse_misspelled_inputs(root, ("custom/input.yml",))
    core.refuse_misspelled_inputs(root, iter(()))
    core.refuse_misspelled_inputs(root, (".", "custom/input.yml"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows component spelling normalization")
@pytest.mark.parametrize(
    "module", ["validate_instruction_contracts", "validate_downstream_adoption"]
)
@pytest.mark.parametrize("suffix", [".", " "])
def test_transformed_absent_marker_skips_and_indexed_marker_refuses(
    tmp_path: Path, monkeypatch: Any, capsys: Any, module: str, suffix: str
) -> None:
    """Missing transformed marker skips; an indexed canonical marker refuses first."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    core = importlib.import_module("instruction_contract_core")
    raw = ".template-sync/marker.yml" + suffix
    options = ["--repo-root", str(tmp_path), "--marker", raw]
    if module == "validate_instruction_contracts":
        options += ["--mode", "downstream"]
    assert validator.main(options) == 0
    assert "No marker found" in capsys.readouterr().out
    with monkeypatch.context() as scoped:
        scoped.setattr(core, "own_worktree_git_prefix", lambda root: [])
        scoped.setattr(
            core,
            "run_bounded_git",
            lambda root, args, **kwargs: _git_query_reply(b".template-sync/marker.yml\0", **kwargs),
        )
        with pytest.raises(SystemExit) as raised:
            validator.main(options)
    assert raised.value.code == 1
    assert "Incorrect spelling" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="Windows component spelling normalization")
def test_transformed_external_alias_keeps_expected_suffix(
    tmp_path: Path, rendered_source_core: Any
) -> None:
    """Absolute root aliases retain the requested suffix before component normalization."""
    root = tmp_path / "repository"
    (root / "custom").mkdir(parents=True)
    (root / "custom/input.yml").write_text("{}\n", encoding="utf-8")
    alias = tmp_path / "alias"
    _input_directory_link(alias, root)
    core = rendered_source_core
    core.refuse_misspelled_inputs(root, (str(alias / "custom/input.yml"),))
    with pytest.raises(core.InstructionContractValidationError, match="Incorrect spelling"):
        core.refuse_misspelled_inputs(root, (str(alias / "custom./input.yml "),))


def _input_directory_link(link: Path, target: Path | str) -> None:
    """Create a native directory link or skip when the fixture cannot do so."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Directory symlink creation unavailable: {type(error).__name__}")


@pytest.mark.parametrize(
    "script,options",
    [
        ("validate_instruction_contracts.py", ["--mode", "downstream"]),
        ("validate_downstream_adoption.py", []),
    ],
)
def test_external_alias_receiving_command_line(
    tmp_path: Path, script: str, options: list[str]
) -> None:
    """Both validators accept an absent marker through an external root alias."""
    root = tmp_path / "repository"
    root.mkdir()
    alias = tmp_path / "alias"
    _input_directory_link(alias, root)
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH.parent / script),
            "--repo-root",
            str(root),
            "--marker",
            str(alias / "missing/marker.yml"),
            *options,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No marker found at missing/marker.yml" in result.stdout
    assert not result.stderr


def test_external_input_ancestor_aliases_preserve_suffix(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any
) -> None:
    """External aliases resolve to the trusted root without inspecting its suffix."""
    core = rendered_source_core
    root = tmp_path / "repository"
    (root / "subdir").mkdir(parents=True)
    root = root.resolve()
    (root / "subdir/input.yml").write_text("{}\n", encoding="utf-8")
    _input_directory_link(tmp_path / "root-alias", root)
    _input_directory_link(tmp_path / "sub-alias", root / "subdir")
    _input_directory_link(tmp_path / "chain", tmp_path / "root-alias")
    (tmp_path / "links").mkdir()
    _input_directory_link(tmp_path / "links/relative", "../repository")
    _input_directory_link(root / "internal", root / "subdir")
    original_lstat = Path.lstat
    original_resolve = Path.resolve

    def external_only(path: Path, *args: Any, **kwargs: Any) -> Any:
        assert not path.is_relative_to(root), "Lookup inspected a repository input."
        return original_lstat(path, *args, **kwargs)

    def resolve_external_only(path: Path, *args: Any, **kwargs: Any) -> Path:
        assert not path.is_relative_to(root), "Lookup resolved a reached repository suffix."
        return original_resolve(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "lstat", external_only)
        scoped.setattr(Path, "resolve", resolve_external_only)
        for alias, expected in [
            ("root-alias/subdir/input.yml", "subdir/input.yml"),
            ("sub-alias/input.yml", "subdir/input.yml"),
            ("chain/missing/input.yml", "missing/input.yml"),
            ("links/relative/subdir/input.yml", "subdir/input.yml"),
            ("root-alias/internal/input.yml", "internal/input.yml"),
        ]:
            assert core.instruction_input_lookup_path(root, str(tmp_path / alias)) == expected
    core.refuse_misspelled_inputs(root, (str(tmp_path / "chain/missing/input.yml"),))
    with pytest.raises(
        core.InstructionContractValidationError, match="Incorrect spelling.*input.yml"
    ):
        core.refuse_misspelled_inputs(root, (str(tmp_path / "chain/subdir/Input.yml"),))
    with pytest.raises(
        core.InstructionContractValidationError, match="Symlinked validator input: internal"
    ):
        core.refuse_misspelled_inputs(root, (str(tmp_path / "root-alias/internal/input.yml"),))


def test_external_input_alias_boundaries_and_failures(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any
) -> None:
    """Traversal, cycles, failed ancestor reads and excessive link chains fail closed."""
    core = rendered_source_core
    root = tmp_path / "repository"
    root.mkdir()
    root = root.resolve()
    alias = tmp_path / "alias"
    _input_directory_link(alias, root)
    original_readlink = Path.readlink
    with monkeypatch.context() as scoped:
        scoped.setattr(
            Path, "lstat", lambda *args, **kwargs: pytest.fail("Preflight used metadata")
        )
        with pytest.raises(core.InstructionContractValidationError, match="escapes the repository"):
            core.instruction_input_lookup_path(root, "../outside.yml")
        with pytest.raises(core.InstructionContractValidationError, match="parent traversal"):
            core.instruction_input_lookup_path(root, "subdir/../input.yml")
    for target, message in [
        (root / "internal" / "..", "parent traversal"),
        (alias, "contain a cycle"),
    ]:
        with monkeypatch.context() as scoped:
            scoped.setattr(
                Path,
                "readlink",
                lambda path, target=target: target if path == alias else original_readlink(path),
            )
            with pytest.raises(core.InstructionContractValidationError, match=message):
                core.instruction_input_lookup_path(root, str(alias / "input.yml"))
    with pytest.raises(core.InstructionContractValidationError, match="parent traversal"):
        core.instruction_input_lookup_path(root, str(root / "subdir/../input.yml"))
    original_lstat = Path.lstat
    with monkeypatch.context() as scoped:

        def failed(path: Path, *args: Any, **kwargs: Any) -> Any:
            if path == alias:
                raise PermissionError(errno.EACCES, "denied", str(tmp_path / "private"))
            return original_lstat(path, *args, **kwargs)

        scoped.setattr(Path, "lstat", failed)
        with pytest.raises(core.InstructionContractValidationError) as raised:
            core.instruction_input_lookup_path(root, str(alias / "input.yml"))
        assert str(raised.value) == "Cannot inspect input ancestor: PermissionError: denied."
    with monkeypatch.context() as scoped:

        def failed_readlink(path: Path) -> Path:
            if path == alias:
                raise OSError(errno.EIO, None, str(tmp_path / "private"))
            return original_readlink(path)

        scoped.setattr(Path, "readlink", failed_readlink)
        with pytest.raises(core.InstructionContractValidationError) as raised:
            core.instruction_input_lookup_path(root, str(alias / "input.yml"))
        assert str(raised.value) == "Cannot inspect input ancestor: OSError: I/O error."
    (tmp_path / "file").write_text("", encoding="utf-8")
    with pytest.raises(core.InstructionContractValidationError, match="not a directory"):
        core.instruction_input_lookup_path(root, str(tmp_path / "file/input.yml"))
    with pytest.raises(
        core.InstructionContractValidationError, match="Cannot inspect input ancestor"
    ):
        core.instruction_input_lookup_path(root, str(tmp_path / "missing/input.yml"))
    with monkeypatch.context() as scoped:

        def chain_status(path: Path, *args: Any, **kwargs: Any) -> Any:
            if path.parent == tmp_path and path.name.startswith("hop"):
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            return original_lstat(path, *args, **kwargs)

        def chain_target(path: Path) -> Path:
            if path.parent == tmp_path and path.name.startswith("hop"):
                return tmp_path / f"hop{int(path.name[3:]) + 1}"
            return original_readlink(path)

        scoped.setattr(Path, "lstat", chain_status)
        scoped.setattr(Path, "readlink", chain_target)
        with pytest.raises(core.InstructionContractValidationError, match="link limit"):
            core.instruction_input_lookup_path(root, str(tmp_path / "hop0/input.yml"))


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows junction control")
def test_external_input_native_junction(tmp_path: Path, rendered_source_core: Any) -> None:
    """Expand a native junction to the repository without following an internal junction."""
    root = tmp_path / "repository"
    root.mkdir()
    alias = tmp_path / "alias"
    internal = root / "internal"
    for link in (alias, internal):
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(root)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert created.returncode == 0, created.stderr
        assert link.is_junction()
    core = rendered_source_core
    assert core.instruction_input_lookup_path(root, str(alias / "missing.yml")) == "missing.yml"
    with pytest.raises(
        core.InstructionContractValidationError, match="Symlinked validator input: internal"
    ):
        core.refuse_misspelled_inputs(root, (str(alias / "internal/missing.yml"),))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path namespace controls")
def test_external_input_windows_anchor_preflight(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any
) -> None:
    """Reject ambiguous anchors and decode supported link namespaces lexically."""
    core = rendered_source_core
    with monkeypatch.context() as scoped:
        scoped.setattr(
            Path, "lstat", lambda *args, **kwargs: pytest.fail("Preflight used metadata")
        )
        for path in [r"C:input.yml", r"\input.yml", r"\\.\C:\input.yml", r"\\?\GLOBALROOT\x"]:
            with pytest.raises(core.InstructionContractValidationError):
                core.instruction_input_lookup_path(tmp_path, path)
    assert (
        str(core.instruction_ordinary_link_target(Path(r"\\?\C:\root\input.yml")))
        == r"C:\root\input.yml"
    )
    assert (
        str(core.instruction_ordinary_link_target(Path(r"\\?\UNC\server\share\root")))
        == r"\\server\share\root"
    )


def test_fixed_input_checks_own_index_before_current_directory(
    tmp_path: Path, rendered_source_core: Any
) -> None:
    """A case-only rename outside Git does not change the spelling stored in its index."""
    expected = "fixture.yml"
    observed = "Fixture.yml"
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    source = tmp_path / observed
    source.write_text("{}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "--", observed], check=True)
    intermediate = tmp_path / "temporary-test-path"
    source.rename(intermediate).rename(tmp_path / expected)
    core = rendered_source_core
    with pytest.raises(
        core.InstructionContractValidationError, match="Incorrect spelling.*Fixture.yml"
    ) as raised:
        core.refuse_misspelled_inputs(tmp_path, (expected,))
    assert "git mv through an unused temporary path" in str(raised.value)
    assert "Correct the input option" not in str(raised.value)
    (tmp_path / expected).rename(intermediate).rename(source)
    subprocess.run(
        ["git", "-C", str(tmp_path), "mv", "--", observed, intermediate.name], check=True
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "mv", "--", intermediate.name, expected], check=True
    )
    core.refuse_misspelled_inputs(tmp_path, (expected,))


def _owned_fixture_git(root: Path, *arguments: str, input_text: str | None = None) -> str:
    """Run Git in one disposable fixture with no ambient Git configuration channels."""
    environment = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT") if name in os.environ}
    environment.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        input=input_text,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize("observed,requested", [("Ä.yml", "ä.yml"), ("K.yml", "K.yml")])
def test_unicode_own_index_inventory_preserves_literal_first_lookup(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, observed: str, requested: str
) -> None:
    """Index-only Unicode folds come from the same selected repository after its literal query."""
    core = rendered_source_core
    root = tmp_path / "selected"
    root.mkdir()
    _owned_fixture_git(root, "init", "--template=")
    for name in ("Exact.yml", observed):
        (root / name).write_text("fixture\n", encoding="utf-8")
    (root / "untracked.yml").write_text("untracked\n", encoding="utf-8")
    _owned_fixture_git(root, "add", "--", "Exact.yml", observed)
    core.refuse_misspelled_inputs(root, ("Exact.yml", "untracked.yml", "absent.yml"))
    (root / observed).unlink()
    prefix = core.own_worktree_git_prefix(root)
    assert prefix is not None
    run = core.run_bounded_git
    queries: list[list[str]] = []

    def selected_query(selected_root: Path, arguments: list[str], **kwargs: Any) -> bytes:
        assert selected_root == root.resolve()
        if "ls-files" in arguments:
            queries.append(arguments)
        return cast(bytes, run(selected_root, arguments, **kwargs))

    monkeypatch.setattr(core, "run_bounded_git", selected_query)
    assert core.instruction_file_spellings(root, (requested,)) == {requested: {observed}}
    assert queries[0] == [
        *prefix,
        "ls-files",
        "-z",
        "--cached",
        "--",
        f":(icase,literal){requested}",
    ]
    assert queries[1] in (
        [*prefix, "ls-files", "-z", "--cached"],
        [*prefix, "ls-files", "-z", "--cached", "--"],
    )
    assert len(queries) == 2
    with pytest.raises(core.InstructionContractValidationError, match="Incorrect spelling"):
        core.refuse_misspelled_inputs(root, (requested,))


@pytest.mark.parametrize(
    "chunks",
    [
        (b"unrelated.yml",),
        (b"\0",),
        (b"unrelated.yml\0", b"\0"),
        (b"\xc3",),
        (b"unrelated.yml\0", b"\xc3"),
        (b"\xc3", b"\0", b"unterminated"),
        (b"\xff\0", b"\0"),
        (b"x" * 4096, b"\xc3"),
        (b"x" * 4096, b"\0", b"\xc3"),
        (b"x" * 4096,),
    ],
)
def test_supplemental_index_failure_stops_before_directory_or_presence(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, chunks: tuple[bytes, ...]
) -> None:
    """Malformed supplemental records cannot silently become absence or reach input use."""
    core = rendered_source_core
    prefix = ["--no-optional-locks"]
    monkeypatch.setattr(core, "own_worktree_git_prefix", lambda root: prefix)
    queries: list[list[str]] = []

    def query(root: Path, arguments: list[str], *, receive_stdout: Any = None) -> bytes:
        assert root == tmp_path.resolve()
        queries.append(arguments)
        if len(queries) == 1:
            assert receive_stdout is None
            assert arguments == [
                *prefix,
                "ls-files",
                "-z",
                "--cached",
                "--",
                ":(icase,literal)input.yml",
            ]
            return b""
        assert arguments in (
            [*prefix, "ls-files", "-z", "--cached"],
            [*prefix, "ls-files", "-z", "--cached", "--"],
        )
        assert callable(receive_stdout)
        for chunk in chunks:
            receive_stdout(chunk)
        return b""

    def no_use(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Malformed supplemental index reached directory lookup or input presence")

    monkeypatch.setattr(core, "run_bounded_git", query)
    monkeypatch.setattr(core, "directory_input_spellings", no_use)
    monkeypatch.setattr(Path, "exists", no_use)
    monkeypatch.setattr(Path, "is_file", no_use)
    with pytest.raises(core.InstructionContractValidationError) as raised:
        core.instruction_file_spellings(tmp_path, ("input.yml",))
    assert len(queries) == 2
    assert "Git" in str(raised.value)
    assert str(tmp_path) not in str(raised.value)


@pytest.mark.parametrize("output", [b"\xff.yml\0", b"\xed\xb3\xbf.yml\0", b"\xc3\0"])
def test_literal_index_invalid_utf8_stops_before_supplement_or_presence(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, output: bytes
) -> None:
    """Lossless supplemental decoding does not relax the bounded literal query."""
    core = rendered_source_core
    monkeypatch.setattr(core, "own_worktree_git_prefix", lambda root: [])
    queries: list[list[str]] = []

    def query(root: Path, arguments: list[str], *, receive_stdout: Any = None) -> bytes:
        assert root == tmp_path.resolve()
        assert receive_stdout is None, "Invalid literal UTF-8 reached supplemental query"
        queries.append(arguments)
        assert arguments == ["ls-files", "-z", "--cached", "--", ":(icase,literal)input.yml"]
        return output

    def no_use(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Invalid literal UTF-8 reached directory lookup or presence")

    monkeypatch.setattr(core, "run_bounded_git", query)
    monkeypatch.setattr(core, "directory_input_spellings", no_use)
    monkeypatch.setattr(Path, "exists", no_use)
    monkeypatch.setattr(Path, "is_file", no_use)
    with pytest.raises(
        core.InstructionContractValidationError,
        match="^Git index spelling lookup output is not valid UTF-8\\.$",
    ):
        core.instruction_file_spellings(tmp_path, ("input.yml",))
    assert len(queries) == 1


@pytest.mark.parametrize(
    "raw_name", [b"\xff.yml", b"\xed\xb3\xbf.yml", b"\xef\xbf\xbd.yml", b"\xc3"]
)
@pytest.mark.parametrize("long_unrelated", [False, True])
def test_supplemental_raw_bytes_preserve_untracked_and_absent_inputs(
    tmp_path: Path,
    rendered_source_core: Any,
    monkeypatch: Any,
    raw_name: bytes,
    long_unrelated: bool,
) -> None:
    """Unrelated byte names preserve a correctly spelled file and genuine optional absence."""
    core = rendered_source_core
    untracked = tmp_path / "input.yml"
    untracked.write_bytes(b"preserved content\n")
    monkeypatch.setattr(core, "own_worktree_git_prefix", lambda root: [])
    queries: list[bool] = []

    def query(root: Path, arguments: list[str], *, receive_stdout: Any = None) -> bytes:
        assert root == tmp_path.resolve()
        queries.append(receive_stdout is not None)
        if receive_stdout is None:
            assert arguments[-2:] == [":(icase,literal)input.yml", ":(icase,literal)absent.yml"]
            return b""
        assert arguments == ["ls-files", "-z", "--cached", "--"]
        if long_unrelated:
            for _ in range(17):
                receive_stdout(b"x" * 65536)
            receive_stdout(b"\xff\0")
        for byte in raw_name + b"\0":
            receive_stdout(bytes([byte]))
        return b""

    directory = core.directory_input_spellings
    fallbacks: list[str] = []

    def fallback(root: Path, relative: str) -> set[str]:
        fallbacks.append(relative)
        return cast(set[str], directory(root, relative))

    monkeypatch.setattr(core, "run_bounded_git", query)
    monkeypatch.setattr(core, "directory_input_spellings", fallback)
    core.refuse_misspelled_inputs(tmp_path, ("input.yml", "absent.yml"))
    assert queries == [False, True]
    assert fallbacks == ["input.yml", "absent.yml"]
    assert untracked.read_bytes() == b"preserved content\n"


def test_supplemental_raw_byte_keys_preserve_distinct_identities(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any
) -> None:
    """Raw FF, surrogate UTF-8, replacement scalar and incomplete bytes remain distinct keys."""
    core = rendered_source_core
    requests = ("a\udcff.yml", "a\udced\udcb3\udcbf.yml", "a\ufffd.yml", "a\udcc3.yml")
    observed = ("A\udcff.yml", "A\udced\udcb3\udcbf.yml", "A\ufffd.yml", "A\udcc3.yml")
    payload = b"A\xff.yml\0A\xed\xb3\xbf.yml\0A\xef\xbf\xbd.yml\0A\xc3.yml\0"
    monkeypatch.setattr(core, "own_worktree_git_prefix", lambda root: [])
    queries: list[bool] = []

    def query(root: Path, arguments: list[str], *, receive_stdout: Any = None) -> bytes:
        assert root == tmp_path.resolve()
        queries.append(receive_stdout is not None)
        if receive_stdout is None:
            assert arguments[-4:] == [f":(icase,literal){name}" for name in requests]
            return b""
        assert arguments == ["ls-files", "-z", "--cached", "--"]
        for byte in payload:
            receive_stdout(bytes([byte]))
        return b""

    def no_use(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Known opaque-key mismatch reached directory lookup or presence")

    monkeypatch.setattr(core, "run_bounded_git", query)
    monkeypatch.setattr(core, "directory_input_spellings", no_use)
    monkeypatch.setattr(Path, "exists", no_use)
    monkeypatch.setattr(Path, "is_file", no_use)
    assert core.instruction_file_spellings(tmp_path, iter(requests)) == {
        requested: {spelling} for requested, spelling in zip(requests, observed, strict=True)
    }
    assert queries == [False, True]


@pytest.mark.parametrize("tail", [b"\xc3", b"\xe2\x82", b"\xf0\x90\x80"])
@pytest.mark.parametrize("completed_record", [False, True])
@pytest.mark.parametrize("terminated", [False, True])
def test_supplemental_final_decoder_tail_requires_nul(
    tmp_path: Path,
    rendered_source_core: Any,
    monkeypatch: Any,
    tail: bytes,
    completed_record: bool,
    terminated: bool,
) -> None:
    """Pending decoder bytes are a real record at EOF, including after a completed record."""
    core = rendered_source_core
    monkeypatch.setattr(core, "own_worktree_git_prefix", lambda root: [])

    def query(root: Path, arguments: list[str], *, receive_stdout: Any = None) -> bytes:
        assert root == tmp_path.resolve()
        if receive_stdout is None:
            assert arguments[-1] == ":(icase,literal)absent.yml"
            return b""
        assert arguments == ["ls-files", "-z", "--cached", "--"]
        if completed_record:
            receive_stdout(b"unrelated.yml\0")
        for byte in tail:
            receive_stdout(bytes([byte]))
        if terminated:
            receive_stdout(b"\0")
        return b""

    fallbacks: list[str] = []

    def fallback(root: Path, relative: str) -> set[str]:
        assert terminated, "Unterminated final decoder tail reached directory lookup"
        fallbacks.append(relative)
        return set()

    def no_presence(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Final decoder tail reached input presence")

    monkeypatch.setattr(core, "run_bounded_git", query)
    monkeypatch.setattr(core, "directory_input_spellings", fallback)
    monkeypatch.setattr(Path, "exists", no_presence)
    monkeypatch.setattr(Path, "is_file", no_presence)
    if terminated:
        assert core.instruction_file_spellings(tmp_path, ("absent.yml",)) == {"absent.yml": set()}
        assert fallbacks == ["absent.yml"]
    else:
        with pytest.raises(
            core.InstructionContractValidationError,
            match="^Git index spelling lookup returned malformed output\\.$",
        ):
            core.instruction_file_spellings(tmp_path, ("absent.yml",))
        assert not fallbacks


def test_full_own_index_stream_preserves_large_untracked_and_absent_inputs(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any
) -> None:
    """A real large index preserves untracked/absent inputs and finds late Unicode mismatches."""
    core = rendered_source_core
    _owned_fixture_git(tmp_path, "init", "--template=")
    core.refuse_misspelled_inputs(tmp_path, ("absent.yml",))
    blob = _owned_fixture_git(tmp_path, "hash-object", "-w", "--stdin", input_text="fixture\n")
    names = [f"unrelated-{number:05d}-{'x' * 170}.yml" for number in range(6500)]
    assert sum(len(name.encode("utf-8")) + 1 for name in names) > 1024 * 1024
    names += ["Ä.yml", "K.yml"]
    records = "".join(f"100644 {blob}\t{name}\0" for name in names)
    _owned_fixture_git(tmp_path, "update-index", "--add", "-z", "--index-info", input_text=records)
    assert len(_owned_fixture_git(tmp_path, "ls-files", "--cached").splitlines()) == len(names)
    inventory = _owned_fixture_git(tmp_path, "ls-files", "-z", "--cached").encode("utf-8")
    for observed in ("Ä.yml", "K.yml"):
        assert inventory.index(observed.encode("utf-8") + b"\0") > 1024 * 1024
    assert not list(tmp_path.glob("unrelated-*"))
    untracked = tmp_path / "untracked.yml"
    untracked.write_bytes(b"preserved untracked content\n")
    run = core.run_bounded_git
    queries: list[tuple[list[str], bool]] = []

    def capture(root: Path, arguments: list[str], **kwargs: Any) -> bytes:
        assert root == tmp_path.resolve()
        if "ls-files" in arguments:
            queries.append((arguments, callable(kwargs.get("receive_stdout"))))
        return cast(bytes, run(root, arguments, **kwargs))

    monkeypatch.setattr(core, "run_bounded_git", capture)
    core.refuse_misspelled_inputs(tmp_path, ("untracked.yml", "absent.yml"))
    assert untracked.read_bytes() == b"preserved untracked content\n"
    assert len(queries) == 2
    assert not queries[0][1] and queries[1][1]
    assert queries[0][0][-2:] == [":(icase,literal)untracked.yml", ":(icase,literal)absent.yml"]
    assert queries[1][0][-4:] == ["ls-files", "-z", "--cached", "--"]
    for observed, requested in (("Ä.yml", "ä.yml"), ("K.yml", "K.yml")):
        with pytest.raises(core.InstructionContractValidationError) as raised:
            core.refuse_misspelled_inputs(tmp_path, (requested,))
        assert f"Incorrect spelling for {requested!r}: found {observed!r}." in str(raised.value)


@pytest.mark.parametrize("long_unrelated", [False, True])
def test_supplemental_stream_accepts_split_utf8_after_discarded_record(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, long_unrelated: bool
) -> None:
    """Record discard preserves multibyte decoding and later NUL-delimited matches."""
    core = rendered_source_core
    chunks: tuple[bytes, ...] = ((b"x" * 65536,) * 17 + (b"\0",)) if long_unrelated else ()
    chunks += (b"\xc3", b"\x84.yml", b"\0")
    monkeypatch.setattr(core, "own_worktree_git_prefix", lambda root: [])
    queries: list[bool] = []

    def query(root: Path, arguments: list[str], *, receive_stdout: Any = None) -> bytes:
        assert root == tmp_path.resolve()
        queries.append(receive_stdout is not None)
        if receive_stdout is None:
            assert arguments[-1] == ":(icase,literal)ä.yml"
            return b""
        assert arguments == ["ls-files", "-z", "--cached", "--"]
        for chunk in chunks:
            receive_stdout(chunk)
        return b""

    def no_use(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Known streamed mismatch reached directory lookup or presence")

    monkeypatch.setattr(core, "run_bounded_git", query)
    monkeypatch.setattr(core, "directory_input_spellings", no_use)
    monkeypatch.setattr(Path, "exists", no_use)
    monkeypatch.setattr(Path, "is_file", no_use)
    assert core.instruction_file_spellings(tmp_path, ("ä.yml",)) == {"ä.yml": {"Ä.yml"}}
    assert queries == [False, True]


@pytest.mark.parametrize(
    "expected", ["SS.yml", "Ss.yml", "sS.yml", "ss.yml", "ß.yml", "ẞ.yml", "sſ.yml"]
)
@pytest.mark.parametrize("literal_complete", [False, True])
def test_supplemental_stream_keeps_two_smallest_distinct_witnesses(
    tmp_path: Path,
    rendered_source_core: Any,
    monkeypatch: Any,
    expected: str,
    literal_complete: bool,
) -> None:
    """Shared keys preserve first diagnostics, two distinct supplemental witnesses and all literal results."""
    core = rendered_source_core
    monkeypatch.setattr(core, "own_worktree_git_prefix", lambda root: [])
    observed = ("ẞ.yml", "ß.yml", "ss.yml", "sS.yml", "Ss.yml", "SS.yml", "ẞ.yml", "SS.yml")
    literal_names = {"sS.yml", "ss.yml", "ß.yml"} if literal_complete else set()
    literal = "".join(name + "\0" for name in sorted(literal_names)).encode("utf-8")

    def query(root: Path, arguments: list[str], *, receive_stdout: Any = None) -> bytes:
        assert root == tmp_path.resolve()
        if receive_stdout is None:
            assert ":(icase,literal)" in arguments[-1]
            return literal
        assert arguments == ["ls-files", "-z", "--cached", "--"]
        for name in observed:
            payload = (name + "\0").encode("utf-8")
            receive_stdout(payload[:1])
            receive_stdout(payload[1:])
        return b""

    def no_directory(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Known shared-key mismatches reached directory fallback")

    monkeypatch.setattr(core, "run_bounded_git", query)
    monkeypatch.setattr(core, "directory_input_spellings", no_directory)
    witnesses = {"SS.yml", "Ss.yml"} | literal_names
    requests = (expected, "sſ.yml")
    assert core.instruction_file_spellings(tmp_path, iter(requests)) == {
        name: witnesses for name in requests
    }
    with pytest.raises(core.InstructionContractValidationError) as raised:
        core.refuse_misspelled_inputs(tmp_path, (expected,))
    first_mismatch = "Ss.yml" if expected == "SS.yml" else "SS.yml"
    assert f"Incorrect spelling for {expected!r}: found {first_mismatch!r}." in str(raised.value)


@pytest.mark.parametrize(
    "module", ["validate_instruction_contracts", "validate_downstream_adoption"]
)
@pytest.mark.parametrize(
    "option",
    [
        "--contracts",
        "--contracts-schema",
        "--marker",
        "--marker-schema",
        "--manifest",
        "--manifest-schema",
    ],
)
def test_labeled_relative_escape_stops_receiving_mode_and_lookup(
    tmp_path: Path, monkeypatch: Any, capsys: Any, module: str, option: str
) -> None:
    """Each custom option identifies its safe correction before lookup or optional marker mode."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    core = importlib.import_module("instruction_contract_core")
    marker = tmp_path / ("inside.yml" if option == "--marker" else ".template-sync/marker.yml")
    exists = Path.exists

    class PresenceReached(Exception):
        """Prove the exact in-root control reaches the real optional-mode boundary."""

    def presence(path: Path, *args: Any, **kwargs: Any) -> bool:
        if path == marker:
            raise PresenceReached
        return exists(path, *args, **kwargs)

    def options(value: str) -> list[str]:
        result = ["--repo-root", str(tmp_path), option, value]
        return result + (
            ["--mode", "downstream"] if module == "validate_instruction_contracts" else []
        )

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "exists", presence)
        with pytest.raises(PresenceReached):
            validator.main(options("inside.yml"))
    capsys.readouterr()

    def no_lookup(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Relative lexical escape reached selected-input lookup")

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "exists", presence)
        scoped.setattr(core, "own_worktree_git_prefix", no_lookup)
        scoped.setattr(core, "directory_input_spellings", no_lookup)
        with pytest.raises(SystemExit) as raised:
            validator.main(options("../outside.yml"))
    assert raised.value.code == 1
    error = capsys.readouterr().err
    assert (
        f"Invalid {option} input: A validator input path escapes the repository root. Choose an input path inside the repository root."
        in error
    )
    assert str(tmp_path) not in error
    assert "../outside.yml" not in error


@pytest.mark.parametrize(
    "labels",
    [
        (),
        ("--contracts", "--marker"),
        ("",),
        ("../private",),
        ("--UPPER",),
        ("--" + "a" * 63,),
        ("instruction profile ",),
    ],
)
def test_input_label_shape_fails_before_input_preflight(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, labels: tuple[str, ...]
) -> None:
    """Count and safe static label validation precedes any per-input processing."""
    core = rendered_source_core

    def no_preflight(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Invalid label configuration reached per-input processing")

    monkeypatch.setattr(core, "instruction_input_raw_suffix", no_preflight)
    with pytest.raises(core.InstructionContractValidationError):
        core.refuse_misspelled_inputs(tmp_path, iter(("inside.yml",)), input_labels=labels)


def test_input_label_generators_preserve_raw_slot_association(
    tmp_path: Path, rendered_source_core: Any
) -> None:
    """Generator labels stay associated with their original raw inputs; two-argument use remains valid."""
    core = rendered_source_core
    core.refuse_misspelled_inputs(tmp_path, iter(("inside.yml",)))
    core.refuse_misspelled_inputs(tmp_path, ("inside.yml",), input_labels=("instruction profile",))
    core.refuse_misspelled_inputs(tmp_path, ("inside.yml",), input_labels=("--" + "a" * 62,))
    with pytest.raises(core.InstructionContractValidationError) as raised:
        core.refuse_misspelled_inputs(
            tmp_path,
            iter(("inside.yml", "../outside.yml")),
            input_labels=iter(("--contracts", "--manifest")),
        )
    assert (
        str(raised.value)
        == "Invalid --manifest input: A validator input path escapes the repository root. Choose an input path inside the repository root."
    )


def test_input_label_prefix_preserves_original_safe_error_cause(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any
) -> None:
    """Labels add context without reclassifying an ancestor failure as a path correction."""
    core = rendered_source_core
    original = core.InstructionContractValidationError(
        "Cannot inspect input ancestor: OSError: I/O error."
    )
    cause = OSError(errno.EIO, None, str(tmp_path / "private-canary"))
    original.__cause__ = cause

    def failed(*args: Any, **kwargs: Any) -> Any:
        raise original

    monkeypatch.setattr(core, "instruction_input_raw_suffix", failed)
    with pytest.raises(core.InstructionContractValidationError) as raised:
        core.refuse_misspelled_inputs(tmp_path, ("inside.yml",), input_labels=("--marker",))
    assert (
        str(raised.value)
        == "Invalid --marker input: Cannot inspect input ancestor: OSError: I/O error."
    )
    assert raised.value.__cause__ is original
    assert original.__cause__ is cause
    assert "Choose an input path" not in str(raised.value)


@pytest.mark.parametrize("indexed", ["input.yml", "Input.yml"])
def test_fixed_input_rename_history_recovery_preserves_contents(
    tmp_path: Path, rendered_source_core: Any, indexed: str
) -> None:
    """Both index/disk histories have a safe indexed-spelling restoration and two-move recovery."""
    core = rendered_source_core
    _owned_fixture_git(tmp_path, "init", "--template=")
    original = tmp_path / indexed
    original.write_bytes(b"unique indexed fixture\n")
    _owned_fixture_git(tmp_path, "add", "--", indexed)
    disk = tmp_path / ("Input.yml" if indexed == "input.yml" else "input.yml")
    temporary = tmp_path / "unused-temporary.yml"
    original.rename(temporary).rename(disk)
    assert _owned_fixture_git(tmp_path, "ls-files") == indexed
    with pytest.raises(core.InstructionContractValidationError) as raised:
        core.refuse_misspelled_inputs(tmp_path, ("input.yml",))
    message = str(raised.value)
    assert "Do not overwrite an existing entry" in message
    assert (
        "restore its indexed spelling on disk if needed and that destination is unused" in message
    )
    assert "git mv through an unused temporary path" in message
    assert "Rename to the expected spelling only when that destination is unused" in message
    disk.rename(temporary).rename(original)
    _owned_fixture_git(tmp_path, "mv", "--", indexed, temporary.name)
    _owned_fixture_git(tmp_path, "mv", "--", temporary.name, "input.yml")
    assert _owned_fixture_git(tmp_path, "ls-files") == "input.yml"
    assert (tmp_path / "input.yml").read_bytes() == b"unique indexed fixture\n"
    core.refuse_misspelled_inputs(tmp_path, ("input.yml",))


@pytest.mark.parametrize("tracked", [False, True])
def test_fixed_input_case_sibling_recovery_preserves_both_contents(
    tmp_path: Path, rendered_source_core: Any, tracked: bool
) -> None:
    """Real distinct siblings require preserving the occupied expected destination."""
    core = rendered_source_core
    expected, conflict = tmp_path / "input.yml", tmp_path / "INPUT.yml"
    if tracked:
        _owned_fixture_git(tmp_path, "init", "--template=")
        _owned_fixture_git(tmp_path, "config", "core.ignorecase", "false")
    expected.write_bytes(b"expected content\n")
    core.refuse_misspelled_inputs(tmp_path, (expected.name,))
    if conflict.exists():
        pytest.skip("Fixture filesystem aliases ASCII case; distinct sibling recovery unavailable")
    conflict.write_bytes(b"conflicting content\n")
    if tracked:
        _owned_fixture_git(tmp_path, "add", "--", expected.name, conflict.name)
    with pytest.raises(core.InstructionContractValidationError) as raised:
        core.refuse_misspelled_inputs(tmp_path, (expected.name,))
    message = str(raised.value)
    assert "Do not overwrite an existing entry" in message
    assert "preserve it and move conflicting entries to distinct unused final names" in message
    assert "filesystem rename through an unused temporary path" in message
    temporary, retained = tmp_path / "unused-temporary.yml", tmp_path / "retained.yml"
    if tracked:
        _owned_fixture_git(tmp_path, "mv", "--", conflict.name, temporary.name)
        _owned_fixture_git(tmp_path, "mv", "--", temporary.name, retained.name)
    else:
        conflict.rename(temporary).rename(retained)
    assert expected.read_bytes() == b"expected content\n"
    assert retained.read_bytes() == b"conflicting content\n"
    core.refuse_misspelled_inputs(tmp_path, (expected.name,))


def test_fixed_input_directory_comparison_uses_normalized_components(
    tmp_path: Path, rendered_source_core: Any
) -> None:
    """Discover wrong Unicode directory spelling without reading the leaf."""
    subdirectory = tmp_path / "Cafe\u0301"
    subdirectory.mkdir()
    (subdirectory / "input.yml").write_text("{}\n", encoding="utf-8")
    (actual_name,) = (path.name for path in tmp_path.iterdir())
    expected_directory = "caf\u00e9"
    assert actual_name != expected_directory
    core = rendered_source_core
    expected = f"{expected_directory}/input.yml"
    assert core.instruction_file_spellings(tmp_path, (expected,)) == {
        expected: {f"{actual_name}/input.yml"}
    }
    with pytest.raises(
        core.InstructionContractValidationError, match="Incorrect spelling"
    ) as raised:
        core.refuse_misspelled_inputs(tmp_path, (expected,))
    assert "git mv through an unused temporary path" in str(raised.value)
    assert "filesystem rename through an unused temporary path" in str(raised.value)
    assert "Correct the input option" not in str(raised.value)
    core.refuse_misspelled_inputs(tmp_path, (f"{actual_name}/input.yml", "missing/optional.yml"))
    (tmp_path / "not-a-directory").write_text("", encoding="utf-8")
    core.refuse_misspelled_inputs(tmp_path, ("not-a-directory/optional.yml",))


@pytest.mark.parametrize(("error_class", "reason"), [(PermissionError, "denied"), (OSError, None)])
def test_fixed_input_listing_failure_is_safe_and_does_not_become_absence(
    tmp_path: Path,
    rendered_source_core: Any,
    monkeypatch: Any,
    error_class: type[OSError],
    reason: str | None,
) -> None:
    """Keep expected listing failures distinct from an absent optional path."""
    core = rendered_source_core
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    original = Path.iterdir

    def list_directory(path: Path) -> Any:
        if path == blocked:
            raise error_class(errno.EIO, reason, str(blocked / "private.txt"))
        return original(path)

    monkeypatch.setattr(Path, "iterdir", list_directory)
    with pytest.raises(core.InstructionContractValidationError) as raised:
        core.refuse_misspelled_inputs(tmp_path, ("blocked/optional.yml",))
    assert (
        str(raised.value)
        == f"Cannot list input directory blocked: {error_class.__name__}: {reason or 'I/O error'}."
    )


@pytest.mark.parametrize("kind", ["file-link", "directory-link", "junction"])
@pytest.mark.parametrize("wrong_spelling", [False, True])
def test_fixed_input_links_fail_closed(
    tmp_path: Path, rendered_source_core: Any, kind: str, wrong_spelling: bool
) -> None:
    """Regular inputs and absence work; exact and alternate linked components never supply input."""
    core = rendered_source_core
    (tmp_path / "input.yml").write_text("{}\n", encoding="utf-8")
    core.refuse_misspelled_inputs(tmp_path, ("input.yml", "missing/optional.yml"))
    if kind == "file-link":
        (tmp_path / "input.yml").rename(tmp_path / "real.yml")
        entry = tmp_path / ("Input.yml" if wrong_spelling else "input.yml")
        target = tmp_path / "real.yml"
        expected = "input.yml"
    else:
        target = tmp_path / "real-inputs"
        target.mkdir()
        (target / "input.yml").write_text("{}\n", encoding="utf-8")
        entry = tmp_path / ("Inputs" if wrong_spelling else "inputs")
        expected = "inputs/input.yml"
    if kind == "junction":
        if sys.platform != "win32":
            pytest.skip("Native Windows directory junction control")
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(entry), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert created.returncode == 0, created.stderr
        assert entry.is_junction()
    else:
        try:
            entry.symlink_to(target, target_is_directory=kind == "directory-link")
        except OSError as error:
            pytest.skip(f"Symlink creation unavailable: {type(error).__name__}")
        assert entry.is_symlink()
    with pytest.raises(
        core.InstructionContractValidationError,
        match="Symlinked validator input: " + re.escape(entry.name),
    ):
        core.refuse_misspelled_inputs(tmp_path, (expected,))


@pytest.mark.parametrize(
    "module,options",
    [
        ("validate_instruction_contracts", ["--mode", "downstream"]),
        ("validate_downstream_adoption", []),
    ],
)
def test_fixed_input_link_stops_before_optional_marker_mode(
    tmp_path: Path, monkeypatch: Any, module: str, options: list[str]
) -> None:
    """A linked marker directory is refused before either receiving CLI checks presence."""
    target = tmp_path / "real-inputs"
    target.mkdir()
    link = tmp_path / ".template-sync"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Directory symlink creation unavailable: {type(error).__name__}")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    original_exists = Path.exists

    def no_marker_presence(path: Path, *args: Any, **kwargs: Any) -> bool:
        assert path != link / "marker.yml", "Marker presence was checked before link refusal."
        return original_exists(path, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", no_marker_presence)
    with pytest.raises(SystemExit) as raised:
        validator.main(["--repo-root", str(tmp_path), *options])
    assert raised.value.code == 1


@pytest.mark.parametrize("outside", ["relative", "absolute"])
def test_fixed_input_escape_stops_before_lookup(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, outside: str
) -> None:
    """The lexical boundary preserves in-root absence and refuses escape before Git or listing."""
    core = rendered_source_core
    assert core.instruction_input_lookup_path(tmp_path, "optional.yml") == "optional.yml"
    assert core.instruction_file_spellings(tmp_path, ("optional.yml",)) == {"optional.yml": set()}

    def no_lookup(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Escaping input reached a Git or directory lookup.")

    monkeypatch.setattr(core, "own_worktree_git_prefix", no_lookup)
    monkeypatch.setattr(core, "directory_input_spellings", no_lookup)
    requested = "../outside.yml" if outside == "relative" else str(tmp_path.parent / "outside.yml")
    with pytest.raises(
        core.InstructionContractValidationError,
        match="^A validator input path escapes the repository root\\. Choose an input path inside the repository root\\.$",
    ):
        core.instruction_file_spellings(tmp_path, (requested,))


@pytest.mark.parametrize("output", [b"", b"input.yml\0", b"input.yml"])
def test_fixed_input_index_framing_has_independent_controls(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any, output: bytes
) -> None:
    """Only a complete index result can reach the directory fallback."""
    core = rendered_source_core
    monkeypatch.setattr(core, "own_worktree_git_prefix", lambda root: [])
    monkeypatch.setattr(
        core, "run_bounded_git", lambda root, args, **kwargs: _git_query_reply(output, **kwargs)
    )
    fallback_calls: list[str] = []

    def fallback(root: Path, relative: str) -> set[str]:
        assert output != b"input.yml", "Malformed index output reached directory fallback."
        fallback_calls.append(relative)
        return set()

    monkeypatch.setattr(core, "directory_input_spellings", fallback)
    if output == b"input.yml":
        with pytest.raises(
            core.InstructionContractValidationError,
            match="^Git index spelling lookup returned malformed output\\.$",
        ):
            core.instruction_file_spellings(tmp_path, ("input.yml",))
        assert not fallback_calls
    else:
        expected = {"input.yml"} if output else set()
        assert core.instruction_file_spellings(tmp_path, ("input.yml",)) == {"input.yml": expected}
        assert fallback_calls == ["input.yml"]


def test_local_memory_inventory_reports_actionable_missing_git(
    tmp_path: Path, rendered_source_core: Any, monkeypatch: Any
) -> None:
    """The shared Git prerequisite diagnostic remains accurate for the original inventory caller."""
    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("PATH", "")
    with pytest.raises(rendered_source_core.InstructionContractValidationError) as raised:
        rendered_source_core.tracked_claude_local_memory(tmp_path)
    assert str(raised.value) == (
        "Git is required to inspect the selected repository's index. "
        "Install Git and ensure it is on PATH."
    )


@pytest.mark.skipif(
    sys.platform != "win32", reason="Windows lexical trailing-dot/space normalization"
)
@pytest.mark.parametrize("suffix", [".", " "])
@pytest.mark.parametrize("retained", ["absent", "present", "index-only"])
def test_legacy_normalized_lookup_preserves_original_path_selection(
    tmp_path: Path, suffix: str, retained: str
) -> None:
    """A transformed valid contract retains absence, present files and indexed misspelling."""
    declared = "CLAUDE.md" + suffix
    contracts = _contracts(required_headings=["# Fixture"])
    contracts["instruction_contracts"][0]["path"] = declared
    contracts["instruction_contracts"][0]["requires_modules"].append("agent-claude")
    _write_common_contract_repo(tmp_path, contracts)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        {
            "template_sync": {
                "source_repo": SOURCE_REPO,
                "last_reviewed_template_commit": FULL_SHA,
                "included_modules": ["agent-instructions"],
            }
        },
    )
    observed = tmp_path / "claude.md"
    if retained != "absent":
        observed.write_text("# Fixture\n", encoding="utf-8")
    if retained == "index-only":
        environment = {
            name: os.environ[name] for name in ("PATH", "SYSTEMROOT") if name in os.environ
        }
        environment.update(
            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_NOSYSTEM="1"
        )
        for arguments in [("init", "-q", "--template="), ("add", "--", observed.name)]:
            completed = subprocess.run(
                ["git", "-c", "core.fsmonitor=false", "-C", str(tmp_path), *arguments],
                capture_output=True,
                text=True,
                check=False,
                env=environment,
            )
            assert completed.returncode == 0, completed.stderr
        observed.unlink()
    result = _run_validator(tmp_path, "--mode", "downstream")
    assert "Traceback" not in result.stderr
    if retained == "absent":
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Contracts checked: 0" in result.stdout
    else:
        assert result.returncode == 1, result.stdout + result.stderr
        assert (
            "Legacy agent selection requires explicit agent modules before validation: " + declared
            in result.stderr
        )


@pytest.mark.upstream_template_only
@pytest.mark.skipif(sys.platform != "darwin", reason="APFS fixture qualification requires macOS")
def test_native_apfs_case_and_unicode_aliases_preserve_fixed_input_spelling(
    tmp_path: Path, tmp_path_factory: Any, capsys: Any, rendered_source_core: Any
) -> None:
    """Require native APFS aliases to preserve the directory's input spelling."""
    assert tmp_path.stat().st_dev == tmp_path_factory.getbasetemp().stat().st_dev
    filesystem = subprocess.run(
        ["/bin/df", "-P", str(tmp_path)],
        capture_output=True,
        check=True,
        encoding="utf-8",
        timeout=15,
    )
    device = filesystem.stdout.splitlines()[-1].split(maxsplit=1)[0]
    details = subprocess.run(
        ["/usr/sbin/diskutil", "info", "-plist", device],
        capture_output=True,
        check=True,
        timeout=30,
    )
    volume = plistlib.loads(details.stdout)
    filesystem_type = volume["FilesystemType"]
    if filesystem_type.casefold() != "apfs":
        pytest.skip("The pytest fixture is not on APFS.")

    core = rendered_source_core
    observed_names = {}
    for kind, first, alternate in (
        ("case", "Fixed.yml", "fixed.yml"),
        ("unicode", "caf\u00e9.yml", "cafe\u0301.yml"),
    ):
        pair = tmp_path / kind
        pair.mkdir()
        (pair / first).write_bytes(b"fixture")
        alias = pair / alternate
        if kind == "case" and not alias.is_file():
            pytest.skip("The APFS fixture volume uses case-sensitive lookup.")
        assert alias.read_bytes() == b"fixture"
        with pytest.raises(FileExistsError), alias.open("xb"):
            pass
        (observed,) = tuple(entry.name for entry in pair.iterdir())
        assert observed in (first, alternate)
        wrong = alternate if observed == first else first
        core.refuse_misspelled_inputs(pair, (observed,))
        with pytest.raises(core.InstructionContractValidationError, match="Incorrect spelling"):
            core.refuse_misspelled_inputs(pair, (wrong,))
        observed_names[kind] = observed

    provider_path = REPO_ROOT / ".github/scripts/fixed_input_spelling.py"
    provider_spec = importlib.util.spec_from_file_location("apfs_directory_spelling", provider_path)
    assert provider_spec is not None and provider_spec.loader is not None
    provider = importlib.util.module_from_spec(provider_spec)
    provider_spec.loader.exec_module(provider)
    receiver_path = REPO_ROOT / ".github/scripts/replace-template-placeholders.py"
    receiver_spec = importlib.util.spec_from_file_location(
        "apfs_placeholder_receiver", receiver_path
    )
    assert receiver_spec is not None and receiver_spec.loader is not None
    receiver = importlib.util.module_from_spec(receiver_spec)
    sys.modules[receiver_spec.name] = receiver
    receiver_spec.loader.exec_module(receiver)

    provider_evidence = {}
    for kind, first, alternate in (
        ("case", "Repository", "repository"),
        ("unicode", "Caf\u00e9", "Cafe\u0301"),
    ):
        parent = tmp_path / ("provider-" + kind)
        parent.mkdir()
        (parent / first).mkdir()
        (root,) = tuple(parent.iterdir())
        alias = parent / (alternate if root.name == first else first)
        assert alias != root and alias.is_dir() and alias.samefile(root)
        with pytest.raises(FileExistsError):
            alias.mkdir()
        before = root.lstat()
        assert stat.S_ISDIR(before.st_mode) and before.st_ino
        assert os.path.samestat(before, alias.lstat())
        assert not root.is_symlink() and not root.is_junction()
        assert not alias.is_symlink() and not alias.is_junction()
        (root / "config").mkdir()
        (root / "config/Rules.json").write_bytes(b"{}\n")
        provider.refuse_misspelled_input(root, alias / "config/Rules.json", allow_external=True)
        provider.refuse_misspelled_input(root, alias / "config/absent.json", allow_external=True)
        with pytest.raises(provider.FixedInputSpellingError, match="Incorrect spelling"):
            provider.refuse_misspelled_input(root, alias / "config/rules.json", allow_external=True)
        outside = parent / "external"
        outside.mkdir()
        (outside / "data.json").write_bytes(b"{}\n")
        (root / "linked").symlink_to(outside, target_is_directory=True)
        with pytest.raises(provider.FixedInputSpellingError, match="Symlinked"):
            provider.refuse_misspelled_input(root, alias / "linked/data.json", allow_external=True)
        provider.refuse_misspelled_input(root, outside / "data.json", allow_external=True)
        provider.refuse_misspelled_input(root, "../external/data.json", allow_external=True)
        (root / ".template-sync").mkdir()
        for reader, loader in (
            ("manifest", receiver.load_template_sync_manifest_context),
            ("marker", receiver.load_marker_scan_state),
        ):
            (root / ".template-sync" / (reader.upper() + ".yml")).write_bytes(b"unused\n")
            with pytest.raises(receiver.PlaceholderError, match="Incorrect spelling"):
                loader(root, str(alias / ".template-sync" / (reader + ".yml")))
        after = root.lstat()
        assert os.path.samestat(before, after) and stat.S_ISDIR(after.st_mode)
        provider_evidence[kind] = {
            "ordinary_root_alias": True,
            "root_device": before.st_dev,
            "root_inode": before.st_ino,
            "root_identity_stable": True,
            "suffix_spelling_refused": True,
            "repository_link_refused": True,
            "classification_receivers_checked": 2,
            "exact_absent_external_routes_preserved": True,
        }

    with capsys.disabled():
        print(
            "Fixed validator input APFS evidence "
            + json.dumps(
                {
                    "filesystem": filesystem_type,
                    "ascii_case_alias": True,
                    "canonical_unicode_alias": True,
                    "observed_entries": observed_names,
                    "directory_provider": provider_evidence,
                },
                ensure_ascii=True,
            )
        )


@pytest.mark.parametrize(
    ("module", "mode_options"),
    [
        ("validate_instruction_contracts", ["--mode", "downstream"]),
        ("validate_downstream_adoption", []),
    ],
)
def test_fixed_input_non_directory_preserves_optional_marker_absence(
    tmp_path: Path, monkeypatch: Any, capsys: Any, module: str, mode_options: list[str]
) -> None:
    """An exact-spelled non-directory component still leaves the marker absent."""
    (tmp_path / ".template-sync").write_text("regular file\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    assert validator.main(["--repo-root", str(tmp_path), *mode_options]) == 0
    assert "No marker found at .template-sync/marker.yml" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("module", "mode_options"),
    [
        ("validate_instruction_contracts", ["--mode", "downstream"]),
        ("validate_downstream_adoption", []),
    ],
)
@pytest.mark.parametrize(("error_class", "reason"), [(PermissionError, "denied"), (OSError, None)])
def test_fixed_input_listing_error_stops_receiving_validator_before_marker_presence(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    module: str,
    mode_options: list[str],
    error_class: type[OSError],
    reason: str | None,
) -> None:
    """Both callers preserve the safe listing error and stop before choosing a mode."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module(module)
    blocked = tmp_path.resolve() / ".template-sync"
    blocked.mkdir()
    marker = blocked / "marker.yml"
    ordinary_iterdir = Path.iterdir
    ordinary_exists = Path.exists

    def list_directory(path: Path) -> Any:
        if path == blocked:
            raise error_class(errno.EIO, reason, str(blocked / "private.txt"))
        return ordinary_iterdir(path)

    def check_presence(path: Path, **kwargs: Any) -> bool:
        assert path != marker, "The caller checked marker presence before spelling lookup."
        return ordinary_exists(path, **kwargs)

    monkeypatch.setattr(Path, "iterdir", list_directory)
    monkeypatch.setattr(Path, "exists", check_presence)
    with pytest.raises(SystemExit) as raised:
        validator.main(["--repo-root", str(tmp_path), *mode_options])
    assert raised.value.code == 1
    output = capsys.readouterr()
    assert "No marker found" not in output.out
    assert (
        f"Cannot list input directory .template-sync: {error_class.__name__}: {reason or 'I/O error'}."
        in output.err
    )
    assert "private.txt" not in output.err
