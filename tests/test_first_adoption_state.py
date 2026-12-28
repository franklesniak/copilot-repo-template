"""Exercise raw first-adoption state inspection."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, cast

from tests._pytest_compat import pytest
from tests.test_bootstrap_first_adoption import _run_process_bytes

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "first_adoption_state.py"
SCRIPT_DIR = SCRIPT_PATH.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

first_adoption_state = cast(Any, importlib.import_module("first_adoption_state"))


@pytest.fixture(autouse=True)
def _isolate_git_configuration(monkeypatch: Any, tmp_path_factory: Any) -> None:
    """Exclude ambient Git configuration throughout each fixture and its children."""
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name, raising=False)
    home = tmp_path_factory.mktemp("state-git-home")
    xdg = home / "xdg"
    xdg.mkdir()
    for name, value in {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_PARAMETERS": "'core.fsmonitor=' 'core.useBuiltinFSMonitor=false'",
    }.items():
        monkeypatch.setenv(name, value)


def _privacy_input(decisions: str) -> str:
    """Build a raw owned state block without the production validator."""
    return (
        f"{first_adoption_state.BOOTSTRAP_STATE_BEGIN}\n"
        f'{{"schema_version":1,"decisions":{decisions}}}\n'
        f"{first_adoption_state.BOOTSTRAP_STATE_END}\n"
    )


@pytest.mark.parametrize(
    "field",
    (
        "key",
        "category",
        "question",
        "status",
        "dependent_files",
        "notes",
        "answer",
        "evidence",
        "owner",
        "updated_utc",
        "dependent_file_status",
        "synthetic-private-field",
    ),
)
def test_privacy_state_rejects_each_unsafe_field_without_echoing_it(field: str) -> None:
    """Every closed field rejects unapproved text through the same diagnostic."""
    record = first_adoption_state.default_privacy_checkpoint()
    record[field] = f"synthetic-private-value {first_adoption_state.BOOTSTRAP_STATE_BEGIN}"

    with pytest.raises(first_adoption_state.PrivacyCheckpointError) as exc:
        first_adoption_state.find_bootstrap_state(_privacy_input(json.dumps([record])))

    assert str(exc.value) == "Invalid first-adoption privacy checkpoint."


def test_privacy_state_rejects_duplicates_before_last_value_can_win() -> None:
    """A valid final value cannot erase an earlier privacy field or record."""
    record = first_adoption_state.default_privacy_checkpoint()
    data = json.dumps(record)
    cases = (
        f'[{{"notes":"synthetic-private-value",{data[1:]}]',
        f"[{data},{data}]",
        f'[{data}],"decisions":[]',
    )

    for case in cases:
        with pytest.raises(first_adoption_state.PrivacyCheckpointError) as exc:
            first_adoption_state.find_bootstrap_state(_privacy_input(case))
        assert str(exc.value) == "Invalid first-adoption privacy checkpoint."


@pytest.mark.parametrize("has_prior_privacy_block", (False, True))
@pytest.mark.parametrize("indentation", ("", "  ", "\t"))
def test_privacy_state_rejects_a_valid_record_in_a_later_block(
    has_prior_privacy_block: bool, indentation: str
) -> None:
    """A later privacy record cannot replace or duplicate the primary decision."""
    record = first_adoption_state.default_privacy_checkpoint()
    first_decisions = [record] if has_prior_privacy_block else []
    input_text = (
        _privacy_input(json.dumps(first_decisions))
        + textwrap.indent(
            _privacy_input(json.dumps([{"key": "custom.intervening.choice"}])), "    "
        )
        + textwrap.indent(_privacy_input(json.dumps([record])), indentation)
        + f"Maintainer prose mentions `{first_adoption_state.BOOTSTRAP_STATE_END}`.\n"
    )

    with pytest.raises(first_adoption_state.PrivacyCheckpointError) as exc:
        first_adoption_state.find_bootstrap_state(input_text)

    assert str(exc.value) == "Invalid first-adoption privacy checkpoint."


@pytest.mark.parametrize("later", (False, True))
def test_privacy_errors_precede_ordinary_duplicate_diagnostics(later: bool) -> None:
    """Report privacy failures before ordinary duplicate-name diagnostics."""
    record = first_adoption_state.default_privacy_checkpoint()
    record["notes"] = "placeholder outside the allowed privacy shape"
    primary = _privacy_input("[]" if later else json.dumps([record]))
    primary = primary.replace('"decisions":', '"sample": 1, "sample": 2, "decisions":', 1)
    following = _privacy_input(json.dumps([record])) if later else ""

    with pytest.raises(first_adoption_state.PrivacyCheckpointError) as exc:
        first_adoption_state.find_bootstrap_state(primary + following)

    assert str(exc.value) == "Invalid first-adoption privacy checkpoint."


def test_privacy_state_ignores_unrelated_later_blocks_and_marker_literals() -> None:
    """Preserve ordinary legacy state and the primary block's replacement offsets."""
    record = first_adoption_state.default_privacy_checkpoint()
    legacy = {
        "key": "custom.downstream.choice",
        "notes": f"Literal {first_adoption_state.BOOTSTRAP_STATE_BEGIN} in an ordinary answer.",
    }
    primary = _privacy_input(json.dumps([record, legacy]))
    later = _privacy_input(json.dumps([{"key": "custom.other.choice", "extra": "legacy"}]))
    prefix = "Maintainer-owned prose.\n\n"
    input_text = f"{prefix}{primary}\n{later}"

    parsed = first_adoption_state.find_bootstrap_state(input_text)

    assert parsed.state["decisions"] == [record, legacy]
    assert parsed.start == len(prefix)
    assert parsed.end == len(prefix) + len(primary.rstrip("\n"))


@pytest.mark.parametrize("later_prefix", ("    ", "\t", "> "))
def test_privacy_state_preserves_its_boundaries_before_later_examples(
    later_prefix: str,
) -> None:
    """Preserve exact offsets in a legacy checklist containing illustrated state."""
    begin = first_adoption_state.BOOTSTRAP_STATE_BEGIN
    end = first_adoption_state.BOOTSTRAP_STATE_END
    record = {
        "key": "custom.choice",
        "notes": f"An ordinary example uses {begin} and {end}.",
    }
    primary = _privacy_input(json.dumps([record]))
    later_record = (
        first_adoption_state.default_privacy_checkpoint()
        if later_prefix == "> "
        else {"key": "custom.illustrated.choice"}
    )
    later = _privacy_input(json.dumps([later_record]))
    prefix = "# Maintainer notes\n\n"
    suffix = textwrap.indent(later, later_prefix) + f"Copied closing text: {end}\n"
    checklist = prefix + primary + "\n" + suffix

    parsed = first_adoption_state.find_bootstrap_state(checklist)

    assert parsed.state["decisions"] == [record]
    assert checklist[parsed.start : parsed.end] == primary.rstrip("\n")
    assert checklist[: parsed.start] == prefix
    assert checklist[parsed.end :] == "\n\n" + suffix


def test_privacy_state_rejects_stray_text_before_closing_marker() -> None:
    """Require the real closer immediately after the primary JSON object."""
    begin = first_adoption_state.BOOTSTRAP_STATE_BEGIN
    end = first_adoption_state.BOOTSTRAP_STATE_END
    checklist = f'{begin}\n{{"schema_version":1,"decisions":[]}}\nUnexpected text\n{end}\n'

    with pytest.raises(first_adoption_state.BootstrapStateError, match="has intervening text"):
        first_adoption_state.find_bootstrap_state(checklist)


def test_public_reader_enforces_reported_nesting_budget(monkeypatch: Any) -> None:
    """Real shallow JSON reaches the post-decode guard without changing runtime limits."""
    payload = (
        first_adoption_state.BOOTSTRAP_STATE_BEGIN
        + "\n"
        + '{"schema_version":1,"decisions":[],"nested":[[[]]]}'
        + "\n"
        + first_adoption_state.BOOTSTRAP_STATE_END
        + "\n"
    )
    observed: list[int] = []
    original = first_adoption_state.sys.getrecursionlimit
    budget = 4

    def reported_budget() -> int:
        observed.append(budget)
        return budget

    with monkeypatch.context() as controlled:
        controlled.setattr(first_adoption_state.sys, "getrecursionlimit", reported_budget)
        assert first_adoption_state.find_bootstrap_state(payload).state["nested"] == [[[]]]
    budget = 3
    with (
        pytest.raises(first_adoption_state.BootstrapStateError) as caught,
        monkeypatch.context() as controlled,
    ):
        controlled.setattr(first_adoption_state.sys, "getrecursionlimit", reported_budget)
        first_adoption_state.find_bootstrap_state(payload)
    assert str(caught.value) == "Bootstrap state block is not valid JSON: nesting exceeds 3 levels."
    assert observed == [4, 3]
    assert first_adoption_state.sys.getrecursionlimit is original


@pytest.mark.parametrize("exception", (ValueError, RecursionError))
def test_bootstrap_state_reports_decoder_runtime_failures_safely(
    monkeypatch: Any, exception: type[Exception]
) -> None:
    """Translate failures from the authoritative decoder into a fixed diagnostic."""
    state = _privacy_input("[]")

    def fail_decode(*args: object, **kwargs: object) -> None:
        raise exception("synthetic decoder detail")

    monkeypatch.setattr(first_adoption_state.json.JSONDecoder, "raw_decode", fail_decode)
    with pytest.raises(first_adoption_state.BootstrapStateError) as outcome:
        first_adoption_state.find_bootstrap_state(state)
    assert (
        str(outcome.value) == "Bootstrap state block is not valid JSON: JSON could not be decoded."
    )
    assert isinstance(outcome.value.__cause__, exception)


def test_privacy_state_preserves_generic_extensions() -> None:
    """The closed privacy shape does not constrain ordinary checklist decisions."""
    original = {
        "key": "custom.downstream.choice",
        "extra": {"example": "examples/tile-game"},
    }
    input_text = _privacy_input(
        json.dumps([original, first_adoption_state.default_privacy_checkpoint()])
    )

    parsed = first_adoption_state.find_bootstrap_state(input_text)

    assert parsed.state["decisions"][0] == original
    assert first_adoption_state.privacy_checkpoint(parsed.state)["status"] == "not_yet_asked"


def test_privacy_resolution_preserves_optional_attribution_fields() -> None:
    """Blank optional fields do not establish the maintainer's authorization."""
    record = first_adoption_state.default_privacy_checkpoint()
    record.update(status="resolved", answer="reviewed", dependent_file_status="reviewed")
    parsed = first_adoption_state.find_bootstrap_state(_privacy_input(json.dumps([record])))

    assert first_adoption_state.privacy_checkpoint(parsed.state) == record
    report = first_adoption_state.format_privacy_checkpoint(parsed.state)
    assert report.isascii()
    assert "A saved resolution is historical" in report
    assert "verify maintainer attribution before finalizing" in report


@pytest.mark.parametrize(
    ("stamp", "valid"),
    (
        ("2024-02-29T12:30:05.25Z", True),
        ("2026-12-03t01:02:03+00:00", True),
        ("2026-12-03T01:02:03-00:00", True),
        ("2016-12-31T23:59:60.1Z", True),
        ("2025-12-31T23:59:60Z", False),
        ("2016-12-31T12:30:60Z", False),
        ("2026-02-29T12:30:05Z", False),
        ("2026-12-03T01:02:03+01:00", False),
        ("2026-12-03 01:02:03Z", False),
    ),
)
def test_privacy_state_checks_calendar_and_utc_timestamp(stamp: str, valid: bool) -> None:
    """Only calendar-valid UTC timestamps pass the field validator."""
    record = first_adoption_state.default_privacy_checkpoint()
    record["updated_utc"] = stamp
    payload = _privacy_input(json.dumps([record]))
    if valid:
        parsed = first_adoption_state.find_bootstrap_state(payload)
        assert first_adoption_state.privacy_checkpoint(parsed.state)["updated_utc"] == stamp
    else:
        with pytest.raises(first_adoption_state.PrivacyCheckpointError):
            first_adoption_state.find_bootstrap_state(payload)


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Use the existing bounded binary fixture transport, decoding only afterward."""
    result = _run_process_bytes(command, cwd=cwd)
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode("utf-8", errors="strict"),
        result.stderr.decode("utf-8", errors="backslashreplace"),
    )


def _git(repo_root: Path, *args: str) -> str:
    """Run a Git command in a fixture repository and return stdout."""
    result = _run(["git", *args], repo_root)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_git_fixture_monitor_guard_and_local_override(tmp_path: Path) -> None:
    """The guard preserves unrelated local settings and explicit command overrides."""

    def fixture_git(*arguments: str) -> bytes:
        result = _run_process_bytes(["git", *arguments], cwd=tmp_path)
        assert result.returncode == 0, result.stderr
        return result.stdout

    fixture_git("init")
    fixture_git("config", "--local", "core.fsmonitor", "owned-local-monitor")
    fixture_git("config", "--local", "core.useBuiltinFSMonitor", "true")
    fixture_git("config", "--local", "fixture.retained", "owned-value")
    assert fixture_git("config", "--get", "core.fsmonitor") in (b"\n", b"\r\n")
    assert fixture_git("config", "--get", "core.useBuiltinFSMonitor") in (b"false\n", b"false\r\n")
    assert fixture_git("config", "--get", "fixture.retained") in (
        b"owned-value\n",
        b"owned-value\r\n",
    )
    assert fixture_git(
        "-c",
        "core.fsmonitor=owned-explicit-monitor",
        "config",
        "--get",
        "core.fsmonitor",
    ) in (b"owned-explicit-monitor\n", b"owned-explicit-monitor\r\n")
    assert not Path(os.environ["HOME"]).resolve().is_relative_to(tmp_path.resolve())
    assert not Path(os.environ["XDG_CONFIG_HOME"]).resolve().is_relative_to(tmp_path.resolve())
    assert os.environ["GIT_CONFIG_GLOBAL"] == os.devnull
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1"
    assert not any(name.startswith("GIT_CONFIG_KEY_") for name in os.environ)
    assert "GIT_CONFIG_COUNT" not in os.environ


def _write_text(repo_root: Path, relative_path: str, text: str = "content\n") -> None:
    """Write a text file below a fixture repository root."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _state_paths(repo_root: Path) -> tuple[Path, Path, Path]:
    """Return the default marker, checklist, and journal paths for a fixture."""
    return (
        repo_root / ".template-sync" / "marker.yml",
        repo_root / "_TODO-repo-init.md",
        repo_root / "_ADOPTION-DIFFICULTIES.md",
    )


def test_inspection_reports_git_state_empty_trees_and_missing_marker(
    tmp_path: Path,
) -> None:
    """Raw state separates Git state, empty directories, and marker evidence."""
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "State Tests")
    _git(tmp_path, "config", "user.email", "state-tests@example.invalid")
    _write_text(tmp_path, ".gitignore", "node_modules/\n")
    _write_text(tmp_path, "README.md", "tracked\n")
    _git(tmp_path, "add", ".gitignore", "README.md")
    _git(tmp_path, "commit", "-m", "base")

    _write_text(tmp_path, "notes/raw.txt", "untracked\n")
    _write_text(tmp_path, "node_modules/pkg/generated.js", "ignored\n")
    (tmp_path / "empty" / "nested").mkdir(parents=True)
    (tmp_path / ".template-sync").mkdir()
    marker_path, todo_path, journal_path = _state_paths(tmp_path)

    state = first_adoption_state.inspect_first_adoption_state(
        repo_root=tmp_path,
        marker_path=marker_path,
        todo_path=todo_path,
        journal_path=journal_path,
    )

    assert "README.md" in state.tracked_files
    assert "notes/raw.txt" in state.untracked_files
    assert "node_modules/" in state.ignored_files
    assert state.empty_directory_trees == (".template-sync/", "empty/")
    assert state.marker_evidence == (
        "`.template-sync/` directory present",
        "`.template-sync/marker.yml` missing",
    )
    assert state.missing_state_files == (
        ".template-sync/marker.yml",
        "_ADOPTION-DIFFICULTIES.md",
        "_TODO-repo-init.md",
    )


def test_state_rendering_is_bounded_by_default_and_complete_in_full_mode() -> None:
    """Default rendering shows counts, stable samples, and explicit remainders."""
    state = first_adoption_state.FirstAdoptionState(
        marker_evidence=("`.template-sync/` directory present",),
        adoption_notes=(),
        tracked_files=("alpha.md", "beta.md", "gamma.md"),
        untracked_files=(),
        ignored_files=(),
        empty_directory_trees=(),
        missing_state_files=(),
        special_paths=(),
    )

    bounded = first_adoption_state.format_first_adoption_state(
        state,
        sample_limit=2,
    )
    full = first_adoption_state.format_first_adoption_state(
        state,
        full_state=True,
        sample_limit=2,
    )

    assert "### Tracked Files" in bounded
    assert "- Count: 3" in bounded
    assert "`alpha.md`" in bounded
    assert "`beta.md`" in bounded
    assert "`gamma.md`" not in bounded
    assert "Remainder: 1 entry not shown" in bounded
    assert "`gamma.md`" in full
    assert "Remainder:" not in full


def test_inspection_uses_read_only_git_commands_and_preserves_filesystem(
    tmp_path: Path,
) -> None:
    """The shared inspection path does not issue mutating Git or filesystem writes."""
    marker_path, todo_path, journal_path = _state_paths(tmp_path)
    commands: list[tuple[str, ...]] = []

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(tuple(command))
        if command[:1] == ["ls-files"]:
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if command[:1] == ["check-ignore"]:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 99, stdout="", stderr="unexpected command")

    before = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))
    first_adoption_state.inspect_first_adoption_state(
        repo_root=tmp_path,
        marker_path=marker_path,
        todo_path=todo_path,
        journal_path=journal_path,
        git_runner=runner,
    )
    after = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))

    assert before == after
    assert commands
    assert {command[0] for command in commands} == {"check-ignore", "ls-files"}


def test_unavailable_git_state_is_rendered_without_code_spans() -> None:
    """git_lines unavailable sentinels render as plain status lines, not code spans."""
    sentinel = first_adoption_state.git_lines(
        Path.cwd(),
        ["ls-files", "--cached"],
        "tracked files",
        git_runner=lambda root, args: subprocess.CompletedProcess(
            args, 128, "", "fatal: not a git repository"
        ),
    )[0]
    state = first_adoption_state.FirstAdoptionState(
        marker_evidence=(),
        adoption_notes=(),
        tracked_files=(sentinel,),
        untracked_files=(),
        ignored_files=(),
        empty_directory_trees=(),
        missing_state_files=(),
        special_paths=(),
    )

    rendered = first_adoption_state.format_first_adoption_state(state)

    assert f"  - {sentinel}" in rendered
    assert f"`{sentinel}`" not in rendered
    assert "- Count: unavailable" in rendered


@pytest.mark.parametrize(
    "name", ["alpha unavailable: beta.md", " leading ", "line\nname", "tab\tname", "tick`name"]
)
def test_git_path_records_preserve_identity_and_display_boundaries(name: str) -> None:
    """A valid filename cannot impersonate status or create another rendered entry."""
    calls: list[list[str]] = []

    def runner(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, name + "\0", "")

    paths = first_adoption_state.git_lines(
        Path.cwd(), ["ls-files", "--cached"], "tracked files", git_runner=runner
    )
    assert paths == (name,)
    assert calls == [["ls-files", "--cached", "-z"]]
    assert not first_adoption_state.is_unavailable_entry(paths[0])
    shown = first_adoption_state.format_path_items(paths)[0]
    assert "\n" not in shown and "\t" not in shown
    if name != name.strip() or not name.isprintable() or "`" in name:
        assert shown.endswith("` (JSON string)")
        assert json.loads(shown[1 : -len("` (JSON string)")]) == name
    else:
        assert shown == f"`{name}`"


@pytest.mark.parametrize("payload", [b"\0", b"name", b"a\0\0", b"\xff\0"])
def test_native_git_paths_reject_malformed_bytes_before_text_identity(
    tmp_path: Path, monkeypatch: Any, payload: bytes
) -> None:
    """Invalid framing and encoding become unavailable, never escaped path names."""

    def capture(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if kwargs["environment"] != dict(os.environ):
            pytest.fail("Git capture did not preserve the effective environment.")
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["output_limit"] == 1024 * 1024
        assert kwargs["timeout"] == 30
        return subprocess.CompletedProcess(command, 0, payload, b"")

    monkeypatch.setattr(first_adoption_state, "_run_bounded_process", capture)
    paths = first_adoption_state.git_lines(
        tmp_path,
        ["ls-files", "--cached"],
        "tracked files",
        git_runner=first_adoption_state.run_git,
    )
    assert len(paths) == 1 and first_adoption_state.is_unavailable_entry(paths[0])
    assert "\\xff" not in paths[0]


def test_native_git_paths_preserve_nul_records_and_display_only_bad_diagnostics(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """No newline conversion, quoting, stripping or locale decoder changes paths."""

    def capture(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(command, 0, b" line\r\nname \0caf\xc3\xa9\0", b"\xff")

    monkeypatch.setattr(first_adoption_state, "_run_bounded_process", capture)
    result = first_adoption_state.run_git(tmp_path, ["ls-files", "--cached", "-z"])
    assert result.stdout == " line\r\nname \0caf\u00e9\0"
    assert result.stderr == "\\xff"
    assert result.returncode == 0


@pytest.mark.parametrize("kind", ["timeout", "collection", "reader", "limit", "setup", "lifecycle"])
def test_git_capture_failure_is_unavailable_and_ignore_status_unknown(
    tmp_path: Path, monkeypatch: Any, kind: str
) -> None:
    """Partial process evidence never becomes a successful empty inventory or status."""
    failure = first_adoption_state._BoundedProcessCaptureError(kind, b"partial", b"private", None)

    def capture(*args: Any, **kwargs: Any) -> Any:
        raise failure

    monkeypatch.setattr(first_adoption_state, "_run_bounded_process", capture)
    paths = first_adoption_state.git_lines(
        tmp_path,
        ["ls-files", "--cached"],
        "tracked files",
        git_runner=first_adoption_state.run_git,
    )
    assert len(paths) == 1 and first_adoption_state.is_unavailable_entry(paths[0])
    assert "partial" not in paths[0] and "private" not in paths[0]
    assert (
        first_adoption_state.is_ignored_path(
            tmp_path, "AGENTS.md", git_runner=first_adoption_state.run_git
        )
        is None
    )


def test_native_git_inventory_keeps_unusual_filenames_and_effective_ignore_policy(
    tmp_path: Path,
) -> None:
    """Real Git preserves UTF-8/NUL identities and caller-provided exclude rules."""
    _git(tmp_path, "init", "--quiet", "--template=")
    names = ["caf\u00e9.md", "back`tick.md"]
    if os.name != "nt":
        names.extend(["tracked unavailable: path.md", " leading ", "line\nname.md", "tab\tname.md"])
    for name in names:
        (tmp_path / name).write_bytes(b"fixture\n")
    _git(tmp_path, "add", "--all")
    paths = first_adoption_state.git_lines(
        tmp_path,
        ["ls-files", "--cached"],
        "tracked files",
        git_runner=first_adoption_state.run_git,
    )
    assert paths == tuple(sorted(names))
    ignore = tmp_path / "owned-excludes"
    ignore.write_bytes(b"ambient-only.tmp\n")
    _git(tmp_path, "config", "core.excludesFile", str(ignore))
    (tmp_path / "ambient-only.tmp").write_bytes(b"ignored\n")
    assert (
        first_adoption_state.is_ignored_path(
            tmp_path, "ambient-only.tmp", git_runner=first_adoption_state.run_git
        )
        is True
    )


def test_directory_state_paths_are_reported_absent(tmp_path: Path) -> None:
    """Directories at note/state paths are treated as absent regular files."""
    marker_path, todo_path, journal_path = _state_paths(tmp_path)
    todo_path.mkdir(parents=True)
    journal_path.mkdir(parents=True)

    notes = first_adoption_state.existing_note_entries(todo_path, journal_path, tmp_path)
    missing = first_adoption_state.missing_state_entries(
        marker_path, todo_path, journal_path, tmp_path
    )

    assert notes == ()
    assert "_TODO-repo-init.md" in missing
    assert "_ADOPTION-DIFFICULTIES.md" in missing


def test_marker_evidence_matches_missing_state_for_symlinked_marker(
    tmp_path: Path,
) -> None:
    """A symlinked marker is reported consistently as not a regular file."""
    marker_path, todo_path, journal_path = _state_paths(tmp_path)
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "real-marker.yml"
    target.write_text("marker: true\n", encoding="utf-8")
    try:
        marker_path.symlink_to(target)
    except OSError, NotImplementedError:
        pytest.skip("Filesystem does not support symlink creation")

    evidence = first_adoption_state.marker_evidence_entries(marker_path, tmp_path)
    missing = first_adoption_state.missing_state_entries(
        marker_path, todo_path, journal_path, tmp_path
    )

    # marker_evidence must agree with missing_state_entries: a symlinked marker
    # is not a regular file, so it is reported "missing", not "found".
    assert "`.template-sync/marker.yml` missing" in evidence
    assert "`.template-sync/marker.yml` found" not in evidence
    assert ".template-sync/marker.yml" in missing


def test_state_path_categories_are_lexicographically_ordered(tmp_path: Path) -> None:
    """Missing-state and found-note categories honor the documented lexicographic order."""
    marker_path, todo_path, journal_path = _state_paths(tmp_path)

    missing = first_adoption_state.missing_state_entries(
        marker_path, todo_path, journal_path, tmp_path
    )
    assert missing == tuple(sorted(missing))
    assert missing == (
        ".template-sync/marker.yml",
        "_ADOPTION-DIFFICULTIES.md",
        "_TODO-repo-init.md",
    )

    todo_path.write_text("todo\n", encoding="utf-8")
    journal_path.write_text("journal\n", encoding="utf-8")
    notes = first_adoption_state.existing_note_entries(todo_path, journal_path, tmp_path)
    assert notes == tuple(sorted(notes))
    assert notes == (
        "`_ADOPTION-DIFFICULTIES.md` found",
        "`_TODO-repo-init.md` found",
    )


def test_high_signal_inventory_reports_unknown_ignore_state_on_git_failure(
    tmp_path: Path,
) -> None:
    """A failing git check-ignore yields ignored: unknown, not a misleading no."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        if command[:1] == ["check-ignore"]:
            return subprocess.CompletedProcess(command, 128, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    marker_path, todo_path, journal_path = _state_paths(tmp_path)
    state = first_adoption_state.inspect_first_adoption_state(
        repo_root=tmp_path,
        marker_path=marker_path,
        todo_path=todo_path,
        journal_path=journal_path,
        git_runner=runner,
    )

    assert state.special_paths
    assert all(path_state.ignored is None for path_state in state.special_paths)
    summaries = [path_state.summary for path_state in state.special_paths]
    assert all("ignored: unknown" in summary for summary in summaries)
    assert not any("ignored: no" in summary for summary in summaries)


def test_special_path_summary_renders_unknown_for_none_ignored() -> None:
    """SpecialPathState renders ignored: unknown when the ignore state is None."""
    state = first_adoption_state.SpecialPathState(
        path=".github/", exists=True, kind="directory", ignored=None
    )
    assert state.summary == "`.github/`: present directory; ignored: unknown"
