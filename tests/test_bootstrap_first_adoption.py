"""Exercise the first-adoption bootstrap coordinator."""

from __future__ import annotations

import importlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, BinaryIO, cast

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "bootstrap_first_adoption.py"
SCRIPT_DIR = SCRIPT_PATH.parent
MARKER_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-marker.schema.json"
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-manifest.schema.json"
SOURCE_REPO = "https://github.com/franklesniak/copilot-repo-template.git"
STATE_BEGIN = "<!-- first-adoption-bootstrap-state: begin v1"
STATE_END = "first-adoption-bootstrap-state: end -->"
CHECKLIST = "_TODO-repo-init.md"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

bootstrap = cast(Any, importlib.import_module("bootstrap_first_adoption"))
parse_marker_decision_data = importlib.import_module(
    "template_sync_materialization_helpers"
).parse_marker_decision_data


@pytest.fixture(autouse=True)
def _isolate_git_configuration(monkeypatch: Any, tmp_path_factory: Any) -> None:
    """Exclude ambient Git configuration throughout each fixture and its children."""
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name, raising=False)
    home = tmp_path_factory.mktemp("bootstrap-git-home")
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


def _read_process_chunk(stream: BinaryIO) -> bytes:
    """Read raw pipe bytes without a text decoder or unlimited buffering."""
    return os.read(stream.fileno(), 65536)


def _run_process_bytes(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 60,
    limit: int = 1024 * 1024,
    collection_timeout: float = 2,
) -> subprocess.CompletedProcess[bytes]:
    """Bound both streams and finite waits; reject every incomplete observation.

    This helper owns and reaps the direct child. Tests that deliberately create
    descendants must separately own their teardown and completion observation.
    """
    assert timeout > 0 and limit > 0 and collection_timeout > 0
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout is not None and process.stderr is not None
    buffers = [bytearray(), bytearray()]
    lock = threading.Lock()
    overflow = threading.Event()
    reader_failure = threading.Event()

    def drain(stream: BinaryIO, index: int) -> None:
        complete = False
        try:
            while chunk := _read_process_chunk(stream):
                with lock:
                    remaining = limit - sum(map(len, buffers))
                    buffers[index].extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        overflow.set()
            complete = True
        except OSError, ValueError:
            reader_failure.set()
        finally:
            if not complete:
                reader_failure.set()
            try:
                stream.close()
            except OSError, ValueError:
                reader_failure.set()

    readers = [
        threading.Thread(target=drain, args=(stream, index), daemon=True)
        for index, stream in enumerate((process.stdout, process.stderr))
    ]
    started_readers = []
    timed_out = False
    child_reaped = False
    try:
        for reader in readers:
            reader.start()
            started_readers.append(reader)
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            if overflow.is_set() or reader_failure.is_set():
                break
            if time.monotonic() >= deadline:
                timed_out = True
                break
            time.sleep(0.01)
    finally:
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        try:
            process.wait(timeout=collection_timeout)
            child_reaped = True
        except subprocess.TimeoutExpired:
            pass
        collection_deadline = time.monotonic() + collection_timeout
        for reader in started_readers:
            reader.join(max(0, collection_deadline - time.monotonic()))
    incomplete = any(reader.is_alive() for reader in readers)
    with lock:
        stdout, stderr = (bytes(buffer) for buffer in buffers)
    if timed_out or overflow.is_set() or reader_failure.is_set() or incomplete or not child_reaped:
        raise AssertionError(
            f"Incomplete child observation: timeout={timed_out}, overflow={overflow.is_set()}, "
            f"reader_failure={reader_failure.is_set()}, incomplete_collection={incomplete}, "
            f"child_reaped={child_reaped}; retained_bytes={len(stdout) + len(stderr)}"
        )
    assert process.returncode is not None
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _run_git(repo_root: Path, *args: str) -> str:
    """Run a Git command in a fixture repository and return stdout."""
    result = _run_process_bytes(
        ["git", *args],
        cwd=repo_root,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.decode("utf-8").strip()


def test_bounded_capture_keeps_raw_streams_and_actual_nonzero_exit() -> None:
    """Invalid text bytes remain raw evidence alongside the actual child status."""
    result = _run_process_bytes(
        [
            sys.executable,
            "-c",
            "import os; os.write(1, b'out\\x00\\xff'); os.write(2, b'err\\xfe'); raise SystemExit(7)",
        ]
    )
    assert result.returncode == 7
    assert result.stdout == b"out\x00\xff"
    assert result.stderr == b"err\xfe"


def test_bounded_capture_rejects_overflow_before_retaining_excess_output() -> None:
    """A real noisy child cannot exceed the shared retention cap."""
    with pytest.raises(AssertionError, match=r"overflow=True.*retained_bytes=128$"):
        _run_process_bytes(
            [
                sys.executable,
                "-c",
                "import os; os.write(1, b'x' * 262144); os.write(2, b'y' * 262144)",
            ],
            limit=128,
        )


def test_bounded_capture_rejects_timeout() -> None:
    """Stopping the child supplies no successful process observation."""
    with pytest.raises(AssertionError, match="timeout=True"):
        _run_process_bytes([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.1)


def test_bounded_capture_rejects_reader_failure(monkeypatch: Any) -> None:
    """A failed raw reader cannot turn a short or empty capture into success."""

    def fail_read(_stream: BinaryIO) -> bytes:
        raise OSError("controlled reader failure")

    monkeypatch.setattr(sys.modules[__name__], "_read_process_chunk", fail_read)
    with pytest.raises(AssertionError, match="reader_failure=True"):
        _run_process_bytes([sys.executable, "-c", "import time; time.sleep(10)"])


def test_bounded_capture_rejects_incomplete_collection(monkeypatch: Any) -> None:
    """An exited child does not prove that captured streams have reached their end."""
    release = threading.Event()
    streams: list[BinaryIO] = []

    def delayed_end(stream: BinaryIO) -> bytes:
        streams.append(stream)
        release.wait(5)
        return b""

    monkeypatch.setattr(sys.modules[__name__], "_read_process_chunk", delayed_end)
    try:
        with pytest.raises(AssertionError, match="incomplete_collection=True"):
            _run_process_bytes(
                [sys.executable, "-c", "pass"],
                collection_timeout=0.05,
            )
    finally:
        release.set()
        deadline = time.monotonic() + 2
        while any(not stream.closed for stream in streams) and time.monotonic() < deadline:
            time.sleep(0.01)
    assert len(streams) == 2 and all(stream.closed for stream in streams)


def test_git_fixture_preserves_unrelated_settings_and_explicit_overrides(tmp_path: Path) -> None:
    """The monitor guard preserves unrelated settings and deliberate command overrides."""
    _run_git(tmp_path, "init")
    _run_git(tmp_path, "config", "--local", "core.fsmonitor", "owned-local-monitor")
    _run_git(tmp_path, "config", "--local", "core.useBuiltinFSMonitor", "true")
    _run_git(tmp_path, "config", "--local", "fixture.retained", "owned-value")
    assert _run_git(tmp_path, "config", "--get", "core.fsmonitor") == ""
    assert _run_git(tmp_path, "config", "--get", "core.useBuiltinFSMonitor") == "false"
    assert _run_git(tmp_path, "config", "--get", "fixture.retained") == "owned-value"
    assert (
        _run_git(
            tmp_path,
            "-c",
            "core.fsmonitor=owned-explicit-monitor",
            "config",
            "--get",
            "core.fsmonitor",
        )
        == "owned-explicit-monitor"
    )
    assert not Path(os.environ["HOME"]).resolve().is_relative_to(tmp_path.resolve())
    assert not Path(os.environ["XDG_CONFIG_HOME"]).resolve().is_relative_to(tmp_path.resolve())
    assert os.environ["GIT_CONFIG_GLOBAL"] == os.devnull
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1"
    assert not any(name.startswith("GIT_CONFIG_KEY_") for name in os.environ)
    assert "GIT_CONFIG_COUNT" not in os.environ


def _write_text(repo_root: Path, relative_path: str, text: str = "placeholder\n") -> None:
    """Write a UTF-8 fixture file."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_yaml(repo_root: Path, relative_path: str, data: dict[str, Any]) -> None:
    """Write a YAML fixture file."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _copy_schemas(repo_root: Path) -> None:
    """Copy marker and manifest schemas into a fixture repository."""
    schemas_dir = repo_root / "schemas"
    schemas_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(MARKER_SCHEMA_PATH, schemas_dir / MARKER_SCHEMA_PATH.name)
    shutil.copyfile(MANIFEST_SCHEMA_PATH, schemas_dir / MANIFEST_SCHEMA_PATH.name)


def _manifest() -> dict[str, Any]:
    """Return a compact schema-valid template-sync manifest."""
    return {
        "template_manifest": {
            "version": 2,
            "modules": [
                {"name": "baseline", "description": "Baseline files."},
                {"name": "agent-instructions", "description": "Agent instructions."},
                {
                    "name": "template-sync-support",
                    "description": "Template sync support.",
                },
                {"name": "markdown", "description": "Markdown files."},
            ],
            "path_mappings": [
                {"pattern": "README.md", "requires_all": ["baseline"]},
                {"pattern": "AGENTS.md", "requires_all": ["agent-instructions"]},
                {
                    "pattern": ".github/copilot-instructions.md",
                    "requires_all": ["agent-instructions"],
                },
                {
                    "pattern": ".template-sync/manifest.yml",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": ".template-sync/marker.yml",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": ".template-sync/scripts/**",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": "templates/adoption/**",
                    "requires_all": ["template-sync-support"],
                },
            ],
            "filtering": {
                "default_semantics": "AND",
                "requires_any_semantics": "OR",
                "path_matching": "most_specific_match_wins",
                "same_specificity_action": "union_modules",
                "unmapped_action": "surface_for_owner",
            },
            "notes": {
                "downstream_retention": "Fixture repositories keep marker state.",
            },
        }
    }


def _init_fixture_repo(repo_root: Path) -> None:
    """Create a small Git repository with bootstrap prerequisites."""
    _run_git(repo_root, "init")
    _copy_schemas(repo_root)
    _write_yaml(repo_root, ".template-sync/manifest.yml", _manifest())
    _write_text(
        repo_root,
        "templates/adoption/_TEMPLATE-ADOPTION-DIFFICULTIES.md",
        "# Adoption Difficulties Journal\n\n## Entries\n",
    )
    _write_text(repo_root, "README.md")
    _write_text(repo_root, ".template-sync/scripts/validate_marker.py")


def _run_bootstrap(repo_root: Path, *extra_args: str) -> str:
    """Run the bootstrap module entrypoint and return stdout."""
    stdout = io.StringIO()
    result = bootstrap.main(
        [
            "--repo-root",
            str(repo_root),
            "--source-repo",
            SOURCE_REPO,
            *extra_args,
        ],
        stdout=stdout,
    )
    assert result == 0
    return stdout.getvalue()


def _section(output: str, heading: str) -> str:
    """Return the Markdown section under ``heading``."""
    marker = f"## {heading}"
    start = output.index(marker) + len(marker)
    next_heading = output.find("\n## ", start)
    if next_heading == -1:
        return output[start:]
    return output[start:next_heading]


def _state_fixture(raw_json: str) -> str:
    """Frame raw fixture JSON independently of the production writer."""
    return f"{STATE_BEGIN}\n{raw_json}\n{STATE_END}\n"


def _run_bootstrap_process(
    repo_root: Path,
    *extra_args: str,
    python_flags: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    """Exercise the script's CLI and capture both diagnostic streams."""
    result = _run_process_bytes(
        [
            sys.executable,
            *python_flags,
            str(SCRIPT_PATH),
            "--repo-root",
            str(repo_root),
            "--draft-marker",
            "never",
            *extra_args,
        ],
    )
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode("utf-8", errors="backslashreplace"),
        result.stderr.decode("utf-8", errors="backslashreplace"),
    )


def _assert_cli_state_error(
    repo_root: Path,
    text: str,
    message: str,
    *,
    python_flags: tuple[str, ...] = (),
) -> None:
    """Require the same bounded diagnostic before any checklist write."""
    checklist = repo_root / CHECKLIST
    original = text.encode("utf-8")
    checklist.write_bytes(original)
    for options in ((), ("--write", "--update-existing-todo-state")):
        result = _run_bootstrap_process(repo_root, *options, python_flags=python_flags)
        assert result.returncode == 1
        assert "Traceback" not in result.stdout + result.stderr
        lines = (result.stdout + result.stderr).splitlines()
        assert len(lines) == 1
        assert lines[0].startswith("ERROR:")
        assert message in lines[0]
        assert checklist.read_bytes() == original


def _written_state(text: str) -> tuple[str, dict[str, Any]]:
    """Decode only the unindented generated block using independent framing."""
    lines = text.replace("\r\n", "\n")
    raw_json = lines.split(STATE_BEGIN + "\n", 1)[1].split("\n" + STATE_END, 1)[0]
    return raw_json, cast(dict[str, Any], json.loads(raw_json))


@pytest.mark.parametrize("checked", (False, True))
def test_documented_privacy_checkbox_does_not_add_a_ledger_row(
    tmp_path: Path, capsys: Any, checked: bool
) -> None:
    """Only structured state supplies the decision, even for the copied guide line."""
    privacy = bootstrap.first_adoption_state
    examples = []
    for guide in ("GETTING_STARTED_NEW_REPO.md", "GETTING_STARTED_EXISTING_REPO.md"):
        content = (REPO_ROOT / guide).read_text(encoding="utf-8")
        (example,) = [
            line
            for line in content.splitlines()
            if line.startswith("- [ ] ") and f"`{privacy.PRIVACY_KEY}`" in line
        ]
        assert "State: `not_yet_asked`." in example
        examples.append(example)
    first, second = examples
    assert first == second
    item = first.replace("[ ]", "[x]", 1) if checked else first
    _init_fixture_repo(tmp_path)
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        f"# Repository Initialization Checklist\n\n{item}\n",
    )

    assert (
        bootstrap.sync_candidates.main(
            ["--repo-root", str(tmp_path), "--ledger-only", "--first-adoption"]
        )
        == 0
    )
    report = capsys.readouterr().out
    assert report.count(privacy.PRIVACY_KEY) == 1
    assert "Status: unrecorded in structured state." in report
    assert "Confirm the maintainer's current decision." in report
    assert "If starting a new checkpoint, use `not_yet_asked`." in report
    assert "Keep affected work unfinalized" in report


def test_bootstrap_proposes_checkpoint_for_existing_checklist_without_it(
    tmp_path: Path,
) -> None:
    """A missing checkpoint is proposed before any explicitly scoped update."""
    _init_fixture_repo(tmp_path)
    privacy = bootstrap.first_adoption_state
    surrounding = "# Repository Initialization Checklist\n\nMaintainer-owned task.\n"
    old_state = bootstrap.state_block_text({"schema_version": 1, "decisions": []})
    original = f"{surrounding}\n{old_state}\n"
    _write_text(tmp_path, "_TODO-repo-init.md", original)
    todo = tmp_path / "_TODO-repo-init.md"

    preview = _run_bootstrap(tmp_path)
    assert "Status: unrecorded in structured state." in preview
    assert "Status: `not_yet_asked`." in preview
    assert todo.read_text(encoding="utf-8") == original
    _run_bootstrap(tmp_path, "--write")
    assert todo.read_text(encoding="utf-8") == original

    _run_bootstrap(tmp_path, "--write", "--update-existing-todo-state")
    updated = todo.read_text(encoding="utf-8")
    assert updated.startswith(surrounding)
    parsed = bootstrap.find_existing_state(updated)
    assert privacy.privacy_checkpoint(parsed.state) == privacy.default_privacy_checkpoint()
    assert sum(record["key"] == privacy.PRIVACY_KEY for record in parsed.state["decisions"]) == 1


@pytest.mark.parametrize(
    "status",
    (
        "not_yet_asked",
        "asked_and_deferred",
        "unavailable_manual_review_required",
        "resolved",
    ),
)
def test_privacy_checkpoint_reuses_the_same_state_in_all_views(
    tmp_path: Path, capsys: Any, status: str
) -> None:
    """Preflight, bootstrap, and persisted ledger reflect the maintainer's decision."""
    _init_fixture_repo(tmp_path)
    privacy = bootstrap.first_adoption_state
    record = privacy.default_privacy_checkpoint()
    record["status"] = status
    if status == "resolved":
        record.update(
            answer="reviewed",
            owner="maintainer",
            evidence="manual_content_review",
            dependent_file_status="reviewed",
        )
    state = {"schema_version": 1, "decisions": [record]}
    prose = (
        "# Repository Initialization Checklist\n\n"
        "Maintainer note about a public example at `examples/tile-game`.\n"
        f"- [x] `{privacy.PRIVACY_KEY}` Example checkbox without authority.\n"
    )
    _write_text(tmp_path, "_TODO-repo-init.md", prose + bootstrap.state_block_text(state))
    todo = tmp_path / "_TODO-repo-init.md"
    _write_text(tmp_path, "_ADOPTION-DIFFICULTIES.md", "Existing journal evidence.\n")
    _write_text(tmp_path, "README.md", "A public artifact changed after the prior review.\n")

    output = _run_bootstrap(tmp_path, "--write", "--update-existing-todo-state")
    assert f"Status: `{status}`." in output
    assert "review-intended-public-artifacts-for-private-context" in output
    updated = todo.read_text(encoding="utf-8")
    assert updated.startswith(prose)
    assert (tmp_path / "_ADOPTION-DIFFICULTIES.md").read_text(encoding="utf-8") == (
        "Existing journal evidence.\n"
    )
    decisions = bootstrap.decision_by_key(bootstrap.find_existing_state(updated).state)
    assert decisions[privacy.PRIVACY_KEY] == record

    for flags in (
        ["--preflight"],
        ["--ledger-only", "--first-adoption", "--write-ledger", "ledger.md"],
    ):
        assert bootstrap.sync_candidates.main(["--repo-root", str(tmp_path), *flags]) == 0
        report = capsys.readouterr().out
        assert report.count("## First-Adoption Privacy Review") == 1
        assert f"Status: `{status}`." in report
        assert "Example checkbox without authority" not in report
        if status == "resolved":
            assert "Confirm that the review covers the current intended public artifacts" in report
        else:
            assert "Keep affected work unfinalized" in report

    ledger = (tmp_path / "ledger.md").read_text(encoding="utf-8")
    assert ledger.count("## First-Adoption Privacy Review") == 1
    assert f"Status: `{status}`." in ledger
    if status == "resolved":
        corrected = bootstrap.find_existing_state(updated).state
        for index, decision in enumerate(corrected["decisions"]):
            if decision["key"] == privacy.PRIVACY_KEY:
                corrected["decisions"][index] = privacy.default_privacy_checkpoint()
                break
        todo.write_text(
            bootstrap.replace_or_append_state_block(updated, corrected),
            encoding="utf-8",
        )
        resumed = _run_bootstrap(tmp_path, "--write", "--update-existing-todo-state")
        assert "Status: `not_yet_asked`." in resumed
        assert "Status: `resolved`." not in resumed


@pytest.mark.parametrize(
    ("schema_version", "has_prior_privacy_block", "diagnostic"),
    (
        (1, False, "Invalid first-adoption privacy checkpoint."),
        (1, True, "Invalid first-adoption privacy checkpoint."),
        (
            "fictional-unsupported-version",
            False,
            "Unsupported bootstrap state schema_version.",
        ),
        (True, False, "Unsupported bootstrap state schema_version."),
    ),
    ids=(
        "invalid-privacy",
        "invalid-later-privacy",
        "unsupported-schema",
        "boolean-schema",
    ),
)
@pytest.mark.parametrize(
    ("bootstrap_mode", "flags"),
    (
        (True, ()),
        (True, ("--write", "--update-existing-todo-state")),
        (False, ("--preflight",)),
        (False, ("--ledger-only", "--first-adoption")),
        (False, ("--ledger-only", "--first-adoption", "--write-ledger", "ledger.md")),
    ),
)
def test_invalid_adoption_state_never_reaches_preview_or_write(
    tmp_path: Path,
    capsys: Any,
    bootstrap_mode: bool,
    flags: tuple[str, ...],
    schema_version: int | str,
    has_prior_privacy_block: bool,
    diagnostic: str,
) -> None:
    """Reject unsafe privacy or an unsupported state version without exposing inputs."""
    _init_fixture_repo(tmp_path)
    privacy = bootstrap.first_adoption_state
    record = privacy.default_privacy_checkpoint()
    if type(schema_version) is int and schema_version == 1:
        record["synthetic-private-field"] = "fictional-unsafe-value"
    state_json = json.dumps({"schema_version": schema_version, "decisions": [record]})
    raw = f"{bootstrap.BOOTSTRAP_STATE_BEGIN}\n{state_json}\n{bootstrap.BOOTSTRAP_STATE_END}\n"
    if has_prior_privacy_block:
        safe_state = {
            "schema_version": 1,
            "decisions": [privacy.default_privacy_checkpoint()],
        }
        raw = f"{bootstrap.state_block_text(safe_state)}\n\n{raw}"
    _write_text(tmp_path, "_TODO-repo-init.md", raw)
    todo = tmp_path / "_TODO-repo-init.md"
    original = todo.read_bytes()
    index_entries = _run_git(tmp_path, "ls-files", "--stage")
    status_args = ("status", "--porcelain=v1", "--untracked-files=all")
    original_status = _run_git(tmp_path, *status_args)
    entry_point = bootstrap.main if bootstrap_mode else bootstrap.sync_candidates.main
    printed = io.StringIO()

    with pytest.raises(SystemExit) as result:
        args = ["--repo-root", str(tmp_path), *flags]
        if bootstrap_mode:
            entry_point(args, stdout=printed)
        else:
            entry_point(args)

    assert result.value.code == 1
    captured = capsys.readouterr()
    assert printed.getvalue() == captured.out == ""
    assert captured.err == f"ERROR: {diagnostic}\n"
    assert todo.read_bytes() == original
    assert _run_git(tmp_path, "ls-files", "--stage") == index_entries
    assert _run_git(tmp_path, *status_args) == original_status
    assert not (tmp_path / "ledger.md").exists()
    assert not (tmp_path / "_ADOPTION-DIFFICULTIES.md").exists()
    assert not (tmp_path / ".template-sync" / "marker.yml").exists()


def test_fresh_bootstrap_reads_retained_source_review_without_writing_checklist(
    tmp_path: Path,
) -> None:
    """Read the operator's retained task through the normal bootstrap entry point."""
    adopter = tmp_path / "adopter"
    source = tmp_path / "template"
    state_dir = tmp_path / "operator-state"
    for directory in (adopter, source, state_dir):
        directory.mkdir()
    _init_fixture_repo(adopter)
    _write_text(adopter, "_TODO-repo-init.md", "# Maintainer notes\n\nPreserve these.\n")
    todo = adopter / "_TODO-repo-init.md"
    prior = todo.read_bytes()
    state = importlib.import_module("source_review_state")
    observation = state.ReviewObservation(
        source, adopter, SOURCE_REPO, None, None, None, "source is not a Git worktree", None
    )
    created = state.report_source_review(observation, state_dir, write=True, completed=True)
    assert any("verified on fresh read" in line for line in created)
    state_file = state_dir / state.STATE_FILENAME
    payload = state_file.read_bytes()
    result = _run_process_bytes(
        [
            sys.executable,
            "-B",
            str(SCRIPT_PATH),
            "--repo-root",
            str(adopter),
            "--source-review-state-dir",
            str(state_dir),
        ],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    output = result.stdout.decode("utf-8", errors="backslashreplace")
    assert "[ ] Review the selected local template source" in output
    assert "Reviewed commit: unset" in output
    assert "source is not a Git worktree" in output
    assert todo.read_bytes() == prior
    assert state_file.read_bytes() == payload


def test_bootstrap_refuses_resolved_source_review_for_wrong_task(tmp_path: Path) -> None:
    """A valid assertion does not make a misidentified retained task verified."""
    adopter, source, state_dir = (tmp_path / name for name in ("adopter", "source", "state"))
    for directory in (adopter, source, state_dir):
        directory.mkdir()
    _init_fixture_repo(adopter)
    state = importlib.import_module("source_review_state")
    sha = "a" * 40
    pending = state.ReviewObservation(source, adopter, SOURCE_REPO, None, None, sha, None, None)
    reviewed = state.ReviewObservation(
        source, adopter, SOURCE_REPO, sha, "explicit reviewed commit", sha, None, None
    )
    state.report_source_review(pending, state_dir, write=True, completed=True)
    assert any(
        "[x] Review" in line
        for line in state.report_source_review(reviewed, state_dir, write=True, completed=True)
    )
    state_file = state_dir / state.STATE_FILENAME
    payload = json.loads(state_file.read_bytes())
    (task,) = payload["tasks"].values()
    assert task["status"] == "resolved"
    payload["tasks"] = {"wrong-task": task}
    state_file.write_text(json.dumps(payload), encoding="utf-8")
    before = state_file.read_bytes()

    report = _run_bootstrap(adopter, "--source-review-state-dir", str(state_dir))

    assert "Source-review state unavailable or unverified." in report
    assert "[x] Review the selected local template source" not in report
    assert state_file.read_bytes() == before


@pytest.mark.parametrize("bootstrap_mode", [True, False])
def test_github_api_base_documents_and_requires_either_opt_in(
    bootstrap_mode: bool, capsys: Any
) -> None:
    """Both entry points disclose the live and offline modes and guard explicit routing."""
    entry_point = bootstrap.main if bootstrap_mode else bootstrap.sync_candidates.main
    with pytest.raises(SystemExit) as help_exit:
        entry_point(["--help"])
    assert help_exit.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "GitHub REST endpoint for --include-github-metadata" in help_text
    assert "target identification with --github-settings-evidence-stdin" in help_text

    args = ["--github-api-base", "https://git.example.com/api/v3"]
    if not bootstrap_mode:
        args.append("--preflight")
    with pytest.raises(SystemExit) as invalid_exit:
        entry_point(args)
    assert invalid_exit.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "ERROR: --github-api-base requires --include-github-metadata "
        "or --github-settings-evidence-stdin.\n"
    )


def test_default_mode_prints_artifacts_without_writing(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """The default bootstrap is a read-only report with proposed artifacts."""
    _init_fixture_repo(tmp_path)
    monkeypatch.setattr(
        bootstrap.first_adoption_checks,
        "default_pre_commit_prefix",
        lambda: ("pre-commit", "run", "--files"),
    )

    output = _run_bootstrap(tmp_path)

    assert "# First-Adoption Bootstrap Report" in output
    assert "## Proposed `_TODO-repo-init.md`" in output
    assert "## Proposed `_ADOPTION-DIFFICULTIES.md`" in output
    assert "## Draft `.template-sync/marker.yml`" in output
    assert "not written; default mode is read-only" in output
    assert "Status: `not_yet_asked`." in output
    assert "[pre-commit] `pre-commit run --files" in output
    assert "README.md" in _section(output, "Runnable Validation Plan")
    assert not (tmp_path / "_TODO-repo-init.md").exists()
    assert not (tmp_path / "_ADOPTION-DIFFICULTIES.md").exists()
    assert not (tmp_path / ".template-sync" / "marker.yml").exists()


def test_write_mode_creates_todo_and_journal_without_marker_by_default(
    tmp_path: Path,
) -> None:
    """Explicit write mode creates missing downstream-owned state idempotently."""
    _init_fixture_repo(tmp_path)

    output = _run_bootstrap(tmp_path, "--write")
    second_output = _run_bootstrap(tmp_path, "--write")

    todo_path = tmp_path / "_TODO-repo-init.md"
    journal_path = tmp_path / "_ADOPTION-DIFFICULTIES.md"
    assert "created" in output
    assert todo_path.is_file()
    assert journal_path.is_file()
    assert bootstrap.BOOTSTRAP_STATE_BEGIN in todo_path.read_text(encoding="utf-8")
    todo_text = todo_path.read_text(encoding="utf-8")
    assert todo_text.count("## First-Adoption Privacy Review") == 1
    state = bootstrap.find_existing_state(todo_text).state
    assert (
        sum(
            record["key"] == bootstrap.first_adoption_state.PRIVACY_KEY
            for record in state["decisions"]
        )
        == 1
    )
    assert "unchanged; existing checklist content was preserved" in second_output
    assert "unchanged; existing journal content was preserved" in second_output
    assert not (tmp_path / ".template-sync" / "marker.yml").exists()


def test_new_github_checklist_preview_and_write_show_all_setting_fields(tmp_path: Path) -> None:
    """Bootstrap uses the shared settings composer and writes only when requested."""
    _init_fixture_repo(tmp_path)
    _run_git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    todo_path = tmp_path / "_TODO-repo-init.md"

    preview = _run_bootstrap(tmp_path, "--draft-marker", "never")
    assert not todo_path.exists()
    _run_bootstrap(tmp_path, "--write", "--draft-marker", "never")

    todo = todo_path.read_text(encoding="utf-8")
    settings = _section(todo, "Manual GitHub Settings")
    assert settings in preview
    assert settings.count("\n- [ ] ") == 5
    assert settings.count("  - **Owner decision:**") == 5
    assert settings.count("  - **Remote state verified:**") == 5
    assert settings.count("  - **Manual action required:**") == 5
    assert settings.count("  - **Official documentation URL checked:**") == 5
    assert bootstrap.find_existing_state(todo).state is not None


@pytest.mark.parametrize(
    ("origin", "is_azure"),
    [
        (None, False),
        ("https://enterprise.example/owner/project.git", False),
        ("https://dev.azure.com/example/project/_git/repo", True),
    ],
)
def test_bootstrap_unknown_target_keeps_tasks_without_unscoped_evidence(
    tmp_path: Path, origin: str | None, is_azure: bool
) -> None:
    """New checklists keep the legacy options when GitHub applicability is undecided."""
    _init_fixture_repo(tmp_path)
    if origin is not None:
        _run_git(tmp_path, "remote", "add", "origin", origin)
    todo = tmp_path / "_TODO-repo-init.md"

    preview = _run_bootstrap(tmp_path, "--draft-marker", "never")
    assert not todo.exists()
    _run_bootstrap(tmp_path, "--draft-marker", "never", "--write")

    before = todo.read_bytes()
    settings = _section(todo.read_text(encoding="utf-8"), "Manual GitHub Settings")
    assert settings in preview
    assert settings.count("\n- [ ] ") == 5
    assert "**Remote state verified:**" not in settings
    assert ("identified Azure Repos target" in settings) is is_azure

    if origin is not None:
        _run_git(tmp_path, "remote", "remove", "origin")
    _run_git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    _run_bootstrap(tmp_path, "--draft-marker", "never", "--write")
    assert todo.read_bytes() == before


@pytest.mark.parametrize("resume", (False, True), ids=("new", "existing"))
@pytest.mark.parametrize(
    ("origin", "message"),
    [
        (None, "requires an identified GitHub target"),
        ("https://github.com/example/different.git", "does not match the adoption target"),
    ],
)
def test_bootstrap_unbound_github_evidence_leaves_managed_files_untouched(
    tmp_path: Path, monkeypatch: Any, capsys: Any, origin: str | None, message: str, resume: bool
) -> None:
    """Rejected evidence stops before creating or updating the managed files."""
    _init_fixture_repo(tmp_path)
    if origin is not None:
        _run_git(tmp_path, "remote", "add", "origin", origin)
    checklist = tmp_path / "_TODO-repo-init.md"
    flags = ["--github-settings-evidence-stdin", "--draft-marker", "never", "--write"]
    if resume:
        state = bootstrap.default_bootstrap_state(
            ledger_rows=(), marker_data=bootstrap.sync_candidates.empty_marker_data()
        )
        checklist.write_text(
            "# Maintainer checklist\n\nKeep this note.\n\n"
            + bootstrap.bootstrap_contract_section(state),
            encoding="utf-8",
        )
        flags.append("--update-existing-todo-state")
    before = checklist.read_bytes() if checklist.exists() else None
    monkeypatch.setattr(
        bootstrap,
        "perform_writes",
        lambda *args, **kwargs: pytest.fail("Rejected evidence reached writes."),
    )
    payload = json.dumps({"host": "github.com", "repository": "example/project", "settings": {}})
    with io.TextIOWrapper(io.BytesIO(payload.encode()), encoding="utf-8") as evidence:
        monkeypatch.setattr(sys, "stdin", evidence)
        with pytest.raises(SystemExit) as error:
            _run_bootstrap(tmp_path, *flags)

    assert error.value.code == 1
    diagnostic = capsys.readouterr().err
    assert message in diagnostic and "downstream Git remote" in diagnostic
    assert (checklist.read_bytes() if checklist.exists() else None) == before
    assert not (tmp_path / "_ADOPTION-DIFFICULTIES.md").exists()


def test_bootstrap_preview_keeps_owner_discussions_choice_separate_from_remote_state(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """An owner choosing enablement leaves a live link pending on observed disablement."""
    _init_fixture_repo(tmp_path)
    _run_git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    choice = next(row for row in state["decisions"] if row["key"] == "manual.github.discussions")
    choice.update(
        status=bootstrap.RESOLVED_STATUS,
        answer="Enable Discussions and add its live link",
        evidence="Maintainer choice 2026-06-03",
        owner="Maintainer",
        dependent_file_status="waiting for verification",
    )
    labels = next(row for row in state["decisions"] if row["key"] == "manual.github.labels")
    labels.update(
        status=bootstrap.DEFERRED_STATUS,
        answer="Postpone triage label",
        owner="Maintainer",
        notes="After the first issue arrives",
        dependent_file_status="issue template pending",
    )
    todo = tmp_path / "_TODO-repo-init.md"
    old_text = "# Repository Initialization Checklist\n\nMaintainer note.\n\n"
    old_text += bootstrap.bootstrap_contract_section(state)
    todo.write_text(old_text, encoding="utf-8")
    original = todo.read_bytes()
    candidates = bootstrap.sync_candidates
    original_discover = candidates.discover_repository_state

    def discover_with_disabled_discussions(**kwargs: Any) -> Any:
        assert kwargs["include_github_metadata"] is True
        discovery = original_discover(**{**kwargs, "include_github_metadata": False})
        observation = candidates.GitHubObservation(
            setting="discussions",
            value=False,
            observed=True,
            basis="rest",
            source="repository metadata",
            observed_at="2026-06-04T10:00:00Z",
        )
        metadata = candidates.GitHubMetadata(requested=True, observations=(observation,))
        return replace(discovery, github_metadata=metadata)

    monkeypatch.setattr(candidates, "discover_repository_state", discover_with_disabled_discussions)

    preview = _run_bootstrap(tmp_path, "--include-github-metadata", "--draft-marker", "never")

    settings = _section(preview, "Manual GitHub Settings")
    discussions = settings.split("- [ ] GitHub Discussions decision", 1)[1].split(
        "- [ ] Labels decision", 1
    )[0]
    assert (
        "**Owner decision:** Recorded choice. `Enable Discussions and add its live link`"
        in discussions
    )
    assert "**Remote state verified:** Discussions: `false` (disabled, observed)" in discussions
    assert "`2026-06-04T10:00:00Z`" in discussions
    assert "Keep that link pending until enablement is verified." in discussions
    assert "Recorded dependent status: `waiting for verification`." in discussions
    documentation = discussions.split("**Official documentation URL checked:**", 1)[1]
    assert "Unchecked." in documentation
    assert "2026-06-04" not in documentation
    labels = settings.split("- [ ] Labels decision", 1)[1].split("- [ ] Default branch", 1)[0]
    assert "Intentionally deferred. `Postpone triage label`" in labels
    assert "The recorded deferral stays pending until its trigger." in labels
    assert "`After the first issue arrives`" in labels
    assert "`issue template pending`" in labels

    docs_url = "https://docs.github.com/en/discussions?tool=webui"
    evidence = {
        "host": "github.com",
        "repository": "example/project",
        "settings": {
            "discussions": {
                "owner_confirmation": {
                    "setting": "discussions",
                    "value": True,
                    "actor": "Maintainer",
                    "confirmed_on": "2026-06-06",
                    "source": "Maintainer checked Discussions settings",
                },
                "documentation_check": {"url": docs_url, "checked_on": "2026-06-05"},
            }
        },
    }
    with io.TextIOWrapper(io.BytesIO(json.dumps(evidence).encode()), encoding="utf-8") as supplied:
        monkeypatch.setattr(sys, "stdin", supplied)
        checked_preview = _run_bootstrap(
            tmp_path,
            "--include-github-metadata",
            "--github-settings-evidence-stdin",
            "--draft-marker",
            "never",
        )
    checked = (
        _section(checked_preview, "Manual GitHub Settings")
        .split("- [ ] GitHub Discussions decision", 1)[1]
        .split("- [ ] Labels decision", 1)[0]
    )
    remote = next(line for line in checked.splitlines() if "**Remote state verified:**" in line)
    docs = next(
        line for line in checked.splitlines() if "**Official documentation URL checked:**" in line
    )
    assert "`repository metadata`" in remote
    assert "`2026-06-04T10:00:00Z`" in remote
    assert "Discussions: `false` (disabled, observed)" in remote
    assert "Owner confirmation for Discussions: `true`" in remote
    assert "date `2026-06-06`" in remote
    assert "source `Maintainer checked Discussions settings`." in remote
    assert "Observations differ. Keep affected work pending until reconciled." in remote
    action = next(line for line in checked.splitlines() if "**Manual action required:**" in line)
    assert "Keep that link pending until enablement is verified." in action
    assert docs_url not in remote and "2026-06-05" not in remote
    assert f"Checked `{docs_url}` on `2026-06-05`." in docs
    assert "2026-06-04" not in docs
    assert todo.read_bytes() == original


@pytest.mark.parametrize(
    ("status", "decision", "label", "deferred"),
    [
        (
            "unavailable_manual_review_required",
            "Review triage manually",
            "Unavailable. Manual review remains required.",
            False,
        ),
        ("asked_and_deferred", "Defer triage review", "Intentionally deferred.", True),
        ("resolved", "Skip triage label", "Recorded choice.", False),
    ],
)
def test_bootstrap_keeps_label_decision_status_and_dependent_work_distinct(
    tmp_path: Path, status: str, decision: str, label: str, deferred: bool
) -> None:
    """Unavailable, deferred, and explicit skip choices have distinct visible meanings."""
    _init_fixture_repo(tmp_path)
    _run_git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(), marker_data=bootstrap.sync_candidates.empty_marker_data()
    )
    labels = next(row for row in state["decisions"] if row["key"] == "manual.github.labels")
    labels.update(
        status=status,
        answer=decision,
        owner="Maintainer",
        notes="At template review",
        evidence="Maintainer adoption note",
        dependent_file_status="Leave triage metadata out",
    )
    todo = tmp_path / "_TODO-repo-init.md"
    todo.write_text(bootstrap.bootstrap_contract_section(state), encoding="utf-8")
    original = todo.read_bytes()

    preview = _run_bootstrap(tmp_path, "--draft-marker", "never")

    settings = _section(preview, "Manual GitHub Settings")
    task = settings.split("- [ ] Labels decision", 1)[1].split("- [ ] Default branch", 1)[0]
    owner, remote, action, _docs = [line for line in task.splitlines() if line.startswith("  - **")]
    assert f"**Owner decision:** {label} `{decision}`" in owner
    assert "**Remote state verified:** Labels: Unobserved (not requested)." in remote
    assert "Recorded owner: `Maintainer`." in action
    assert "Recorded action or trigger note: `At template review`." in action
    assert "Recorded dependent status: `Leave triage metadata out`." in action
    assert ("The recorded deferral stays pending until its trigger." in action) is deferred
    assert "Owner completion evidence:" not in action
    assert todo.read_bytes() == original


def test_local_discussions_template_edit_supplies_no_remote_evidence(tmp_path: Path) -> None:
    """A local link and owner intent leave live Discussions pending without host evidence."""
    _init_fixture_repo(tmp_path)
    _run_git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(), marker_data=bootstrap.sync_candidates.empty_marker_data()
    )
    decision = next(row for row in state["decisions"] if row["key"] == "manual.github.discussions")
    decision.update(
        status=bootstrap.RESOLVED_STATUS,
        answer="Enable Discussions and publish its link",
        evidence="Maintainer choice to enable",
        dependent_file_status="Link pending host verification",
    )
    todo = tmp_path / "_TODO-repo-init.md"
    todo.write_text(bootstrap.bootstrap_contract_section(state), encoding="utf-8")
    change = ".github/ISSUE_TEMPLATE/config.yml"
    _write_text(tmp_path, change, "blank_issues_enabled: true\n")
    _write_text(
        tmp_path,
        change,
        "contact_links:\n"
        "  - name: Discussions\n"
        "    url: https://github.com/example/project/discussions\n"
        "    about: Ask questions\n",
    )
    expected = {path: path.read_bytes() for path in (todo, tmp_path / change)}

    preview = _run_bootstrap(tmp_path, "--draft-marker", "never")

    settings = _section(preview, "Manual GitHub Settings")
    task = settings.split("- [ ] GitHub Discussions decision", 1)[1].split(
        "- [ ] Labels decision", 1
    )[0]
    owner, remote, action, _docs = [line for line in task.splitlines() if line.startswith("  - **")]
    assert "Recorded choice. `Enable Discussions and publish its link`" in owner
    assert "Unobserved (not requested). Manual review remains available." in remote
    assert "Keep that link pending until enablement is verified." in action
    assert "Recorded dependent status: `Link pending host verification`." in action
    assert "Owner completion evidence:" not in action
    assert {path: path.read_bytes() for path in expected} == expected


def test_bootstrap_ghes_accepts_evidence_without_live_lookup(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Bootstrap uses an explicit Enterprise Server target in offline evidence mode."""
    _init_fixture_repo(tmp_path)
    _run_git(tmp_path, "remote", "add", "origin", "https://git.example.test/example/project.git")

    def fail_lookup(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Offline settings evidence must not use live metadata lookup.")

    candidates = bootstrap.sync_candidates
    monkeypatch.setattr(candidates, "discover_github_metadata_with_gh", fail_lookup)
    monkeypatch.setattr(candidates, "discover_github_metadata_with_rest", fail_lookup)
    url = (
        "https://docs.github.com/en/enterprise-server@3.22/repositories/"
        "configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets"
    )
    evidence = {
        "host": "git.example.test",
        "repository": "example/project",
        "settings": {
            "branch_protection": {"documentation_check": {"url": url, "checked_on": "2026-06-07"}},
        },
    }
    with io.TextIOWrapper(io.BytesIO(json.dumps(evidence).encode()), encoding="utf-8") as supplied:
        monkeypatch.setattr(sys, "stdin", supplied)
        preview = _run_bootstrap(
            tmp_path,
            "--github-api-base",
            "https://git.example.test/api/v3",
            "--github-settings-evidence-stdin",
            "--draft-marker",
            "never",
        )
    settings = _section(preview, "Manual GitHub Settings")
    assert f"Checked `{url}` on `2026-06-07`." in settings
    assert "Select the deployed version in the [GitHub Enterprise Server documentation]" in settings
    assert not (tmp_path / "_TODO-repo-init.md").exists()


def test_bootstrap_supplied_evidence_is_written_only_into_new_visible_fields(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Explicit stdin populates the new proposal and leaves the existing state contract intact."""
    _init_fixture_repo(tmp_path)
    _run_git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    _write_text(tmp_path, ".local/maintainer-notes.txt", "Keep these unrelated bytes.\n")

    def files() -> dict[Path, bytes]:
        return {
            path.relative_to(tmp_path): path.read_bytes()
            for path in tmp_path.rglob("*")
            if path.is_file() and path.relative_to(tmp_path).parts[0] != ".git"
        }

    initial = files()
    literal_marker = bootstrap.BOOTSTRAP_STATE_BEGIN
    label_decision = {"choice": "Postpone triage", "source": f"An example: {literal_marker}"}
    evidence = {
        "host": "github.com",
        "repository": "example/project",
        "settings": {
            "labels": {
                "owner_decision": label_decision,
                "owner": "Maintainer",
                "action": (
                    "Review `triage` | backlog\nnext review\u2028later"
                    "\n```\n- [ ] Example task\n  - **Owner decision:** Sample text"
                ),
                "trigger": "After first adoption",
                "dependent_status": r'Issue template pending at C:\repo "example"',
                "documentation_check": {
                    "url": "https://docs.github.com/en/issues/using-labels-and-milestones-to-track-work/managing-labels",
                    "checked_on": "2026-06-07",
                },
            },
        },
    }
    todo = tmp_path / "_TODO-repo-init.md"
    flags = ("--github-settings-evidence-stdin", "--draft-marker", "never")
    baseline = _run_bootstrap(tmp_path, "--draft-marker", "never")
    baseline_state = bootstrap.find_existing_state(baseline).state
    assert baseline_state is not None
    with io.TextIOWrapper(io.BytesIO(json.dumps(evidence).encode()), encoding="utf-8") as settings:
        monkeypatch.setattr(sys, "stdin", settings)
        preview = _run_bootstrap(tmp_path, *flags)
    assert not todo.exists()
    assert files() == initial

    with io.TextIOWrapper(io.BytesIO(json.dumps(evidence).encode()), encoding="utf-8") as settings:
        monkeypatch.setattr(sys, "stdin", settings)
        _run_bootstrap(tmp_path, *flags, "--write")

    created = files()
    assert created.keys() - initial.keys() == {
        Path("_TODO-repo-init.md"),
        Path("_ADOPTION-DIFFICULTIES.md"),
    }
    assert {path: created[path] for path in initial} == initial

    content = todo.read_text(encoding="utf-8")
    fields = _section(content, "Manual GitHub Settings")
    assert fields in preview
    assert fields.count("\n- [ ] ") == 5
    owner_decision = next(
        line for line in fields.splitlines() if "Supplied owner decision:" in line
    )
    source = owner_decision.split("Source: ", 1)[1]
    assert "JSON-escaped literal" in source
    assert json.loads(source.split(chr(96), 2)[1]) == label_decision["source"]
    assert literal_marker not in fields and content.count(literal_marker) == 1
    action = next(line for line in fields.splitlines() if "Supplied action:" in line)
    assert "Review `triage` | backlog\\nnext review\\u2028later" in action
    assert "After first adoption" in action
    assert r'Issue template pending at C:\repo "example"' in action
    proposal = preview.split("## Proposed `_TODO-repo-init.md`", 1)[1].split(
        "## Proposed `_ADOPTION-DIFFICULTIES.md`", 1
    )[0]
    assert proposal.count("\n```") == 2
    assert "\n- [ ] Example task" not in proposal
    assert "\n  - **Owner decision:** Sample text" not in proposal
    items = bootstrap.sync_candidates.parse_todo_items(content)
    assert all(item.text != "Example task" for item in items)
    assert "2026-06-07" in fields
    state = bootstrap.find_existing_state(content).state
    assert state is not None
    assert state == baseline_state

    owner_notes = b"\nMaintainer-owned follow-up note.\n"
    todo.write_bytes(todo.read_bytes() + owner_notes)
    before = todo.read_bytes()
    before_resume = files()
    label_decision["choice"] = "Use a different plan"
    with io.TextIOWrapper(io.BytesIO(json.dumps(evidence).encode()), encoding="utf-8") as settings:
        monkeypatch.setattr(sys, "stdin", settings)
        _run_bootstrap(tmp_path, *flags, "--write", "--update-existing-todo-state")
    assert todo.read_bytes() == before
    assert files() == before_resume


def test_existing_todo_state_update_preserves_free_form_notes(tmp_path: Path) -> None:
    """The narrow TODO update path preserves Markdown outside the state block."""
    _init_fixture_repo(tmp_path)
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    state["decisions"][0]["status"] = bootstrap.RESOLVED_STATUS
    state["decisions"][0]["answer"] = "Owner chose to leave it disabled."
    state["decisions"][0]["evidence"] = "Maintainer note 2026-06-27"
    todo_text = "\n".join(
        [
            "# Repository Initialization Checklist",
            "",
            "Free-form note before the block.",
            "",
            bootstrap.bootstrap_contract_section(state),
            "",
            "Free-form note after the block.",
            "",
        ]
    )
    _write_text(tmp_path, "_TODO-repo-init.md", todo_text)

    _run_bootstrap(tmp_path, "--write", "--update-existing-todo-state", "--draft-marker", "never")

    updated = (tmp_path / "_TODO-repo-init.md").read_text(encoding="utf-8")
    parsed_state = bootstrap.find_existing_state(updated).state
    assert "Free-form note before the block." in updated
    assert "Free-form note after the block." in updated
    assert parsed_state is not None
    decisions = bootstrap.decision_by_key(parsed_state)
    decision = decisions["manual.github.private_vulnerability_reporting"]
    assert decision["status"] == bootstrap.RESOLVED_STATUS
    assert decision["answer"] == "Owner chose to leave it disabled."
    assert decision["evidence"] == "Maintainer note 2026-06-27"
    assert "manual.github.discussions" in decisions


@pytest.mark.parametrize("newline", (b"\n", b"\r\n", b"\r"))
def test_scoped_checklist_update_preserves_original_bytes(tmp_path: Path, newline: bytes) -> None:
    """Only the owned block changes, even when surrounding line endings differ."""
    _init_fixture_repo(tmp_path)
    privacy = bootstrap.first_adoption_state
    record = privacy.default_privacy_checkpoint()
    record["status"] = "asked_and_deferred"
    state = {"schema_version": 1, "decisions": [record]}
    block = bootstrap.state_block_text(state).encode().replace(b"\n", newline)
    prefix = "# Maintainer checklist\r\n\nPréface with a hard break.  \r\n\r\n".encode()
    suffix = b"\r\n\nNotes after the block.  \r\n"
    checklist = tmp_path / "_TODO-repo-init.md"
    checklist.write_bytes(prefix + block + suffix)
    journal = tmp_path / "notes/adoption-difficulties.md"
    journal.parent.mkdir()
    journal_text = b"# Existing journal\r\n\r\nMaintainer evidence.\r\n"
    journal.write_bytes(journal_text)
    args = ("--journal-path", "notes/adoption-difficulties.md")

    _run_bootstrap(tmp_path, *args)
    assert checklist.read_bytes() == prefix + block + suffix
    assert "updated bootstrap-owned structured state block only" in _run_bootstrap(
        tmp_path, *args, "--write", "--update-existing-todo-state"
    )
    updated = checklist.read_bytes()
    assert updated != prefix + block + suffix
    assert updated.startswith(prefix + bootstrap.BOOTSTRAP_STATE_BEGIN.encode() + newline)
    assert updated.endswith(bootstrap.BOOTSTRAP_STATE_END.encode() + suffix)
    assert "Status: `asked_and_deferred`." in _run_bootstrap(tmp_path, *args)
    assert journal.read_bytes() == journal_text
    assert "unchanged; structured state block was already current" in _run_bootstrap(
        tmp_path, *args, "--write", "--update-existing-todo-state"
    )
    assert checklist.read_bytes() == updated
    assert journal.read_bytes() == journal_text


def test_append_state_block_preserves_crlf_trailing_blank_lines() -> None:
    """A first owned block preserves every preexisting checklist byte."""
    state = {
        "schema_version": 1,
        "decisions": [bootstrap.first_adoption_state.default_privacy_checkpoint()],
    }
    original = "# Maintainer checklist\r\n\r\nFree-form note.  \r\n\r\n\r\n"

    updated = bootstrap.replace_or_append_state_block(original, state)

    assert updated.startswith(original + "## Bootstrap Durable State Contract\r\n")
    assert bootstrap.find_existing_state(updated).state == state


def test_append_state_block_preserves_trailing_note_spaces() -> None:
    """Appending the state block keeps rendering-significant trailing spaces."""
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    # Two trailing spaces form a Markdown hard line break and must survive.
    original = "# Repository Initialization Checklist\n\nFree-form note.  \n"

    updated = bootstrap.replace_or_append_state_block(original, state)

    assert updated.startswith("# Repository Initialization Checklist\n\nFree-form note.  \n\n")
    assert bootstrap.find_existing_state(updated).state is not None


@pytest.mark.skipif(os.name != "posix", reason="POSIX file creation mode")
def test_new_checklist_uses_ordinary_creation_mode(tmp_path: Path) -> None:
    """Publish the same permission bits as direct file creation under this umask."""
    reference = tmp_path / "ordinary"
    reference.write_text("sample\n", encoding="utf-8")
    checklist = tmp_path / CHECKLIST

    bootstrap.persist_checklist(checklist, "sample\n", expected_text=None)

    assert stat.S_IMODE(checklist.stat().st_mode) == stat.S_IMODE(reference.stat().st_mode)
    assert sorted(tmp_path.iterdir()) == sorted([checklist, reference])


def _fail_staging_cleanup(monkeypatch: Any, owned_parent: Path) -> OSError:
    """Clean the owned real staging directory, then inject its reported failure."""
    original = bootstrap.tempfile.TemporaryDirectory
    failure = OSError("owned cleanup failure")

    class CleanupFailure:
        """Delegate real owned staging and inject a failure after cleanup."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            """Require every delegated directory to remain inside the owned parent."""
            self.inner = original(*args, **kwargs)
            assert Path(self.inner.name).resolve().is_relative_to(owned_parent.resolve())

        def __enter__(self) -> str:
            """Return the real private staging directory."""
            return cast(str, self.inner.__enter__())

        def __exit__(self, *args: object) -> None:
            """Finish real cleanup before raising the owned synthetic failure."""
            self.inner.__exit__(*args)
            raise failure

    monkeypatch.setattr(bootstrap.tempfile, "TemporaryDirectory", CleanupFailure)
    return failure


@pytest.mark.parametrize("refresh", [False, True])
def test_cleanup_failure_reports_replacement_and_stops_later_writes(
    tmp_path: Path, monkeypatch: Any, refresh: bool
) -> None:
    """Report real committed checklist bytes and leave later operations unattempted."""
    checklist = tmp_path / CHECKLIST
    old_state = {"schema_version": 1, "decisions": []}
    old_text = "Owned note\n" + bootstrap.state_block_text(old_state) + "\n" if refresh else None
    if old_text is not None:
        checklist.write_bytes(old_text.encode())
    before = checklist.read_bytes() if checklist.exists() else None
    merged = {"schema_version": 1, "decisions": [], "owned_extension": "new"}
    inputs = SimpleNamespace(
        repo_root=tmp_path,
        todo_path=checklist,
        journal_path=tmp_path / "journal.md",
        marker_path=tmp_path / "marker.yml",
    )
    calls: list[str] = []

    def reject_later(**_kwargs: Any) -> str:
        """Reject either later writer if the failed checklist stage reaches it."""
        calls.append("unexpected later write")
        raise AssertionError("A later writer was attempted.")

    monkeypatch.setattr(bootstrap, "write_journal_if_requested", reject_later)
    monkeypatch.setattr(bootstrap, "write_draft_marker_if_requested", reject_later)
    failure = _fail_staging_cleanup(monkeypatch, tmp_path)
    with pytest.raises(bootstrap.FirstAdoptionBootstrapError) as observed:
        bootstrap.perform_writes(
            inputs=inputs,
            todo_text="New checklist",
            existing_todo_text=old_text,
            merged_state=merged,
            marker_text="owned marker\n",
            write=True,
            update_existing_todo_state=refresh,
            write_draft_marker=True,
            existing_state=bootstrap.find_existing_state(old_text or ""),
        )
    message = str(observed.value)
    assert "The checklist write completed, but staging cleanup failed:" in message
    assert "Journal and marker writes were not attempted." in message
    assert "owned cleanup failure" not in message
    assert isinstance(observed.value.__cause__, bootstrap.ChecklistCleanupError)
    assert observed.value.__cause__.__cause__ is failure
    assert calls == []
    assert not inputs.journal_path.exists() and not inputs.marker_path.exists()
    after = checklist.read_bytes()
    assert after != before
    if refresh:
        assert after.startswith(b"Owned note\n")
        _, decoded = _written_state(after.decode())
        assert decoded == merged
    else:
        assert after == b"New checklist\n"
    assert list(tmp_path.iterdir()) == [checklist]


@pytest.mark.parametrize("kind", ["io", "domain", "runtime", "cancellation"])
def test_cleanup_failure_preserves_the_primary_replacement_failure(
    tmp_path: Path, monkeypatch: Any, kind: str
) -> None:
    """Retain the original failure identity when cleanup also raises an OS error."""
    checklist = tmp_path / CHECKLIST
    primary_types: dict[str, type[BaseException]] = {
        "io": OSError,
        "domain": bootstrap.FirstAdoptionBootstrapError,
        "runtime": RuntimeError,
        "cancellation": KeyboardInterrupt,
    }
    primary_type = primary_types[kind]
    primary = primary_type("owned primary failure")
    root = LookupError("owned original root")
    prior_context = ValueError("owned original context")
    primary.__context__ = prior_context
    primary.add_note("owned original note")
    original_tracebacks: list[Any] = []

    def reject_replace(*_args: Any) -> None:
        """Raise the selected chained primary before any replacement."""
        try:
            raise primary from root
        except primary_type:
            original_tracebacks.append(primary.__traceback__)
            raise

    monkeypatch.setattr(bootstrap.os, "replace", reject_replace)
    cleanup = _fail_staging_cleanup(monkeypatch, tmp_path)
    with pytest.raises(primary_type) as observed:
        bootstrap.persist_checklist(checklist, "new", expected_text=None)
    assert observed.value is primary
    assert primary.__cause__ is root
    assert primary.__context__ is prior_context
    assert cleanup is not primary.__cause__
    assert primary.__notes__ == [
        "owned original note",
        "Checklist staging cleanup also failed: OSError: I/O error",
    ]
    trace = primary.__traceback__
    for _ in range(16):
        if trace is original_tracebacks[0]:
            break
        assert trace is not None
        trace = trace.tb_next
    else:
        pytest.fail("The original traceback frames were lost.")
    assert list(tmp_path.iterdir()) == []


def test_cleanup_failure_does_not_capture_an_unrelated_handled_exception(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Report committed cleanup failure even inside an unrelated caller handler."""
    checklist = tmp_path / CHECKLIST
    cleanup = _fail_staging_cleanup(monkeypatch, tmp_path)
    try:
        raise LookupError("owned unrelated caller context")
    except LookupError:
        with pytest.raises(bootstrap.ChecklistCleanupError) as observed:
            bootstrap.persist_checklist(checklist, "new", expected_text=None)
    assert observed.value.__cause__ is cleanup
    assert checklist.read_text(encoding="utf-8") == "new"


@pytest.mark.parametrize("refresh", [False, True])
@pytest.mark.parametrize("kind", ["io", "domain"])
def test_cleanup_secondary_context_reaches_the_real_command_error_boundary(
    tmp_path: Path, monkeypatch: Any, capsys: Any, refresh: bool, kind: str
) -> None:
    """Report safe secondary context through both write branches without raw notes."""
    _init_fixture_repo(tmp_path)
    checklist = tmp_path / CHECKLIST
    if refresh:
        checklist.write_text("Owned note\n", encoding="utf-8")
    before = checklist.read_bytes() if checklist.exists() else None
    root = LookupError("PRIVATE_ROOT_SENTINEL")
    primary = (
        OSError(13, "owned primary refusal", "PRIVATE_FILENAME_SENTINEL")
        if kind == "io"
        else bootstrap.FirstAdoptionBootstrapError("owned primary refusal")
    )
    primary.add_note("PRIVATE_PRIOR_NOTE_SENTINEL")
    primary.__dict__["_bootstrap_checklist_cleanup_context"] = "PRIVATE_FOREIGN_SENTINEL"

    def reject_replace(*_args: Any) -> None:
        """Keep the owned original chain independent of the cleanup fault."""
        raise primary from root

    monkeypatch.setattr(bootstrap.os, "replace", reject_replace)
    cleanup = _fail_staging_cleanup(monkeypatch, tmp_path)
    cleanup.filename = "PRIVATE_CLEANUP_FILENAME_SENTINEL"
    with pytest.raises(SystemExit) as observed:
        _run_bootstrap(
            tmp_path, "--write", "--update-existing-todo-state", "--draft-marker", "never"
        )
    assert observed.value.code == 1
    stderr = capsys.readouterr().err
    assert "owned primary refusal" in stderr
    assert "Checklist staging cleanup also failed: OSError: I/O error" in stderr
    assert "PRIVATE_" not in stderr
    assert primary.__cause__ is root
    assert primary.__notes__[0] == "PRIVATE_PRIOR_NOTE_SENTINEL"
    assert (checklist.read_bytes() if checklist.exists() else None) == before
    assert not (tmp_path / "_ADOPTION-DIFFICULTIES.md").exists()
    assert not (tmp_path / ".template-sync/marker.yml").exists()
    assert not list(tmp_path.glob(".bootstrap-*"))


def test_command_ignores_foreign_cleanup_attributes_and_unrelated_notes(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """A primary's arbitrary attributes or note prefixes must not become CLI output."""
    _init_fixture_repo(tmp_path)
    primary = bootstrap.FirstAdoptionBootstrapError("owned primary refusal")
    primary.add_note("Checklist staging cleanup also failed: PRIVATE_FOREIGN_NOTE")
    primary.__dict__["_bootstrap_checklist_cleanup_context"] = "PRIVATE_FOREIGN_ATTRIBUTE"

    def reject_replace(*_args: Any) -> None:
        """Fail before commit without any cleanup failure."""
        raise primary

    monkeypatch.setattr(bootstrap.os, "replace", reject_replace)
    with pytest.raises(SystemExit) as observed:
        _run_bootstrap(tmp_path, "--write", "--draft-marker", "never")
    assert observed.value.code == 1
    assert capsys.readouterr().err == "ERROR: owned primary refusal\n"
    assert not (tmp_path / CHECKLIST).exists()


def test_cleanup_context_cannot_be_reused_for_another_failure() -> None:
    """An owned carrier still applies only to its original failure or wrapper."""
    first = OSError("first owned failure")
    second = bootstrap.FirstAdoptionBootstrapError("second owned failure")
    context = bootstrap._ChecklistCleanupContext(first, "PRIVATE_FOREIGN_CONTEXT")
    assert bootstrap._format_checklist_failure(second, context) == "second owned failure"


def test_readonly_staging_is_removed_if_replacement_fails(tmp_path: Path, monkeypatch: Any) -> None:
    """Preserve the replacement error and clean up even a read-only staging file."""
    checklist = tmp_path / CHECKLIST
    checklist.write_text("before", encoding="utf-8")
    checklist.chmod(stat.S_IREAD)

    def reject_replace(pending: Path, target: Path) -> None:
        assert target == checklist
        assert not pending.stat().st_mode & stat.S_IWRITE
        raise PermissionError("cannot replace the checklist")

    monkeypatch.setattr(bootstrap.os, "replace", reject_replace)
    try:
        with pytest.raises(PermissionError, match="cannot replace the checklist"):
            bootstrap.persist_checklist(checklist, "after", expected_text="before")
        assert checklist.read_text(encoding="utf-8") == "before"
        assert list(tmp_path.iterdir()) == [checklist]
    finally:
        checklist.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_checklist_refresh_preserves_outside_bytes_and_recovers_from_replace_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Atomic updates keep mixed line endings and retain the file on a replace failure."""
    checklist = tmp_path / CHECKLIST
    prefix = b"# Adoption checklist\r\n\r\nOutside note  \r\n\n"
    suffix = b"\n\r\nAnother note \r\n"
    existing = prefix + _state_fixture('{"schema_version": 1}').rstrip().encode() + suffix
    checklist.write_bytes(existing)

    def fail_replace(_temp: Path, _target: Path) -> None:
        raise OSError("simulated replace failure")

    kwargs = {
        "todo_path": checklist,
        "todo_text": "",
        "existing_todo_text": existing.decode(),
        "merged_state": {"schema_version": 1, "maintainer_notes": "keep this"},
        "repo_root": tmp_path,
        "write": True,
        "update_existing_todo_state": True,
    }
    with monkeypatch.context() as patch:
        patch.setattr(bootstrap.os, "replace", fail_replace)
        with pytest.raises(bootstrap.FirstAdoptionBootstrapError, match="Unable to update"):
            bootstrap.write_todo_if_requested(**kwargs)
        assert checklist.read_bytes() == existing
        assert list(tmp_path.iterdir()) == [checklist]

    assert bootstrap.write_todo_if_requested(**kwargs) == (
        "updated bootstrap-owned structured state block only"
    )
    written = checklist.read_bytes()
    assert written.startswith(prefix) and written.endswith(suffix)
    assert b"keep this" in written


def test_checklist_refresh_preserves_an_edit_after_state_read(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """The real command refuses to overwrite a checklist edited after loading."""
    _init_fixture_repo(tmp_path)
    checklist = tmp_path / CHECKLIST
    original = b"# Existing adoption checklist\n"
    checklist.write_bytes(original)
    changed = original + b"\nA maintainer edit during refresh.\n"
    read_state = bootstrap.read_existing_todo_state

    def read_then_edit(path: Path) -> tuple[str | None, object]:
        snapshot: tuple[str | None, object] = read_state(path)
        checklist.write_bytes(changed)
        return snapshot

    monkeypatch.setattr(bootstrap, "read_existing_todo_state", read_then_edit)
    with pytest.raises(SystemExit) as error:
        bootstrap.main(["--repo-root", str(tmp_path), "--write", "--update-existing-todo-state"])
    assert error.value.code == 1
    assert "Checklist changed during bootstrap" in capsys.readouterr().err
    assert checklist.read_bytes() == changed


def test_find_existing_state_tolerates_end_marker_inside_json_value() -> None:
    """An end-marker string copied into a JSON value must not truncate parsing."""
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    target_key = state["decisions"][0]["key"]
    # A maintainer pastes the end-marker text into a free-form notes field.
    state["decisions"][0]["notes"] = f"see {bootstrap.BOOTSTRAP_STATE_END} here"
    todo_text = bootstrap.bootstrap_contract_section(state)

    parsed = bootstrap.find_existing_state(todo_text).state

    assert parsed is not None
    decisions = bootstrap.decision_by_key(parsed)
    assert decisions[target_key]["notes"] == f"see {bootstrap.BOOTSTRAP_STATE_END} here"


def test_state_framing_uses_physical_begin_line_and_json_value() -> None:
    """Inline notes and JSON strings do not change the framed block's boundaries."""
    state = {
        "schema_version": 1,
        "before": STATE_BEGIN,
        "after": STATE_END,
        "combined": f"{STATE_BEGIN}, {STATE_END}",
        "sentinel": "ordinary retained value",
    }
    before = f"Inline begin {STATE_BEGIN} in a note.\n"
    after = f"\nInline end {STATE_END} in a note.\n"
    block = f" \t{STATE_BEGIN}\n\n  {json.dumps(state)} \t{STATE_END}"
    text = before + block + after

    parsed = bootstrap.find_existing_state(text)

    assert parsed.state == state
    assert (parsed.start, parsed.end) == (len(before), len(before + block))
    assert bootstrap.find_existing_state(before + after).state is None

    updated = bootstrap.replace_or_append_state_block(text, state)
    assert updated.startswith(before + STATE_BEGIN + "\n")
    assert updated.endswith(after)
    generated_block = updated[len(before) : -len(after)]
    raw_json, written = _written_state(generated_block)
    assert written == state
    assert "<" not in raw_json and ">" not in raw_json
    assert r"\u003c" in raw_json and r"\u003e" in raw_json
    assert generated_block.count("-->") == 1


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (STATE_BEGIN, "begin marker is incomplete"),
        (f"{STATE_BEGIN}\n \t\n", "begin marker is incomplete"),
        (f"{STATE_BEGIN}\n{STATE_END}\n", "begin marker is incomplete"),
        (_state_fixture('{"schema_version": }'), "not valid JSON"),
        (f'{STATE_BEGIN}\n{{"schema_version": 1}}\n', "end marker is missing"),
        (
            _state_fixture('{"schema_version": 1}\nintervening text'),
            "has intervening text",
        ),
        (_state_fixture('{"schema_version": 1} {}'), "has intervening text"),
        (_state_fixture("[]"), "must contain a JSON object"),
    ],
)
def test_state_framing_errors(tmp_path: Path, text: str, message: str) -> None:
    """Malformed framing and a non-object payload report distinct domain errors."""
    _init_fixture_repo(tmp_path)
    with pytest.raises(bootstrap.FirstAdoptionBootstrapError, match=message):
        bootstrap.find_existing_state(text)
    _assert_cli_state_error(tmp_path, text, message)


@pytest.mark.parametrize(
    ("raw_json", "message"),
    [
        ('{"schema_version": 1, "schema_version": 1}', "name 'schema_version'."),
        (
            '{"schema_version": 1, "decisions": [{"answer": 1, "answer": 2, "key": "k"}]}',
            "name 'answer' in object with key 'k'.",
        ),
        (
            '{"schema_version": 1, "decisions": [{"key": "k", "status": "", "status": ""}]}',
            "name 'status' in object with key 'k'.",
        ),
        (
            '{"schema_version": 1, "key": "outer", "notes": {"value": 1, "value": 2}}',
            "name 'value'.",
        ),
        (
            '{"schema_version": 1, "key": "outer", "notes": {"key": "inner", "a": 1, "a": 2}}',
            "name 'a' in object with key 'inner'.",
        ),
        ('{"schema_version": true}', "Unsupported bootstrap state schema_version."),
        ('{"schema_version": 1.0}', "Unsupported bootstrap state schema_version."),
        (
            '{"schema_version": 1, "notes": ' + "[" * 1100 + "0" + "]" * 1100 + "}",
            "not valid JSON",
        ),
    ],
)
def test_strict_state_errors(tmp_path: Path, raw_json: str, message: str) -> None:
    """Strict parser failures also exit cleanly from both normal command modes."""
    _init_fixture_repo(tmp_path)
    text = _state_fixture(raw_json)
    with pytest.raises(bootstrap.FirstAdoptionBootstrapError) as raised:
        bootstrap.find_existing_state(text)
    assert message in str(raised.value)
    _assert_cli_state_error(tmp_path, text, message)


def test_valid_version_and_repeated_names_in_distinct_objects() -> None:
    """Version one and separate local object namespaces are valid."""
    text = _state_fixture('{"schema_version": 1, "a": {"x": 1}, "b": {"x": 2}}')
    assert bootstrap.find_existing_state(text).state == {
        "schema_version": 1,
        "a": {"x": 1},
        "b": {"x": 2},
    }


def test_state_integer_limit_in_separate_process(tmp_path: Path) -> None:
    """The command respects the process's explicit integer digit limit."""
    _init_fixture_repo(tmp_path)
    flags = ("-X", "int_max_str_digits=640")
    probe = _run_process_bytes(
        [
            sys.executable,
            *flags,
            "-c",
            "import sys; print(sys.get_int_max_str_digits())",
        ],
    )
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout in (b"640\n", b"640\r\n")
    effective_limit = int(probe.stdout)
    assert effective_limit == 640
    for digits in (effective_limit - 1, effective_limit):
        text = _state_fixture('{"schema_version": 1, "n": ' + "7" * digits + "}")
        (tmp_path / CHECKLIST).write_text(text, encoding="utf-8")
        result = _run_bootstrap_process(
            tmp_path, "--write", "--update-existing-todo-state", python_flags=flags
        )
        assert result.returncode == 0, result.stderr
        _, stored = _written_state((tmp_path / CHECKLIST).read_text(encoding="utf-8"))
        assert type(stored["n"]) is int
        assert stored["n"] == int("7" * digits)
    invalid = _state_fixture('{"schema_version": 1, "n": ' + "7" * (effective_limit + 1) + "}")
    _assert_cli_state_error(tmp_path, invalid, "not valid JSON", python_flags=flags)


@pytest.mark.parametrize(
    "status",
    [["resolved"], {"value": "resolved"}, [], {}, None, 7, False, "unexpected"],
)
def test_invalid_status_has_same_domain_error_everywhere(tmp_path: Path, status: Any) -> None:
    """Type validation keeps malformed statuses from leaking built-in exceptions."""
    decision = {"key": "k", "category": "custom", "question": "Q?", "status": status}
    state = {"schema_version": 1, "decisions": [decision]}
    message = f"Bootstrap decision k has unsupported status: {status!r}"

    with pytest.raises(bootstrap.FirstAdoptionBootstrapError) as normalized:
        bootstrap.normalize_decision(decision)
    with pytest.raises(bootstrap.FirstAdoptionBootstrapError) as merged:
        bootstrap.merge_bootstrap_state({"decisions": []}, state)
    assert str(normalized.value) == str(merged.value) == message

    _init_fixture_repo(tmp_path)
    _assert_cli_state_error(tmp_path, _state_fixture(json.dumps(state)), message)


def test_state_extensions_and_free_form_types_survive_cli_refresh(
    tmp_path: Path,
) -> None:
    """Exercise all free-form field and type combinations in one real write."""
    _init_fixture_repo(tmp_path)
    result = _run_bootstrap_process(tmp_path, "--write")
    assert result.returncode == 0, result.stderr
    checklist = tmp_path / CHECKLIST
    before = checklist.read_text(encoding="utf-8")
    visible_contract = before.split(STATE_BEGIN + "\n", 1)[0]
    assert "extension fields at the top level and on each decision" in visible_contract
    assert "Refresh keeps maintainer answers and annotations." in visible_contract
    assert "`asked_and_deferred` or `unavailable_manual_review_required` stay unresolved" in (
        visible_contract
    )
    assert "`not_yet_asked` to refresh eligible generated responses or empty answers" in (
        visible_contract
    )
    assert "The complete record is recognizable as tool-generated." in visible_contract
    assert "The record has no maintainer annotations." in visible_contract
    assert "The record has no extensions." in visible_contract
    _, state = _written_state(before)
    first = state["decisions"][0]
    assert list(first) == [
        "key",
        "category",
        "question",
        "status",
        "answer",
        "evidence",
        "owner",
        "updated_utc",
        "dependent_files",
        "dependent_file_status",
        "notes",
    ]
    first["follow_up_issue"] = "#42"
    state["maintainer_notes"] = "keep me"
    values: list[object] = [[1], {"nested": "v"}, 7, None, False]
    fields = (
        "answer",
        "evidence",
        "owner",
        "updated_utc",
        "dependent_file_status",
        "notes",
    )
    for index, value in enumerate(values):
        decision = {
            "key": f"custom.{index}",
            "category": "custom",
            "question": "Q?",
            "approved_by": "lead",
            **dict.fromkeys(fields, value),
        }
        normalized = bootstrap.normalize_decision(decision)
        assert normalized["status"] == "not_yet_asked"
        assert list(normalized)[-1] == "approved_by"
        for name in fields:
            assert normalized[name] == value and type(normalized[name]) is type(value)
        state["decisions"].append(decision)

    original_block = before.split(STATE_BEGIN + "\n", 1)[0]
    checklist.write_text(original_block + _state_fixture(json.dumps(state)), encoding="utf-8")
    options = ("--write", "--update-existing-todo-state")
    updated = _run_bootstrap_process(tmp_path, *options)
    assert updated.returncode == 0, updated.stderr
    assert "updated bootstrap-owned structured state block only" in updated.stdout
    _, written = _written_state(checklist.read_text(encoding="utf-8"))
    assert written["maintainer_notes"] == "keep me"
    assert written["decisions"][0]["follow_up_issue"] == "#42"
    by_key = {decision["key"]: decision for decision in written["decisions"]}
    for index, value in enumerate(values):
        record = by_key[f"custom.{index}"]
        assert record["approved_by"] == "lead"
        for name in fields:
            assert record[name] == value and type(record[name]) is type(value)

    updated_bytes = checklist.read_bytes()
    repeated = _run_bootstrap_process(tmp_path, *options)
    assert repeated.returncode == 0, repeated.stderr
    assert "structured state block was already current" in repeated.stdout
    assert checklist.read_bytes() == updated_bytes


def test_generated_module_answer_tracks_current_marker(tmp_path: Path) -> None:
    """Refresh actual checklist bytes for recorded, empty, and withdrawn selections."""
    _init_fixture_repo(tmp_path)
    _run_bootstrap(tmp_path, "--write", "--draft-marker", "never")
    checklist = tmp_path / CHECKLIST
    marker_path = ".template-sync/marker.yml"
    refresh_args = (
        "--write",
        "--update-existing-todo-state",
        "--draft-marker",
        "never",
    )
    key = "template_sync.included_modules"
    for modules, expected in [
        (
            ["baseline", "agent-instructions"],
            (
                "resolved",
                "Recorded modules: agent-instructions, baseline",
                marker_path,
                "recorded",
            ),
        ),
        ([], ("resolved", "Recorded modules: []", marker_path, "recorded")),
        (
            ["markdown"],
            ("resolved", "Recorded modules: markdown", marker_path, "recorded"),
        ),
        (None, ("not_yet_asked", "", "", "not_finalized")),
    ]:
        if modules is None:
            (tmp_path / marker_path).unlink()
        else:
            _write_yaml(
                tmp_path,
                marker_path,
                {
                    "template_sync": {
                        "source_repo": SOURCE_REPO,
                        "included_modules": modules,
                    }
                },
            )
        output = _run_bootstrap(tmp_path, *refresh_args)
        assert "updated bootstrap-owned structured state block only" in output
        _, state = _written_state(checklist.read_text(encoding="utf-8"))
        decision = next(record for record in state["decisions"] if record["key"] == key)
        assert (
            tuple(
                decision[name] for name in ("status", "answer", "evidence", "dependent_file_status")
            )
            == expected
        )
        before = checklist.read_bytes()
        assert "structured state block was already current" in _run_bootstrap(
            tmp_path, *refresh_args
        )
        assert checklist.read_bytes() == before


def _protected_row(path: str, decision: str, mode: str, reason: str, requires_decision: str) -> Any:
    """Build an explicit protected ledger row for response and reporting tests."""
    return bootstrap.sync_candidates.LedgerRow(
        path=path,
        manifest_modules="baseline",
        decision=decision,
        reason=reason,
        protected_file="Yes",
        requires_maintainer_decision=requires_decision,
        adoption_mode=mode,
        todo_link="",
        validation_commands="",
    )


@pytest.mark.parametrize(
    ("specifications", "expected_label", "expected_mode"),
    [
        (
            (("TAKE", "tailored"),),
            "protected decision: TAKE",
            "tailored (authorized protected-file decision)",
        ),
        (
            (("MERGE", "minimal-preservation"),),
            "protected decision: MERGE",
            "minimal-preservation (protected-file decision)",
        ),
        (
            (("REMOVE-LOCAL", None),),
            "protected decision: REMOVE-LOCAL",
            "not applicable (authorized removal)",
        ),
        ((("SKIP", None),), "protected decision: SKIP", "not applicable"),
        (
            (("TAKE", "tailored"), ("MERGE", "minimal-preservation")),
            "protected decision: TAKE, MERGE",
            (
                "tailored (authorized protected-file decision); "
                "minimal-preservation (protected-file decision)"
            ),
        ),
    ],
)
def test_real_annotated_mode_producer_survives_persistence_obsolete_refresh_and_restoration(
    tmp_path: Path,
    monkeypatch: Any,
    specifications: tuple[tuple[str, str | None], ...],
    expected_label: str,
    expected_mode: str,
) -> None:
    """Bridge actual modes to real writes with independent literal state and byte oracles."""
    _init_fixture_repo(tmp_path)
    path = "AGENTS.md"
    decisions = tuple(
        bootstrap.sync_candidates.ProtectedFileDecision(
            path=path,
            decision=decision,
            adoption_mode=mode,
            authorization_basis="Owned fixture authorization",
            authorized_scope=path,
            tailored_authorization_basis="Owned tailored fixture authorization",
            reason="Owned fixture reason",
        )
        for decision, mode in specifications
    )
    actual_mode = bootstrap.sync_candidates.protected_decision_adoption_mode(decisions)
    actual_label = "protected decision: " + ", ".join(item.decision for item in decisions)
    original_rows = (
        _protected_row(path, actual_label, actual_mode, "first row", "No"),
        _protected_row(path, "protected decision: SKIP", "plain mode", "last row", "No"),
    )
    rows: tuple[Any, ...] = original_rows
    monkeypatch.setattr(bootstrap.sync_candidates, "build_adoption_ledger_rows", lambda **_: rows)
    expected = {
        "key": "protected_file_authorization:AGENTS.md",
        "category": "protected_file_authorization",
        "question": (
            "Does the maintainer authorize the selected action for AGENTS.md? "
            f"Ledger rows in source order: {expected_label} (adoption mode: {expected_mode}; "
            "reason: first row); protected decision: SKIP "
            "(adoption mode: plain mode; reason: last row)."
        ),
        "status": "resolved",
        "answer": "Recorded in the template adoption ledger.",
        "owner": "",
        "evidence": "Template Adoption Ledger",
        "dependent_files": ["AGENTS.md"],
        "dependent_file_status": "recorded",
        "updated_utc": "",
        "notes": "",
    }
    flags = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    _run_bootstrap(tmp_path, *flags)
    checklist = tmp_path / CHECKLIST
    _, first_state = _written_state(checklist.read_text(encoding="utf-8"))
    assert (
        next(item for item in first_state["decisions"] if item["key"] == expected["key"])
        == expected
    )
    note = "Owned free-form note.\n\n"
    checklist.write_bytes(note.encode() + checklist.read_bytes())

    rows = ()
    _run_bootstrap(tmp_path, *flags)
    obsolete_bytes = checklist.read_bytes()
    assert obsolete_bytes.startswith(note.encode())
    _, obsolete_state = _written_state(obsolete_bytes.decode())
    assert all(item["key"] != expected["key"] for item in obsolete_state["decisions"])
    assert obsolete_state == {
        **first_state,
        "decisions": [item for item in first_state["decisions"] if item["key"] != expected["key"]],
    }
    _run_bootstrap(tmp_path, *flags)
    assert checklist.read_bytes() == obsolete_bytes

    rows = original_rows
    _run_bootstrap(tmp_path, *flags)
    restored_bytes = checklist.read_bytes()
    assert restored_bytes.startswith(note.encode())
    _, restored = _written_state(restored_bytes.decode())
    assert (
        next(item for item in restored["decisions"] if item["key"] == expected["key"]) == expected
    )
    _run_bootstrap(tmp_path, *flags)
    assert checklist.read_bytes() == restored_bytes


@pytest.mark.parametrize(
    "answer",
    [
        "Recorded modules: agent-instructions, baseline (owner confirmation)",
        "Recorded modules: baseline, agent-instructions",
        "Recorded modules: agent-instructions, agent-instructions",
        "Recorded modules: agent-instructions,  baseline",
        "Recorded modules: baseline\n",
        "Recorded modules : baseline",
        "Recorded modules: none",
        "Recorded modules: ",
        False,
        0,
        None,
        [],
        {},
    ],
)
def test_refresh_preserves_noncanonical_module_answers(answer: Any) -> None:
    """Require a canonical whole answer before replacing any response field."""
    marker = bootstrap.sync_candidates.empty_marker_data()
    key = "template_sync.included_modules"
    previous = {
        "key": key,
        "category": "template_sync_state",
        "question": "Which manifest modules should this repository retain?",
        "status": "not_yet_asked",
        "answer": answer,
        "evidence": "maintainer evidence",
        "owner": "",
        "updated_utc": "",
        "dependent_files": [".template-sync/marker.yml"],
        "dependent_file_status": "maintainer recorded",
        "notes": "",
    }
    defaults = bootstrap.default_bootstrap_state(
        ledger_rows=(), marker_data=marker, marker_present=True
    )
    refreshed = bootstrap.merge_bootstrap_state(defaults, {"decisions": [previous]})
    decision = next(record for record in refreshed["decisions"] if record["key"] == key)
    assert decision == previous
    assert type(decision["answer"]) is type(answer)


@pytest.mark.parametrize(
    ("status", "rendered_status"),
    [
        ("asked_and_deferred", "asked and deferred"),
        (
            "unavailable_manual_review_required",
            "unavailable through current safe tooling / manual review required",
        ),
    ],
)
@pytest.mark.parametrize(
    "answer",
    (
        "",
        "Recorded in template_sync.protected_file_decisions.",
        "Recorded in the template adoption ledger.",
        "Owner recorded a manual decision.",
    ),
)
@pytest.mark.parametrize("with_marker", (True, False), ids=("exact-marker", "all-No-ledger"))
def test_protected_response_waits_for_reset_despite_eligible_input(
    tmp_path: Path,
    monkeypatch: Any,
    status: str,
    rendered_status: str,
    answer: str,
    with_marker: bool,
) -> None:
    """Keep the complete response and active disposition until the maintainer resets."""
    _init_fixture_repo(tmp_path)
    path = "AGENTS.md"
    key = f"protected_file_authorization:{path}"
    prompt = f"- [ ] Does the maintainer authorize the selected action for `{path}`?"
    suppressed = f"\n- `{path}`\n"
    marker_path = ".template-sync/marker.yml"
    ledger_answer = "Recorded in the template adoption ledger."
    if not with_marker:
        rows = (_protected_row(path, "SKIP", "minimal-preservation", "all-No row", "No"),)
        monkeypatch.setattr(
            bootstrap.sync_candidates, "build_adoption_ledger_rows", lambda **_: rows
        )
    output = _run_bootstrap(tmp_path, "--write", "--draft-marker", "never")
    if with_marker:
        _write_yaml(
            tmp_path,
            marker_path,
            {
                "template_sync": {
                    "source_repo": SOURCE_REPO,
                    "included_modules": ["agent-instructions", "baseline"],
                    "protected_file_decisions": [
                        {
                            "path": path,
                            "decision": "MERGE",
                            "adoption_mode": "minimal-preservation",
                            "authorization_basis": "Maintainer gave explicit permission.",
                            "authorized_scope": "AGENTS.md only.",
                        }
                    ],
                }
            },
        )
    checklist = tmp_path / CHECKLIST
    text = checklist.read_text(encoding="utf-8")
    _, state = _written_state(text)
    prefix = text.split(STATE_BEGIN + "\n", 1)[0]
    old = next(record for record in state["decisions"] if record["key"] == key)
    if not with_marker:
        assert not (tmp_path / marker_path).exists()
        fields = ("status", "answer", "evidence", "dependent_file_status")
        assert tuple(old[field] for field in fields) == (
            "resolved",
            ledger_answer,
            "Template Adoption Ledger",
            "recorded",
        )
        protected = _section(output, "Protected-File Authorization Questions")
        assert prompt not in protected
        assert suppressed in protected
    original_response = {
        "status": status,
        "answer": answer,
        "evidence": {"note": "keep this evidence"},
        "dependent_file_status": False,
    }
    annotations = {
        "owner": ["maintainer"],
        "updated_utc": None,
        "notes": {"kept": True},
        "dependent_files": ["AGENTS.md", "README.md"],
        "follow_up_issue": 42,
    }
    old.update(original_response)
    old.update(annotations)
    checklist.write_text(prefix + _state_fixture(json.dumps(state)), encoding="utf-8")
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    output = _run_bootstrap(tmp_path, *refresh)
    _, first = _written_state(checklist.read_text(encoding="utf-8"))
    kept = next(record for record in first["decisions"] if record["key"] == key)
    assert {name: kept[name] for name in original_response} == original_response
    assert kept["dependent_file_status"] is False
    assert {name: kept[name] for name in annotations} == annotations
    active = _section(output, "Active Owner Questions And Blocked State")
    (active_line,) = [line for line in active.splitlines() if f"`{key}`" in line]
    assert f"Status: `{rendered_status}`" in active_line
    protected = _section(output, "Protected-File Authorization Questions")
    (prompt_line,) = [line for line in protected.splitlines() if line.startswith(prompt)]
    assert f"Status: `{rendered_status}`" in prompt_line
    assert suppressed not in protected

    kept["status"] = "not_yet_asked"
    checklist.write_text(prefix + _state_fixture(json.dumps(first)), encoding="utf-8")
    output = _run_bootstrap(tmp_path, *refresh)
    _, second = _written_state(checklist.read_text(encoding="utf-8"))
    resolved = next(record for record in second["decisions"] if record["key"] == key)
    if answer == "Owner recorded a manual decision.":
        assert {name: resolved[name] for name in original_response} == {
            **original_response,
            "status": "not_yet_asked",
        }
        assert {name: resolved[name] for name in annotations} == annotations
        assert prompt in _section(output, "Protected-File Authorization Questions")
        return
    expected_answer = (
        "Recorded in template_sync.protected_file_decisions." if with_marker else ledger_answer
    )
    assert {name: resolved[name] for name in original_response} == {
        "status": "resolved",
        "answer": expected_answer,
        "evidence": {"note": "keep this evidence"},
        "dependent_file_status": "authorized" if with_marker else "recorded",
    }
    assert {name: resolved[name] for name in annotations} == annotations
    protected = _section(output, "Protected-File Authorization Questions")
    assert prompt not in protected
    assert suppressed in protected


def test_overlapping_protected_rows_resume_one_question() -> None:
    """A later requiring row reopens one previously ledger-resolved record."""
    path = "docs/rules.md"
    first = _protected_row(path, "SKIP", "minimal-preservation", "row A", "No")
    second = _protected_row(path, "DEFER", "tailored", "row B", "Yes")
    marker = bootstrap.sync_candidates.empty_marker_data()
    first_state = bootstrap.default_bootstrap_state(ledger_rows=(first,), marker_data=marker)
    key = "protected_file_authorization:docs/rules.md"
    response_fields = ("status", "answer", "evidence", "dependent_file_status")
    first_decision = next(record for record in first_state["decisions"] if record["key"] == key)
    assert tuple(first_decision[name] for name in response_fields) == (
        "resolved",
        "Recorded in the template adoption ledger.",
        "Template Adoption Ledger",
        "recorded",
    )
    first_report = bootstrap.format_filtered_protected_questions(
        ledger_rows=(first,), state=first_state
    )
    assert first_report.count("`docs/rules.md`") == 1
    assert "No unresolved protected-file authorization questions remain." in first_report

    new_defaults = bootstrap.default_bootstrap_state(
        ledger_rows=(first, second), marker_data=marker
    )
    updated = bootstrap.merge_bootstrap_state(new_defaults, first_state)
    matches = [record for record in updated["decisions"] if record["key"] == key]
    assert len(matches) == 1
    assert matches[0]["question"] == (
        "Does the maintainer authorize the selected action for docs/rules.md? "
        "Ledger rows in source order: SKIP (adoption mode: minimal-preservation; reason: row A); "
        "DEFER (adoption mode: tailored; reason: row B)."
    )
    assert tuple(matches[0][name] for name in response_fields) == (
        "not_yet_asked",
        "",
        "",
        "not_finalized",
    )
    report = bootstrap.format_filtered_protected_questions(
        ledger_rows=(first, second), state=updated
    )
    assert report.count("`docs/rules.md`") == 1
    assert report.count("- [ ]") == 1
    assert "row A" in report and "row B" in report


def test_checklist_refresh_separates_ledger_changes_from_marker_withdrawal(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Exercise the real command with separately controlled ledger and marker inputs."""
    _init_fixture_repo(tmp_path)
    path = ".github/instructions/python.instructions.md"
    key = f"protected_file_authorization:{path}"
    marker_path = ".template-sync/marker.yml"
    all_no = (_protected_row(path, "SKIP", "minimal-preservation", "all-No row", "No"),)
    requires_decision = _protected_row(path, "DEFER", "tailored", "requiring row", "Yes")
    rows: tuple[Any, ...] = all_no
    monkeypatch.setattr(bootstrap.sync_candidates, "build_adoption_ledger_rows", lambda **_: rows)
    marker: dict[str, Any] = {
        "source_repo": SOURCE_REPO,
        "included_modules": ["agent-instructions", "baseline", "python"],
    }
    authorization = [
        {
            "path": path,
            "decision": "MERGE",
            "adoption_mode": "minimal-preservation",
            "authorization_basis": "Maintainer gave explicit permission.",
            "authorized_scope": "Python guide only.",
        }
    ]
    marker["protected_file_decisions"] = authorization
    _write_yaml(tmp_path, marker_path, {"template_sync": marker})
    checklist = tmp_path / CHECKLIST
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    fields = ("status", "answer", "evidence", "dependent_file_status")
    prompt = f"- [ ] Does the maintainer authorize the selected action for `{path}`?"

    def assert_response(
        expected: tuple[str, ...], *, active: bool, command: str
    ) -> tuple[str, dict[str, Any]]:
        output = _run_bootstrap(tmp_path, *refresh)
        assert command in output
        text = checklist.read_text(encoding="utf-8")
        _, state = _written_state(text)
        (decision,) = [item for item in state["decisions"] if item["key"] == key]
        assert tuple(decision[field] for field in fields) == expected
        section = _section(output, "Protected-File Authorization Questions")
        assert (prompt in section) is active
        assert section.count(f"`{path}`") == 1
        return text, state

    text, _ = assert_response(
        (
            "resolved",
            "Recorded in template_sync.protected_file_decisions.",
            marker_path,
            "authorized",
        ),
        active=False,
        command="created",
    )
    note = f"An ordinary note refers to the text {STATE_BEGIN} inline.\n\n"
    checklist.write_text(note + text, encoding="utf-8")

    del marker["protected_file_decisions"]
    _write_yaml(tmp_path, marker_path, {"template_sync": marker})
    ledger_response = (
        "resolved",
        "Recorded in the template adoption ledger.",
        "Template Adoption Ledger",
        "recorded",
    )
    text, _ = assert_response(ledger_response, active=False, command="updated bootstrap-owned")
    assert text.startswith(note)
    first = checklist.read_bytes()
    assert_response(
        ledger_response, active=False, command="structured state block was already current"
    )
    assert checklist.read_bytes() == first

    marker["protected_file_decisions"] = authorization
    _write_yaml(tmp_path, marker_path, {"template_sync": marker})
    rows = (*all_no, requires_decision)
    pending = ("not_yet_asked", "", "", "not_finalized")
    text, state = assert_response(pending, active=True, command="updated bootstrap-owned")
    assert text.startswith(note)
    assert "all-No row" in text and "requiring row" in text

    historical = next(item for item in state["decisions"] if item["key"] == key)
    historical.update(
        status="resolved",
        answer="Recorded in template_sync.protected_file_decisions.",
        evidence=marker_path,
        dependent_file_status="authorized",
    )
    prefix = text.split(STATE_BEGIN + "\n", 1)[0]
    checklist.write_text(prefix + _state_fixture(json.dumps(state)), encoding="utf-8")
    del marker["protected_file_decisions"]
    _write_yaml(tmp_path, marker_path, {"template_sync": marker})
    assert_response(pending, active=True, command="updated bootstrap-owned")


def test_refresh_keeps_exact_and_wildcard_ledger_questions_separate(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Exercise the CLI with exact and grouped wildcard rows in one ledger."""
    _init_fixture_repo(tmp_path)
    marker_path = ".template-sync/marker.yml"
    python = ".github/instructions/python.instructions.md"
    terraform = ".github/instructions/terraform.instructions.md"
    instructions = ".github/instructions/*.md"
    cursor = ".cursor/rules/*.mdc"
    rows = (
        _protected_row(python, "SKIP", "minimal-preservation", "Python row", "No"),
        _protected_row(terraform, "DEFER", "tailored", "Terraform row", "Yes"),
        _protected_row(instructions, "SKIP", "minimal-preservation", "Instruction row", "No"),
        _protected_row(cursor, "DEFER", "minimal-preservation", "Cursor row one", "No"),
        _protected_row(cursor, "DEFER", "tailored", "Cursor row two", "Yes"),
    )
    monkeypatch.setattr(bootstrap.sync_candidates, "build_adoption_ledger_rows", lambda **_: rows)
    _write_yaml(
        tmp_path,
        marker_path,
        {
            "template_sync": {
                "source_repo": SOURCE_REPO,
                "included_modules": ["agent-instructions", "baseline", "python", "terraform"],
                "protected_file_decisions": [
                    {
                        "path": python,
                        "decision": "MERGE",
                        "adoption_mode": "minimal-preservation",
                        "authorization_basis": "Maintainer approved the Python guide.",
                        "authorized_scope": "Python guide only.",
                    }
                ],
            }
        },
    )
    checklist = tmp_path / CHECKLIST
    fields = ("status", "answer", "evidence", "dependent_file_status")
    pending = ("not_yet_asked", "", "", "not_finalized")
    expected = {
        python: (
            "resolved",
            "Recorded in template_sync.protected_file_decisions.",
            marker_path,
            "authorized",
        ),
        terraform: pending,
        instructions: (
            "resolved",
            "Recorded in the template adoption ledger.",
            "Template Adoption Ledger",
            "recorded",
        ),
        cursor: pending,
    }

    def check(output: str) -> tuple[str, dict[str, Any]]:
        text = checklist.read_text(encoding="utf-8")
        raw, state = _written_state(text)
        protected = _section(output, "Protected-File Authorization Questions")
        for path, response in expected.items():
            key = f"protected_file_authorization:{path}"
            (decision,) = [item for item in state["decisions"] if item["key"] == key]
            assert tuple(decision[name] for name in fields) == response
            rendered_path = f"`{path}`"
            assert protected.count(rendered_path) == 1
            prompt = f"- [ ] Does the maintainer authorize the selected action for {rendered_path}?"
            assert (prompt in protected) is (response == pending)
            if path == cursor:
                assert decision["question"] == (
                    "Does the maintainer authorize the selected action for .cursor/rules/*.mdc? "
                    "Ledger rows in source order: DEFER (adoption mode: minimal-preservation; "
                    "reason: Cursor row one); DEFER (adoption mode: tailored; reason: Cursor row two)."
                )
        return raw, state

    flags = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    raw, generated = check(_run_bootstrap(tmp_path, *flags))
    fresh_bytes = checklist.read_bytes()
    protected_keys = {f"protected_file_authorization:{path}" for path in expected}
    for decision in generated["decisions"]:
        if decision["key"] in protected_keys:
            decision.update(zip(fields, pending, strict=True))
    text = checklist.read_text(encoding="utf-8")
    checklist.write_text(text.replace(raw, json.dumps(generated), 1), encoding="utf-8", newline="")
    check(_run_bootstrap(tmp_path, *flags))
    assert checklist.read_bytes() == fresh_bytes


def _legacy_protected_placeholder(path: str) -> dict[str, Any]:
    """Build the public v1 placeholder shape independently of the current writer."""
    return {
        "key": f"protected_file_authorization:{path}",
        "category": "protected_file_authorization",
        "question": (
            f"Does the maintainer authorize the selected action for {path}? "
            "Ledger decision: needs maintainer decision; adoption mode: minimal-preservation; "
            "reason: Protected path is not retained by included modules; confirm deferral or skip."
        ),
        "status": "not_yet_asked",
        "answer": "",
        "evidence": "",
        "owner": "",
        "updated_utc": "",
        "dependent_files": [path],
        "dependent_file_status": "not_finalized",
        "notes": "",
    }


def _ordered_protected_placeholder() -> dict[str, Any]:
    """Supply an independent literal ordered writer-form fixture."""
    record = _legacy_protected_placeholder("AGENTS.md")
    record["question"] = (
        "Does the maintainer authorize the selected action for AGENTS.md? "
        "Ledger rows in source order: SKIP (adoption mode: minimal-preservation; reason: row A); "
        "DEFER (adoption mode: tailored; reason: row B)."
    )
    return record


@pytest.mark.parametrize(
    ("details", "resolved_allowed"),
    [
        (
            (
                "SKIP (adoption mode: minimal-preservation; reason: row A); "
                "DEFER (adoption mode: tailored; reason: row B)."
            ),
            True,
        ),
        (
            (
                "protected decision: TAKE, DEFER "
                "(adoption mode: tailored (authorized protected-file decision); "
                "minimal-preservation (protected-file decision); reason: row A); a literal fragment); "
                "local ownership (adoption mode: downstream-owned; reason: row B)."
            ),
            False,
        ),
        (
            (
                "local override (adoption mode: tailored (marker local override); reason: row A); "
                "needs maintainer decision (adoption mode: minimal-preservation; reason: row B); "
                "local ownership (adoption mode: downstream-owned; reason: row C)."
            ),
            False,
        ),
        (
            (
                "SKIP (adoption mode: minimal-preservation; reason: ); "
                "DEFER (adoption mode: tailored; reason: )."
            ),
            True,
        ),
        (
            (
                "SKIP (adoption mode: custom mode; reason: first); "
                "human-only instruction (adoption mode: fragment; reason: still the first reason); "
                "DEFER (adoption mode: another custom mode; reason: last)."
            ),
            True,
        ),
        (
            (
                "protected decision: PROTECTED-REVIEW, REMOVE-LOCAL, MERGE, TAKE, TAKE "
                "(adoption mode: any mode; reason: row A); "
                "protected decision: SKIP (adoption mode: another mode; reason: row B)."
            ),
            False,
        ),
    ],
)
@pytest.mark.parametrize(
    "response",
    [
        ("not_yet_asked", "", "", "not_finalized"),
        (
            "resolved",
            "Recorded in template_sync.protected_file_decisions.",
            ".template-sync/marker.yml",
            "authorized",
        ),
        (
            "resolved",
            "Recorded in the template adoption ledger.",
            "Template Adoption Ledger",
            "recorded",
        ),
    ],
)
def test_ordered_stale_writer_forms_accept_complete_responses(
    details: str, resolved_allowed: bool, response: tuple[str, str, str, str]
) -> None:
    """Clean compatible complete forms and retain impossible resolved responses."""
    record = _ordered_protected_placeholder()
    record["question"] = (
        "Does the maintainer authorize the selected action for AGENTS.md? "
        "Ledger rows in source order: " + details
    )
    for name, value in zip(
        ("status", "answer", "evidence", "dependent_file_status"), response, strict=True
    ):
        record[name] = value
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    expected = [] if response[0] == "not_yet_asked" or resolved_allowed else [record]
    assert result["decisions"] == expected


@pytest.mark.parametrize(
    ("details", "removed_responses"),
    [
        (
            (
                "needs maintainer decision (adoption mode: tailored; reason: first); "
                "protected decision: SKIP (adoption mode: tailored; reason: last)."
            ),
            {"pending"},
        ),
        (
            (
                "protected decision: TAKE (adoption mode: tailored; reason: first); "
                "needs maintainer decision (adoption mode: tailored; reason: last)."
            ),
            {"pending"},
        ),
        (
            (
                "protected decision: SKIP (adoption mode: tailored; reason: first); "
                "protected decision: TAKE (adoption mode: tailored; reason: last)."
            ),
            {"marker", "ledger"},
        ),
        (
            (
                "protected decision: SKIP (adoption mode: tailored; reason: first); "
                "needs maintainer decision (adoption mode: fragment; reason: still first reason); "
                "protected decision: TAKE (adoption mode: tailored; reason: last)."
            ),
            {"pending", "marker", "ledger"},
        ),
    ],
)
@pytest.mark.parametrize("response_name", ["pending", "marker", "ledger"])
def test_ordered_cleanup_requires_a_complete_response_compatible_witness(
    details: str, removed_responses: set[str], response_name: str
) -> None:
    """Keep impossible states while accepting a later compatible ambiguous boundary."""
    responses = {
        "pending": ("not_yet_asked", "", "", "not_finalized"),
        "marker": (
            "resolved",
            "Recorded in template_sync.protected_file_decisions.",
            ".template-sync/marker.yml",
            "authorized",
        ),
        "ledger": (
            "resolved",
            "Recorded in the template adoption ledger.",
            "Template Adoption Ledger",
            "recorded",
        ),
    }
    record = _ordered_protected_placeholder()
    record["question"] = (
        "Does the maintainer authorize the selected action for AGENTS.md? "
        "Ledger rows in source order: " + details
    )
    fields = ("status", "answer", "evidence", "dependent_file_status")
    record.update(zip(fields, responses[response_name], strict=True))
    before = json.dumps(record, ensure_ascii=False, sort_keys=True)
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    if response_name in removed_responses:
        assert result["decisions"] == []
    else:
        assert json.dumps(result["decisions"][0], ensure_ascii=False, sort_keys=True) == before
    assert json.dumps(record, ensure_ascii=False, sort_keys=True) == before


@pytest.mark.parametrize(
    ("status", "answer", "evidence", "dependent_status", "preserve"),
    [
        ("not_yet_asked", "", "", "not_finalized", False),
        (
            "resolved",
            "Recorded in the template adoption ledger.",
            "Template Adoption Ledger",
            "recorded",
            False,
        ),
        (
            "resolved",
            "Recorded in template_sync.protected_file_decisions.",
            ".template-sync/marker.yml",
            "authorized",
            True,
        ),
    ],
)
def test_ordered_stale_directory_keeps_the_marker_file_barrier(
    status: str, answer: str, evidence: str, dependent_status: str, preserve: bool
) -> None:
    """Keep impossible marker-file responses while removing valid directory forms."""
    path = ".cursor/rules/retained-local/"
    record = _ordered_protected_placeholder()
    record.update(
        key="protected_file_authorization:" + path,
        question=record["question"].replace("AGENTS.md?", path + "?", 1),
        dependent_files=[path],
        status=status,
        answer=answer,
        evidence=evidence,
        dependent_file_status=dependent_status,
    )
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == ([record] if preserve else [])


@pytest.mark.parametrize("original", ["SKIP", "DEFER"])
@pytest.mark.parametrize(
    "replacement",
    [
        "human-only instruction",
        "protected decision: UNKNOWN",
        "protected decision: TAKE, UNKNOWN",
    ],
)
def test_ordered_stale_unknown_decision_label_is_preserved(original: str, replacement: str) -> None:
    """Retain unknown labels in either row rather than infer generated authorship."""
    record = _ordered_protected_placeholder()
    record["question"] = record["question"].replace(
        original + " (adoption mode:", replacement + " (adoption mode:", 1
    )
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("key", "custom.obsolete"),
        ("key", "protected_file_authorization_lookalike:AGENTS.md"),
        ("category", "custom"),
        ("dependent_files", ["AGENTS.md", "CLAUDE.md"]),
        ("owner", "maintainer"),
        ("owner", False),
        ("updated_utc", None),
        ("updated_utc", 0),
        ("notes", []),
        ("notes", {}),
        ("status", "asked_and_deferred"),
        ("answer", "A maintainer answer"),
        ("evidence", False),
        ("dependent_file_status", "custom"),
        ("follow_up", {"keep": [False, 0, None]}),
    ],
)
def test_ordered_stale_records_keep_each_preservation_barrier(field: str, value: Any) -> None:
    """Preserve an entire ordered record when one exact-record condition differs."""
    record = _ordered_protected_placeholder()
    record[field] = value
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


@pytest.mark.parametrize(
    "change", ["appended", "wrong-path", "row-label", "one-row", "missing-notes"]
)
def test_ordered_stale_recognition_requires_the_complete_form(change: str) -> None:
    """Keep appended prose, changed structure and incomplete records verbatim."""
    record = _ordered_protected_placeholder()
    if change == "appended":
        record["question"] += " Please keep this record."
    elif change == "wrong-path":
        record["question"] = record["question"].replace("AGENTS.md?", "CLAUDE.md?", 1)
    elif change == "row-label":
        record["question"] = record["question"].replace("adoption mode:", "adoption mode=", 1)
    elif change == "one-row":
        record["question"] = (
            "Does the maintainer authorize the selected action for AGENTS.md? "
            "Ledger rows in source order: DEFER (adoption mode: tailored; reason: row B)."
        )
    else:
        del record["notes"]
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


def test_ordered_stale_cleanup_refresh_is_idempotent_and_restores_fresh_state(
    tmp_path: Path,
) -> None:
    """Exercise actual cleanup, byte-idempotent refresh and fresh restoration."""
    _init_fixture_repo(tmp_path)
    flags = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    _run_bootstrap(tmp_path, *flags)
    checklist = tmp_path / CHECKLIST
    text = checklist.read_text(encoding="utf-8")
    raw, state = _written_state(text)
    key = "protected_file_authorization:AGENTS.md"
    record = next(item for item in state["decisions"] if item["key"] == key)
    record["question"] = _ordered_protected_placeholder()["question"]
    checklist.write_text(text.replace(raw, json.dumps(state), 1), encoding="utf-8")
    manifest = _manifest()
    mappings = manifest["template_manifest"]["path_mappings"]
    mappings.remove(next(item for item in mappings if item["pattern"] == "AGENTS.md"))
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)

    assert "updated bootstrap-owned structured state block only" in _run_bootstrap(tmp_path, *flags)
    _, cleaned = _written_state(checklist.read_text(encoding="utf-8"))
    assert all(item["key"] != key for item in cleaned["decisions"])
    before = checklist.read_bytes()
    assert "structured state block was already current" in _run_bootstrap(tmp_path, *flags)
    assert checklist.read_bytes() == before

    _write_yaml(tmp_path, ".template-sync/manifest.yml", _manifest())
    assert "updated bootstrap-owned structured state block only" in _run_bootstrap(tmp_path, *flags)
    _, restored = _written_state(checklist.read_text(encoding="utf-8"))
    expected = _legacy_protected_placeholder("AGENTS.md")
    expected["question"] = (
        "Does the maintainer authorize the selected action for AGENTS.md? "
        "Ledger decision: needs maintainer decision."
    )
    assert next(item for item in restored["decisions"] if item["key"] == key) == expected


@pytest.mark.parametrize(
    ("renamed_path", "retain_extension"),
    [
        pytest.param(None, False, id="removed"),
        pytest.param("CLAUDE.md", False, id="renamed"),
        pytest.param("CLAUDE.md", True, id="renamed-with-extension"),
    ],
)
def test_obsolete_manifest_placeholder_cleanup_is_idempotent(
    tmp_path: Path, renamed_path: str | None, retain_extension: bool
) -> None:
    """Refresh deleted or renamed mappings and preserve the full extended record."""
    _init_fixture_repo(tmp_path)
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    _run_bootstrap(tmp_path, *refresh)
    checklist = tmp_path / CHECKLIST
    text = checklist.read_text(encoding="utf-8")
    raw, original = _written_state(text)
    key = "protected_file_authorization:AGENTS.md"
    original_record = next(record for record in original["decisions"] if record["key"] == key)
    expected = _legacy_protected_placeholder("AGENTS.md")
    expected["question"] = (
        "Does the maintainer authorize the selected action for AGENTS.md? "
        "Ledger decision: needs maintainer decision."
    )
    assert original_record == expected
    if retain_extension:
        follow_up = {"issue": 42, "complete": False}
        expected["follow_up"] = follow_up
        original_record["follow_up"] = follow_up
        checklist.write_text(text.replace(raw, json.dumps(original), 1), encoding="utf-8")

    manifest = _manifest()
    mappings = manifest["template_manifest"]["path_mappings"]
    old_mapping = next(mapping for mapping in mappings if mapping["pattern"] == "AGENTS.md")
    if renamed_path is None:
        mappings.remove(old_mapping)
    else:
        old_mapping["pattern"] = renamed_path
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    first = _run_bootstrap(tmp_path, *refresh)
    assert "updated bootstrap-owned structured state block only" in first
    _, refreshed = _written_state(checklist.read_text(encoding="utf-8"))
    records = {record["key"]: record for record in refreshed["decisions"]}
    if retain_extension:
        assert records[key] == expected
        assert records[key]["follow_up"]["complete"] is False
        assert key in _section(first, "Retained Obsolete Protected Decisions")
        assert key not in _section(first, "Active Owner Questions And Blocked State")
    else:
        assert key not in records
    protected = _section(first, "Protected-File Authorization Questions")
    assert "`AGENTS.md`" not in protected
    if renamed_path is not None:
        renamed_key = f"protected_file_authorization:{renamed_path}"
        assert records[renamed_key]["question"] == (
            f"Does the maintainer authorize the selected action for {renamed_path}? "
            "Ledger decision: needs maintainer decision."
        )
        assert f"- [ ] Does the maintainer authorize the selected action for `{renamed_path}`?" in (
            protected
        )
    before = checklist.read_bytes()
    assert "structured state block was already current" in _run_bootstrap(tmp_path, *refresh)
    assert checklist.read_bytes() == before

    _write_yaml(tmp_path, ".template-sync/manifest.yml", _manifest())
    output = _run_bootstrap(tmp_path, *refresh)
    assert "updated bootstrap-owned structured state block only" in output
    _, restored = _written_state(checklist.read_text(encoding="utf-8"))
    restored_records = {record["key"]: record for record in restored["decisions"]}
    assert restored_records[key] == expected
    if renamed_path is not None:
        assert f"protected_file_authorization:{renamed_path}" not in restored_records


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("key", "obsolete.A"),
        ("category", "custom"),
        ("question", "Please retain this record."),
        ("status", "asked_and_deferred"),
        ("answer", False),
        ("evidence", 0),
        ("owner", []),
        ("updated_utc", None),
        ("dependent_file_status", "finalized"),
        ("dependent_files", ["AGENTS.md", "README.md"]),
        ("notes", {}),
        ("extension", "retain"),
    ],
)
def test_obsolete_record_with_edited_field_is_retained(field: str, value: Any) -> None:
    """Changing any generated field or extending the record prevents cleanup."""
    draft = _legacy_protected_placeholder("AGENTS.md")
    draft[field] = value
    state = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [draft]})
    assert state["decisions"] == [draft]
    assert type(state["decisions"][0][field]) is type(value)


@pytest.mark.parametrize(
    ("marker_field", "removed_path"),
    [
        ("protected_file_decisions", "CLAUDE.md"),
        ("protected_file_decisions", "GEMINI.md"),
        ("local_overrides", ".github/instructions/python.instructions.md"),
        ("local_overrides", ".cursor/rules/retained-local/"),
        ("local_path_ownership", ".cursor/rules/adopter.mdc"),
    ],
)
def test_refresh_cleans_new_marker_only_override_and_ownership_questions(
    tmp_path: Path, marker_field: str, removed_path: str
) -> None:
    """Remove one stale question after its YAML entry disappears and keep the others."""
    _init_fixture_repo(tmp_path)
    marker_path = ".template-sync/marker.yml"
    selection = {"source_repo": SOURCE_REPO, "included_modules": ["baseline"]}
    marker: dict[str, Any] = {
        **selection,
        "protected_file_decisions": [
            {
                "path": "CLAUDE.md",
                "decision": "SKIP",
                "reason": "Retain for this baseline.",
            },
            {
                "path": "GEMINI.md",
                "decision": "TAKE",
                "adoption_mode": "minimal-preservation",
                "authorization_basis": "Maintainer approved this action.",
                "authorized_scope": "The single GEMINI.md file.",
            },
        ],
        "local_overrides": [
            {
                "path": ".github/instructions/python.instructions.md",
                "default_decision": "DEFER",
                "reason": "Maintain the local guide.",
            },
            {
                "path": ".cursor/rules/retained-local/",
                "default_decision": "DEFER",
                "reason": "Maintain the directory of local rules.",
            },
        ],
        "local_path_ownership": [
            {"path": ".cursor/rules/adopter.mdc", "reason": "Maintain the local rule."},
        ],
    }
    _write_yaml(tmp_path, marker_path, {"template_sync": marker})
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    _run_bootstrap(tmp_path, *refresh)
    checklist = tmp_path / CHECKLIST
    _, original = _written_state(checklist.read_text(encoding="utf-8"))
    decisions = {record["key"]: record for record in original["decisions"]}
    paths = {
        "CLAUDE.md": "protected decision: SKIP",
        "GEMINI.md": "protected decision: TAKE",
        ".github/instructions/python.instructions.md": "local override",
        ".cursor/rules/retained-local/": "local override",
        ".cursor/rules/adopter.mdc": "local ownership",
    }
    saved_records = {}
    for path, action in paths.items():
        key = f"protected_file_authorization:{path}"
        saved_records[key] = decisions[key]
        assert decisions[key]["question"] == (
            f"Does the maintainer authorize the selected action for {path}? "
            f"Ledger decision: {action}."
        )
    assert decisions["protected_file_authorization:CLAUDE.md"]["dependent_file_status"] == (
        "recorded"
    )
    assert decisions["protected_file_authorization:GEMINI.md"]["dependent_file_status"] == (
        "authorized"
    )

    updated_marker = {
        **marker,
        marker_field: [entry for entry in marker[marker_field] if entry["path"] != removed_path],
    }
    _write_yaml(tmp_path, marker_path, {"template_sync": updated_marker})
    output = _run_bootstrap(tmp_path, *refresh)
    assert "updated bootstrap-owned structured state block only" in output
    assert f"`{removed_path}`" not in _section(output, "Protected-File Authorization Questions")
    _, refreshed = _written_state(checklist.read_text(encoding="utf-8"))
    removed_key = f"protected_file_authorization:{removed_path}"
    assert {
        record["key"]: record for record in refreshed["decisions"] if record["key"] in saved_records
    } == {key: record for key, record in saved_records.items() if key != removed_key}
    before = checklist.read_bytes()
    assert "structured state block was already current" in _run_bootstrap(tmp_path, *refresh)
    assert checklist.read_bytes() == before

    _write_yaml(tmp_path, marker_path, {"template_sync": marker})
    _run_bootstrap(tmp_path, *refresh)
    _, restored = _written_state(checklist.read_text(encoding="utf-8"))
    assert {
        record["key"]: record for record in restored["decisions"] if record["key"] in saved_records
    } == saved_records


def test_stale_check_precedes_normalization_and_matches_whole_question() -> None:
    """Retain appended notes and omissions from a stale record verbatim."""
    original = _legacy_protected_placeholder("AGENTS.md")
    cleaned = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [original]})
    assert cleaned["decisions"] == []
    missing_notes = dict(original)
    del missing_notes["notes"]
    appended = {
        **original,
        "question": original["question"] + " Please keep this record.",
    }
    for retained in (missing_notes, appended):
        state = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [retained]})
        assert state["decisions"] == [retained]


def test_refresh_reports_and_preserves_ambiguous_obsolete_questions(
    tmp_path: Path,
) -> None:
    """Deleted ledger inputs leave free-form questions available for manual review."""
    _init_fixture_repo(tmp_path)
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    _run_bootstrap(tmp_path, *refresh)
    checklist = tmp_path / CHECKLIST
    from_single = _legacy_protected_placeholder(".cursor/rules/old-single.mdc")
    from_ordered = _legacy_protected_placeholder(".cursor/rules/old-group.mdc")
    from_single["question"] = (
        "Does the maintainer authorize the selected action for .cursor/rules/old-single.mdc? "
        "Ledger decision: local override; adoption mode: tailored; reason: keep this sentence."
    )
    from_ordered["question"] = (
        "Does the maintainer authorize the selected action for .cursor/rules/old-group.mdc? "
        "Ledger rows in source order: SKIP (adoption mode: minimal-preservation; reason: row A); "
        "DEFER (adoption mode: tailored; reason: row B). Please keep this record."
    )
    text = checklist.read_text(encoding="utf-8")
    raw, state = _written_state(text)
    changed_category = {
        **_legacy_protected_placeholder("GEMINI.md"),
        "category": "custom",
    }
    changed_key = {
        **_legacy_protected_placeholder("CLAUDE.md"),
        "key": "custom.obsolete",
    }
    obsolete_records = (from_single, from_ordered, changed_category, changed_key)
    state["decisions"].extend(obsolete_records)
    checklist.write_text(text.replace(raw, json.dumps(state), 1), encoding="utf-8")

    report = _run_bootstrap(tmp_path, *refresh)
    active_section = _section(report, "Active Owner Questions And Blocked State")
    obsolete_section = _section(report, "Retained Obsolete Protected Decisions")
    written = checklist.read_bytes()
    _, refreshed = _written_state(written.decode())
    for record in obsolete_records:
        assert record in refreshed["decisions"]
        assert record["key"] not in active_section
        assert record["key"] in obsolete_section
    assert "Remove the stored records that you no longer need." in obsolete_section
    assert "structured state block was already current" in _run_bootstrap(tmp_path, *refresh)
    assert checklist.read_bytes() == written


@pytest.mark.parametrize("closed_question", [False, True])
def test_stale_generated_question_with_incompatible_response_is_preserved(
    closed_question: bool,
) -> None:
    """A valid response from another writer branch cannot establish authorship."""
    record = _legacy_protected_placeholder("AGENTS.md")
    if closed_question:
        record["question"] = (
            "Does the maintainer authorize the selected action for AGENTS.md? "
            "Ledger decision: needs maintainer decision."
        )
    record.update(
        status="resolved",
        answer="Recorded in the template adoption ledger.",
        evidence="Template Adoption Ledger",
        dependent_file_status="recorded",
    )
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


def test_stale_wildcard_question_with_ambiguous_resolution_is_preserved() -> None:
    """A resolved wildcard action cannot establish the original response source."""
    path = ".github/instructions/*.md"
    record = _legacy_protected_placeholder(path)
    record.update(
        question=(
            f"Does the maintainer authorize the selected action for {path}? "
            "Ledger decision: protected decision: TAKE."
        ),
        status="resolved",
        answer="Recorded in the template adoption ledger.",
        evidence="Template Adoption Ledger",
        dependent_file_status="recorded",
    )
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


@pytest.mark.parametrize(
    ("path", "actions", "ledger_resolved", "preserve"),
    [
        ("[A]GENTS.md", "DEFER", False, False),
        ("[A]GENTS.md", "DEFER, DEFER", False, True),
        (".github/instructions/*.md", "DEFER, DEFER", False, True),
        (".github/instructions/*.md", "SKIP, SKIP", True, True),
    ],
)
def test_stale_marker_action_lists_preserve_unproven_history(
    path: str, actions: str, ledger_resolved: bool, preserve: bool
) -> None:
    """Keep obsolete action lists when their original sources cannot be verified."""
    record = _legacy_protected_placeholder(path)
    record["question"] = (
        f"Does the maintainer authorize the selected action for {path}? "
        f"Ledger decision: protected decision: {actions}."
    )
    if ledger_resolved:
        record.update(
            status="resolved",
            answer="Recorded in the template adoption ledger.",
            evidence="Template Adoption Ledger",
            dependent_file_status="recorded",
        )

    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == ([record] if preserve else [])


def test_stale_directory_question_cannot_match_a_marker_file_decision() -> None:
    """An explicit directory key cannot carry a generated marker-file decision."""
    path = ".cursor/rules/retained-local/"
    record = _legacy_protected_placeholder(path)
    record.update(
        question=(
            f"Does the maintainer authorize the selected action for {path}? "
            "Ledger decision: protected decision: TAKE."
        ),
        status="resolved",
        answer="Recorded in template_sync.protected_file_decisions.",
        evidence=".template-sync/marker.yml",
        dependent_file_status="authorized",
    )
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


def test_write_todo_rejects_symlinked_checklist_path(tmp_path: Path) -> None:
    """A symlink at the checklist path is rejected before any write is attempted."""
    target = tmp_path / "outside-target.md"
    todo_path = tmp_path / "_TODO-repo-init.md"
    try:
        todo_path.symlink_to(target)  # broken symlink: the target does not exist
    except OSError, NotImplementedError:
        pytest.skip("Filesystem does not support symlink creation")

    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )

    with pytest.raises(bootstrap.FirstAdoptionBootstrapError):
        bootstrap.write_todo_if_requested(
            todo_path=todo_path,
            todo_text="# Repository Initialization Checklist",
            existing_todo_text=None,
            merged_state=state,
            repo_root=tmp_path,
            write=True,
            update_existing_todo_state=False,
        )

    assert todo_path.is_symlink()
    assert not target.exists()  # the symlink target was not written through


def test_resumed_run_uses_structured_state_not_markdown_checkboxes(
    tmp_path: Path,
) -> None:
    """Loose Markdown checkbox state never suppresses unresolved questions."""
    _init_fixture_repo(tmp_path)
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        "# Repository Initialization Checklist\n\n"
        "- [x] Private vulnerability reporting decision: leave disabled\n",
    )

    loose_output = _run_bootstrap(tmp_path, "--draft-marker", "never")
    loose_active = _section(loose_output, "Active Owner Questions And Blocked State")

    assert "manual.github.private_vulnerability_reporting" in loose_active

    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    state["decisions"][0]["status"] = bootstrap.RESOLVED_STATUS
    state["decisions"][0]["answer"] = "Owner chose to leave it disabled."
    state["decisions"][0]["evidence"] = "Maintainer note 2026-06-27"
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        "# Repository Initialization Checklist\n\n" + bootstrap.bootstrap_contract_section(state),
    )

    structured_output = _run_bootstrap(tmp_path, "--draft-marker", "never")
    structured_active = _section(structured_output, "Active Owner Questions And Blocked State")
    structured_resolved = _section(structured_output, "Resolved Structured Decisions")
    questionnaire = _section(structured_output, "Maintainer Questionnaire")

    assert "manual.github.private_vulnerability_reporting" not in structured_active
    assert "manual.github.private_vulnerability_reporting" in structured_resolved
    assert "Should private vulnerability reporting" not in questionnaire
    assert "Resolved maintainer questions suppressed" in questionnaire


def test_protected_questions_reuse_preflight_output(tmp_path: Path) -> None:
    """Protected-file prompts come from the existing preflight helper."""
    _init_fixture_repo(tmp_path)

    output = _run_bootstrap(tmp_path, "--draft-marker", "never")
    protected_section = _section(output, "Protected-File Authorization Questions")

    assert (
        "- [ ] Does the maintainer authorize the selected action for "
        "`AGENTS.md`? Ledger decision:"
    ) in protected_section


@pytest.mark.parametrize("encoding", ("utf-8", "cp1252"))
def test_read_only_bootstrap_includes_pending_evidence_in_the_reused_ledger(
    tmp_path: Path, encoding: str
) -> None:
    """Bootstrap renders the same pending records using its actual output stream codec."""
    _init_fixture_repo(tmp_path)
    marker = ".template-sync/marker.yml"
    reason = "Review 雪 with `a|b` and literal " + r"\u96ea"
    source = "e" * 40
    marker_data: dict[str, Any] = {
        "template_sync": {
            "source_repo": SOURCE_REPO,
            "included_modules": ["baseline", "agent-instructions", "template-sync-support"],
            "deferred_protected_candidates": [
                {
                    "path": ".cursor/rules/unmapped.mdc",
                    "source_commit": source,
                    "reason": reason,
                }
            ],
        }
    }
    _write_yaml(tmp_path, marker, marker_data)
    before = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(tmp_path).parts
    }
    result = io.BytesIO()
    with io.TextIOWrapper(result, encoding=encoding, newline="\n") as stdout:
        code = bootstrap.main(
            ["--repo-root", str(tmp_path), "--source-repo", SOURCE_REPO, "--draft-marker", "never"],
            stdout=stdout,
        )
        stdout.flush()
        assert stdout.encoding == encoding
        output = result.getvalue().decode(encoding)

    assert code == 0
    _, _, ledger = output.partition("## Reused Adoption Ledger\n")
    assert ledger.startswith("\n# Template Adoption Ledger\n")
    assert ledger.count("## Deferred Protected Candidates\n") == 1
    _, _, pending = ledger.partition("## Deferred Protected Candidates\n\n")
    assert f"- `.cursor/rules/unmapped.mdc` from `{source}`" in pending
    standalone = _run_process_bytes(
        [
            sys.executable,
            str(SCRIPT_DIR / "generate_sync_candidates.py"),
            "--repo-root",
            str(tmp_path),
            "--ledger-only",
            "--first-adoption",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONIOENCODING": encoding},
    )
    assert standalone.returncode == 0, standalone.stderr
    standalone_text = standalone.stdout.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
    assert pending == standalone_text.partition("## Deferred Protected Candidates\n\n")[2]
    if encoding == "utf-8":
        assert reason in pending
        assert "Escaped display." not in pending
    else:
        assert r"Review \u96ea with `a|b` and literal \\u96ea" in pending
        assert "Escaped display. Control characters, lone surrogates, or non-ASCII text" in pending
    assert {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(tmp_path).parts
    } == before


def test_write_draft_marker_validates_and_creates_absent_marker(tmp_path: Path) -> None:
    """The explicit marker write path creates a schema-valid integrity-checked marker."""
    _init_fixture_repo(tmp_path)

    output = _run_bootstrap(tmp_path, "--write", "--write-draft-marker")

    marker_path = tmp_path / ".template-sync" / "marker.yml"
    marker_text = marker_path.read_text(encoding="utf-8")
    marker = yaml.safe_load(marker_text)
    assert "created from validated draft marker" in output
    assert marker["template_sync"]["source_repo"] == SOURCE_REPO
    assert marker["template_sync"]["included_modules"] == [
        "agent-instructions",
        "baseline",
        "markdown",
        "template-sync-support",
    ]
    assert marker_text == bootstrap.format_marker_yaml(marker)
    parse_marker_decision_data(marker, validate_protected_decision_integrity=True)


def test_existing_marker_is_preserved_by_write_draft_marker(tmp_path: Path) -> None:
    """Marker write mode refuses to overwrite existing marker content."""
    _init_fixture_repo(tmp_path)
    existing_marker: dict[str, Any] = {
        "template_sync": {
            "source_repo": SOURCE_REPO,
            "included_modules": ["baseline"],
            "host_provider": "github",
        }
    }
    _write_yaml(tmp_path, ".template-sync/marker.yml", existing_marker)
    before = (tmp_path / ".template-sync" / "marker.yml").read_text(encoding="utf-8")

    try:
        _run_bootstrap(
            tmp_path,
            "--write",
            "--write-draft-marker",
            "--draft-marker",
            "always",
        )
    except SystemExit as error:
        assert error.code == 1
    else:  # pragma: no cover - defensive assertion
        raise AssertionError("Expected marker overwrite refusal")
    assert (tmp_path / ".template-sync" / "marker.yml").read_text(encoding="utf-8") == before


def test_write_draft_marker_without_preview_still_creates_marker(
    tmp_path: Path,
) -> None:
    """--write-draft-marker writes the marker even when --draft-marker never hides the preview."""
    _init_fixture_repo(tmp_path)

    output = _run_bootstrap(tmp_path, "--write", "--write-draft-marker", "--draft-marker", "never")

    marker_path = tmp_path / ".template-sync" / "marker.yml"
    assert marker_path.is_file()
    assert "created from validated draft marker" in output
    # The preview is suppressed, so the draft-marker preview section is not printed.
    assert "## Draft `.template-sync/marker.yml`" not in output
    marker = yaml.safe_load(marker_path.read_text(encoding="utf-8"))
    parse_marker_decision_data(marker, validate_protected_decision_integrity=True)


def test_existing_durable_path_status_flags_symlinks(tmp_path: Path) -> None:
    """A symlinked or broken-symlink durable path is reported as a symlink, not found/missing."""
    target = tmp_path / "real-marker.yml"
    target.write_text("template_sync:\n  source_repo: x\n", encoding="utf-8")
    linked = tmp_path / "linked-marker.yml"
    broken = tmp_path / "broken-marker.yml"
    try:
        linked.symlink_to(target)
        broken.symlink_to(tmp_path / "does-not-exist.yml")
    except OSError, NotImplementedError:
        pytest.skip("Filesystem does not support symlink creation")

    symlink_status = "present as a symlink (write mode will refuse it)"
    assert bootstrap.existing_durable_path_status(linked) == symlink_status
    assert bootstrap.existing_durable_path_status(broken) == symlink_status
    assert bootstrap.existing_durable_path_status(target) == "found"
    assert bootstrap.existing_durable_path_status(tmp_path / "absent.yml") == "missing"


def test_read_existing_todo_state_rejects_symlinked_checklist(tmp_path: Path) -> None:
    """A symlink (even broken) at the checklist path is rejected on read, not treated as missing."""
    todo_path = tmp_path / "_TODO-repo-init.md"
    try:
        todo_path.symlink_to(tmp_path / "missing-target.md")  # broken symlink
    except OSError, NotImplementedError:
        pytest.skip("Filesystem does not support symlink creation")

    with pytest.raises(bootstrap.FirstAdoptionBootstrapError):
        bootstrap.read_existing_todo_state(todo_path)


def test_bootstrap_refresh_reuses_initial_state_snapshot(tmp_path: Path, monkeypatch: Any) -> None:
    """Reuse the initial checklist snapshot for parsing and refresh."""
    _init_fixture_repo(tmp_path)
    checklist = tmp_path / CHECKLIST
    original = _state_fixture('{"schema_version": 1, "decisions": []}')
    checklist.write_bytes(original.encode("utf-8"))
    parsed_inputs: list[str] = []
    parse = bootstrap.first_adoption_state.find_bootstrap_state

    def observe(text: str) -> Any:
        parsed_inputs.append(text)
        return parse(text)

    monkeypatch.setattr(bootstrap.first_adoption_state, "find_bootstrap_state", observe)
    report = _run_bootstrap(
        tmp_path, "--write", "--update-existing-todo-state", "--draft-marker", "never"
    )
    assert parsed_inputs == [original]
    assert "updated bootstrap-owned structured state block only" in report
    assert '"privacy.private_context_quarantine"' in checklist.read_text(encoding="utf-8")


@pytest.mark.parametrize("encoding", ("utf-8", "cp1252", "cp932"))
def test_report_encoding_preserves_values_and_reports_actual_writes(
    tmp_path: Path,
    monkeypatch: Any,
    encoding: str,
) -> None:
    """Display escaping preserves Unicode, literal escapes and later task sections."""
    _init_fixture_repo(tmp_path)
    answer = "雪 and literal " + r"\u96ea" + " and yen ¥"
    state = {
        "schema_version": 1,
        "decisions": [
            {
                "key": "custom.codec",
                "category": "custom",
                "question": "Retain this answer?",
                "status": "resolved",
                "answer": answer,
                "evidence": "fixture",
                "dependent_files": [],
            }
        ],
    }
    checklist = tmp_path / CHECKLIST
    checklist.write_text(_state_fixture(json.dumps(state)), encoding="utf-8")
    monkeypatch.setattr(bootstrap, "read_adopter_tasks", lambda *_: (answer,))
    captured = io.BytesIO()
    with io.TextIOWrapper(captured, encoding=encoding, newline="\n") as stdout:
        code = bootstrap.main(
            [
                "--repo-root",
                str(tmp_path),
                "--source-repo",
                SOURCE_REPO,
                "--write",
                "--update-existing-todo-state",
                "--draft-marker",
                "never",
                "--source-review-state-dir",
                str(tmp_path / "source-state"),
            ],
            stdout=stdout,
        )
        stdout.flush()
        output = captured.getvalue().decode(encoding)
    assert code == 0
    _, stored = _written_state(checklist.read_text(encoding="utf-8"))
    assert (
        next(item for item in stored["decisions"] if item["key"] == "custom.codec")["answer"]
        == answer
    )
    operations = _section(output, "Intended Operations")
    assert "updated bootstrap-owned structured state block only" in operations
    assert "not attempted" not in operations
    resolved = _section(output, "Resolved Structured Decisions")
    if encoding == "utf-8":
        assert answer in resolved
        assert output.rstrip().endswith(answer)
        assert "Escaped display." not in resolved
    else:
        assert "Escaped display." in resolved
        assert r"\\u96ea" in resolved
        assert r"\xa5" in resolved
        assert r"\\u96ea" in output.split("## Reused Adoption Ledger\n", 1)[1]
    assert (tmp_path / "_ADOPTION-DIFFICULTIES.md").is_file()


@pytest.mark.parametrize("surface", ("checklist", "journal", "marker", "commands"))
@pytest.mark.parametrize("write", (False, True))
def test_unrepresentable_operative_preview_refuses_before_any_write(
    tmp_path: Path,
    tmp_path_factory: Any,
    monkeypatch: Any,
    capsys: Any,
    surface: str,
    write: bool,
) -> None:
    """An encoding refusal leaves all adopter artifacts unchanged in both modes."""
    valid_root = tmp_path_factory.mktemp("valid-operative-preview")
    _init_fixture_repo(valid_root)
    valid_options = [
        "--repo-root",
        str(valid_root),
        "--source-repo",
        SOURCE_REPO,
        "--draft-marker",
        "always",
    ]
    if write:
        valid_options.extend(("--write", "--write-draft-marker"))
    valid_output = io.BytesIO()
    with io.TextIOWrapper(valid_output, encoding="cp1252") as stdout:
        assert bootstrap.main(valid_options, stdout=stdout) == 0
        stdout.flush()
        assert valid_output.getvalue()
    assert capsys.readouterr().err == ""
    for name in (CHECKLIST, "_ADOPTION-DIFFICULTIES.md", ".template-sync/marker.yml"):
        assert (valid_root / name).is_file() is write

    _init_fixture_repo(tmp_path)
    calls: list[str] = []
    name = ""
    if surface == "journal":
        _write_text(tmp_path, "templates/adoption/_TEMPLATE-ADOPTION-DIFFICULTIES.md", "# 雪\n")
    else:
        name = {
            "checklist": "format_bootstrap_todo",
            "marker": "format_marker_yaml",
            "commands": "format_validation_plan",
        }[surface]
        original = getattr(bootstrap, name)

        def append_unicode(*args: Any, **kwargs: Any) -> str:
            calls.append(name)
            return cast(str, original(*args, **kwargs)) + "\n# 雪\n"

        monkeypatch.setattr(bootstrap, name, append_unicode)
    before = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(tmp_path).parts
    }
    options = [
        "--repo-root",
        str(tmp_path),
        "--source-repo",
        SOURCE_REPO,
        "--draft-marker",
        "always",
    ]
    if write:
        options.extend(("--write", "--write-draft-marker"))
    captured = io.BytesIO()
    with io.TextIOWrapper(captured, encoding="cp1252") as stdout:
        with pytest.raises(SystemExit) as raised:
            bootstrap.main(options, stdout=stdout)
        assert raised.value.code == 1
        stdout.flush()
        assert captured.getvalue() == b""
    diagnostic = capsys.readouterr().err
    if surface != "journal":
        assert name in calls
    assert diagnostic.startswith("ERROR: The output encoding cannot represent")
    assert "No writes were attempted." in diagnostic
    assert "雪" not in diagnostic
    assert {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(tmp_path).parts
    } == before


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("", '`""` (JSON-escaped literal)'),
        ('""', '`""`'),
        ("A | B", "`A | B`"),
        (r"A \| B", r"`A \| B`"),
        ("`A | B`", "`` `A | B` ``"),
        (" A | B ", "`  A | B  `"),
        ("line\n|next", r"`line\n|next`"),
    ),
)
def test_decision_span_preserves_literal_non_table_values(value: str, expected: str) -> None:
    """Values keep literal spelling or an explicit empty-string representation."""
    assert bootstrap.decision_code_span(value) == expected


def test_decision_bullets_preserve_literals_and_stored_values() -> None:
    """The report's decision fields use non-table spans without changing the record."""
    decision = {
        "key": "custom|choice",
        "category": "custom",
        "question": "A | B",
        "status": "asked_and_deferred",
        "dependent_files": ["docs/A | B.md"],
        "dependent_file_status": "draft",
        "answer": r"A \| B",
        "evidence": "`proof`",
    }
    before = json.dumps(decision, sort_keys=True)
    output = bootstrap.format_decision_list([decision])
    assert "`A | B`" in output
    assert "`docs/A | B.md`" in output
    assert r"`A \| B`" in output
    assert "`` `proof` ``" in output
    assert json.dumps(decision, sort_keys=True) == before
    assert bootstrap.sync_candidates.markdown_code_span("A | B") == r"`A \| B`"


@pytest.mark.parametrize(
    ("dependent_files", "dependent_status"),
    (([], ""), ([""], "draft"), (["", ""], "")),
)
def test_decision_empty_fields_preserve_state_and_later_fields(
    dependent_files: list[str], dependent_status: str
) -> None:
    """Admitted empty fields stay distinct and survive a hidden-state round trip."""
    decision = bootstrap.normalize_decision(
        {
            "key": "custom.choice",
            "category": "custom",
            "question": "Q?",
            "status": "resolved",
            "dependent_files": dependent_files,
            "dependent_file_status": dependent_status,
            "answer": "yes",
            "evidence": "`proof`",
        }
    )
    state = {"schema_version": 1, "decisions": [decision]}
    before = json.dumps(state, sort_keys=True)
    output = bootstrap.format_decision_list([decision])
    empty_literal = '`""` (JSON-escaped literal)'
    if dependent_files:
        assert (
            "dependent files/settings: " + ", ".join(empty_literal for _ in dependent_files) + ";"
            in output
        )
    if dependent_status == "":
        assert f"dependent-file status: {empty_literal};" in output
    assert output.count("(JSON-escaped literal)") == len(dependent_files) + (dependent_status == "")
    assert "answer field: `yes`;" in output
    assert output.endswith("evidence field: `` `proof` ``.")
    assert bootstrap.find_existing_state(bootstrap.state_block_text(state)).state == state
    assert json.dumps(state, sort_keys=True) == before


@pytest.mark.parametrize(
    ("value", "expected"),
    ((False, "`false`"), (0, "`0`"), (None, "`null`"), ([], "`[]`"), ({}, "`{}`")),
)
def test_decision_false_like_values_keep_their_types(value: object, expected: str) -> None:
    """Non-string false-like values never use the empty-string display marker."""
    assert bootstrap.decision_code_span(value) == expected


@pytest.mark.parametrize("row_count", (1, 2))
@pytest.mark.parametrize(
    ("status", "status_text"),
    (
        ("not_yet_asked", ""),
        ("asked_and_deferred", "asked and deferred"),
        (
            "unavailable_manual_review_required",
            "unavailable through current safe tooling / manual review required",
        ),
    ),
)
def test_protected_prompt_punctuation_and_literals(
    row_count: int, status: str, status_text: str
) -> None:
    """Each rendered question has one final period and keeps the stored question."""
    rows = tuple(
        bootstrap.sync_candidates.LedgerRow(
            path="docs/rules.md",
            manifest_modules="",
            decision=decision,
            reason=reason,
            protected_file="Yes",
            requires_maintainer_decision="Yes",
            adoption_mode=mode,
            todo_link="",
            validation_commands="",
        )
        for decision, mode, reason in (
            ("SKIP", "minimal-preservation", "row | A"),
            ("DEFER", "tailored", "row B"),
        )
    )[:row_count]
    state = {
        "decisions": [
            {
                "key": "protected_file_authorization:docs/rules.md",
                "category": "protected_file_authorization",
                "question": "Saved question.",
                "status": status,
            }
        ]
    }
    before = json.dumps(state, sort_keys=True)
    expected = "- [ ] Does the maintainer authorize the selected action for `docs/rules.md`? "
    if row_count == 1:
        expected += (
            "Ledger decision: `SKIP`; adoption mode: `minimal-preservation`; reason: `row | A`"
        )
    else:
        expected += (
            "Ledger rows in source order: `SKIP` (adoption mode: `minimal-preservation`; "
            "reason: `row | A`); `DEFER` (adoption mode: `tailored`; reason: `row B`)"
        )
    if status_text:
        expected += f"; Status: `{status_text}`"
    assert (
        bootstrap.format_filtered_protected_questions(ledger_rows=rows, state=state)
        == expected + "."
    )
    assert json.dumps(state, sort_keys=True) == before


def test_suppressed_protected_path_keeps_literal_pipe() -> None:
    """Resolved-path bullets use the same faithful non-table representation."""
    path = "docs/A | B.md"
    row = bootstrap.sync_candidates.LedgerRow(
        path=path,
        manifest_modules="",
        decision="SKIP",
        reason="row A",
        protected_file="Yes",
        requires_maintainer_decision="Yes",
        adoption_mode="minimal-preservation",
        todo_link="",
        validation_commands="",
    )
    state = {
        "decisions": [
            {
                "key": "protected_file_authorization:docs/A | B.md",
                "category": "protected_file_authorization",
                "question": "Saved question.",
                "status": "resolved",
            }
        ]
    }
    before = json.dumps(state, sort_keys=True)
    output = bootstrap.format_filtered_protected_questions(ledger_rows=(row,), state=state)
    assert output.endswith("- `docs/A | B.md`")
    assert json.dumps(state, sort_keys=True) == before


def test_validation_commands_are_frozen_before_mutation(tmp_path: Path, monkeypatch: Any) -> None:
    """The report prints precisely the operative plan checked before the first write."""
    _init_fixture_repo(tmp_path)
    calls = []

    def plan(**_kwargs: Any) -> str:
        assert not (tmp_path / CHECKLIST).exists()
        calls.append("planned")
        return "python owned-validation.py"

    monkeypatch.setattr(bootstrap, "format_validation_plan", plan)
    output = _run_bootstrap(tmp_path, "--write", "--draft-marker", "never")
    assert calls == ["planned"]
    assert _section(output, "Runnable Validation Plan").strip() == "python owned-validation.py"
    assert (tmp_path / CHECKLIST).is_file()
