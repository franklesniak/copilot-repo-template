"""Exercise committed adoption evidence with isolated real Git repositories."""

from __future__ import annotations

import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path
from runpy import run_path
from types import FunctionType, SimpleNamespace
from typing import Any, NoReturn, cast

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / ".template-sync/scripts/check_committed_adoption_artifacts.py"
)
TODO = "_TODO-repo-init.md"
JOURNAL = "_ADOPTION-DIFFICULTIES.md"
MARKER = ".template-sync/marker.yml"


@pytest.fixture(autouse=True)
def owned_git_environment(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    bounded_core: Any,
) -> None:
    """Own all fixture Git channels, including in-process policy probes."""
    assert callable(bounded_core.run_bounded_process)
    owned = tmp_path_factory.mktemp("committed-artifacts-git")
    home = owned / "home"
    xdg = owned / "xdg"
    template = owned / "empty-template"
    for directory in (home, xdg / "git", template):
        directory.mkdir(parents=True)
    global_config = home / ".gitconfig"
    # Older Git's conservative preflight rejects even an empty fsmonitor key.
    global_config.write_text("[core]\nuseBuiltinFSMonitor = false\n", encoding="utf-8")
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg),
        "GIT_CONFIG_GLOBAL": str(global_config),
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TEMPLATE_DIR": str(template),
    }.items():
        monkeypatch.setenv(name, value)


def git(repo: Path, *arguments: str) -> str:
    """Run fixture Git with bounded bytes and explicit monitor overrides."""
    core = importlib.import_module("instruction_contract_core")
    result = core.run_bounded_process(
        [
            "git",
            "--no-optional-locks",
            "-c",
            "core.fsmonitor=",
            "-c",
            "core.useBuiltinFSMonitor=false",
            *arguments,
        ],
        cwd=repo,
        env=dict(os.environ),
    )
    assert result.returncode == 0, (arguments, result.stderr)
    return cast(bytes, result.stdout).decode("utf-8").strip()


def write(repo: Path, path: str, contents: str) -> None:
    """Write a named fixture file."""
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(contents, encoding="utf-8")


def commit(repo: Path, title: str) -> str:
    """Commit only the fixture's already staged changes."""
    git(repo, "commit", "--quiet", "-m", title)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def adoption_repo(tmp_path: Path) -> Path:
    """Create an isolated downstream worktree with an initial commit."""
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "config", "user.name", "Fixture Maintainer")
    git(tmp_path, "config", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "commit.gpgSign", "false")
    git(tmp_path, "config", "core.autocrlf", "false")
    write(tmp_path, "README.md", "# Example adoption\n")
    git(tmp_path, "add", "--", "README.md")
    commit(tmp_path, "Start example adoption")
    return tmp_path


def expectation(identity: str, kind: str, path: str, source: str) -> dict[str, object]:
    """Build one source record for a fixture."""
    return {"id": identity, "kind": kind, "path": path, "source": source}


def inspect(
    repo: Path,
    reviewed: str,
    inventory: Sequence[dict[str, object]],
    *arguments: str,
    checker: Path = SCRIPT,
) -> subprocess.CompletedProcess[str]:
    """Run the real CLI and require unchanged commit, index and working files."""
    head = git(repo, "rev-parse", "HEAD")
    index_path = repo / ".git/index"
    index = index_path.read_bytes()
    status = git(repo, "status", "--porcelain=v1", "--untracked-files=all", "--ignored")
    files = {
        path.relative_to(repo): path.read_bytes()
        for path in repo.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(repo).parts
    }
    payload = json.dumps(list(inventory), ensure_ascii=False).encode("utf-8")
    assert len(payload) <= 1024 * 1024, "Owned expectation fixture exceeds its input bound"
    core = importlib.import_module("instruction_contract_core")
    with tempfile.TemporaryFile() as supplied:
        supplied.write(payload)
        supplied.seek(0)
        captured = core.run_bounded_process(
            [
                sys.executable,
                str(checker),
                "--repo-root",
                str(repo),
                "--reviewed-commit",
                reviewed,
                "--expectations",
                "-",
                *arguments,
            ],
            stdin=supplied,
            cwd=repo,
            env=dict(os.environ),
        )
    result = subprocess.CompletedProcess(
        captured.args,
        captured.returncode,
        cast(bytes, captured.stdout).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"),
        cast(bytes, captured.stderr).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"),
    )
    assert git(repo, "rev-parse", "HEAD") == head
    assert index_path.read_bytes() == index
    assert git(repo, "status", "--porcelain=v1", "--untracked-files=all", "--ignored") == status
    assert {
        path.relative_to(repo): path.read_bytes()
        for path in repo.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(repo).parts
    } == files
    return result


@pytest.mark.parametrize("present", [False, True])
def test_explicit_absence_reports_no_entry_and_keeps_unexpected_presence_open(
    adoption_repo: Path, present: bool
) -> None:
    """An absence expectation reports its real requirement and rejects committed presence."""
    if present:
        write(adoption_repo, TODO, "# Owned committed checklist\n")
        git(adoption_repo, "add", "--", TODO)
        git(adoption_repo, "commit", "-m", "Add owned checklist fixture")
    reviewed = git(adoption_repo, "rev-parse", "HEAD")
    row = expectation("absent-checklist", "absent", TODO, "Selected flow requires no checklist")
    result = inspect(adoption_repo, reviewed, [row])
    assert result.returncode == (1 if present else 0), result.stderr
    assert (
        'Source "Selected flow requires no checklist" (absent, expected no entry)' in result.stdout
    )
    assert "expected file" not in result.stdout
    status = "unexpected presence" if present else "explicitly absent"
    assert f"absent-checklist [{status}]" in result.stdout


@pytest.mark.parametrize("case", ("untracked", "ignored", "intent-to-add", "staged"))
def test_claim_checks_committed_presence(adoption_repo: Path, case: str) -> None:
    """Local-only files do not close a claim, including an intent-to-add placeholder."""
    reviewed = git(adoption_repo, "rev-parse", "HEAD")
    write(adoption_repo, JOURNAL, "# Adoption difficulties\n")
    if case == "ignored":
        (adoption_repo / ".git/info").mkdir(parents=True, exist_ok=True)
        with (adoption_repo / ".git/info/exclude").open("a", encoding="utf-8") as exclude:
            exclude.write(f"\n/{JOURNAL}\n")
    elif case == "intent-to-add":
        git(adoption_repo, "add", "-N", "--", JOURNAL)
    elif case == "staged":
        git(adoption_repo, "add", "--", JOURNAL)
    claim = expectation(
        "pull-journal", "claimed", JOURNAL, "PR says it includes the adoption journal"
    )
    result = inspect(adoption_repo, reviewed, [claim])
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert result.stderr == ""
    assert 'pull-journal [open] "_ADOPTION-DIFFICULTIES.md"' in result.stdout
    assert "Reviewed tree missing" in result.stdout
    observed = {
        "ignored": "index unchanged; working tree ignored file",
        "untracked": "index unchanged; working tree untracked file",
        "intent-to-add": "index unchanged; working tree untracked file",
        "staged": "index staged-only addition; working tree file",
    }[case]
    assert observed in result.stdout
    assert "Withhold clean finalization" in result.stdout


def test_exact_reviewed_commit_and_entry_kind(adoption_repo: Path) -> None:
    """A directory or a regular file committed after the intended review cannot satisfy it."""
    old = git(adoption_repo, "rev-parse", "HEAD")
    write(adoption_repo, f"{JOURNAL}/notes.md", "# A directory at the promised path\n")
    git(adoption_repo, "add", "--", JOURNAL)
    directory = commit(adoption_repo, "Add directory")
    git(adoption_repo, "rm", "--quiet", "-r", "--", JOURNAL)
    write(adoption_repo, JOURNAL, "# Adoption journal\n")
    git(adoption_repo, "add", "--", JOURNAL)
    delivered = commit(adoption_repo, "Deliver the journal file")
    claim = expectation("pull-journal", "claimed", JOURNAL, "Adoption PR description")
    for revision, label in ((old, "missing"), (directory, "directory")):
        result = inspect(adoption_repo, revision, [claim])
        assert result.returncode == 1, result.stderr
        assert f"Reviewed commit {revision}" in result.stdout
        assert f"Local HEAD {delivered}" in result.stdout
        assert f"Reviewed tree {label}" in result.stdout
        assert "Local evidence HEAD file" in result.stdout
    directory_claim = {**claim, "entry": "directory"}
    assert inspect(adoption_repo, directory, [directory_claim]).returncode == 0
    result = inspect(adoption_repo, delivered, [claim])
    assert result.returncode == 0, result.stderr
    assert "pull-journal [present]" in result.stdout


def test_symlink_in_reviewed_tree_is_not_a_file(adoption_repo: Path) -> None:
    """Distinguish a Git symlink blob without needing OS symlink privileges."""
    write(adoption_repo, "link-target.txt", "README.md")
    blob = git(adoption_repo, "hash-object", "-w", "link-target.txt")
    git(adoption_repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},{JOURNAL}")
    reviewed = commit(adoption_repo, "Record a Git symlink entry")
    result = inspect(adoption_repo, reviewed, [expectation("journal", "claimed", JOURNAL, "PR")])
    assert result.returncode == 1, result.stderr
    assert "Reviewed tree symlink" in result.stdout


@pytest.mark.parametrize("change", ("deleted", "renamed"))
def test_reports_committed_and_staged_removal(adoption_repo: Path, change: str) -> None:
    """Report Git's deletion and rename evidence without transferring an exact-path claim."""
    write(adoption_repo, JOURNAL, "# Journal\n\nExample adoption note.\n")
    git(adoption_repo, "add", "--", JOURNAL)
    base = commit(adoption_repo, "Deliver journal")
    if change == "deleted":
        git(adoption_repo, "rm", "--quiet", "--", JOURNAL)
        evidence = "deleted"
    else:
        git(adoption_repo, "mv", "--", JOURNAL, "renamed-journal.md")
        evidence = 'renamed to "renamed-journal.md"'
    claim = expectation("original-journal", "claimed", JOURNAL, "PR expects original journal path")
    staged = inspect(adoption_repo, base, [claim])
    assert staged.returncode == 0, staged.stderr
    assert f"index {evidence}" in staged.stdout
    reviewed = commit(adoption_repo, f"Artifact was {change}")
    result = inspect(adoption_repo, reviewed, [claim], "--comparison-commit", base)
    assert result.returncode == 1, result.stderr
    assert "Reviewed tree missing" in result.stdout
    assert f"Committed change {evidence}" in result.stdout


def test_each_source_stays_independent(adoption_repo: Path) -> None:
    """Only the owner disposition on its own row clears a discretionary claim."""
    reviewed = git(adoption_repo, "rev-parse", "HEAD")
    claim = expectation("pr-journal", "claimed", JOURNAL, "PR will deliver an adoption journal")
    revised = {**claim, "source": "PR now says the journal is part of this change"}
    assert inspect(adoption_repo, reviewed, [revised]).returncode == 1

    withdrawn = {
        **claim,
        "disposition": {"action": "withdrawn", "owner": "maintainer", "evidence": "PR reply 41"},
    }
    deferred = {
        **expectation("optional-marker", "optional", MARKER, "Optional bootstrap draft"),
        "disposition": {"action": "deferred", "owner": "maintainer", "evidence": "Scope record 6"},
    }
    absent = expectation("absent-checklist", "absent", TODO, "No checklist for this selected flow")
    result = inspect(adoption_repo, reviewed, [withdrawn, deferred, absent])
    assert result.returncode == 0, result.stderr
    assert "pr-journal [withdrawn]" in result.stdout
    assert "optional-marker [deferred]" in result.stdout
    assert "absent-checklist [explicitly absent]" in result.stdout
    assert 'Recorded owner "maintainer", evidence "PR reply 41"' in result.stdout
    needed = expectation("flow-journal", "required", JOURNAL, "Selected evidence-capture flow")
    second = expectation("commit-journal", "claimed", JOURNAL, "Commit description")
    result = inspect(adoption_repo, reviewed, [withdrawn, deferred, absent, needed, second])
    assert result.returncode == 1, result.stderr
    assert "flow-journal [open]" in result.stdout
    assert "commit-journal [open]" in result.stdout
    assert "pr-journal [withdrawn]" in result.stdout
    invalid = {**needed, "disposition": withdrawn["disposition"]}
    rejected = inspect(adoption_repo, reviewed, [invalid])
    assert rejected.returncode == 2
    assert "Only discretionary expectations" in rejected.stderr


def test_optional_and_separate_validation_results(adoption_repo: Path) -> None:
    """Use the committed check independently of a deliberately separate contents check."""
    reviewed = git(adoption_repo, "rev-parse", "HEAD")
    write(adoption_repo, JOURNAL, "# Public fixture\n\nValidation fixture passes.\n")
    assert "Validation fixture passes" in (adoption_repo / JOURNAL).read_text(encoding="utf-8")
    optional = expectation("optional-marker", "optional", MARKER, "Draft output never claimed")
    claim = expectation("journal", "claimed", JOURNAL, "Finalization summary")
    missing = inspect(adoption_repo, reviewed, [optional, claim])
    assert missing.returncode == 1
    assert "optional-marker [optional]" in missing.stdout
    assert "journal [open]" in missing.stdout

    write(adoption_repo, JOURNAL, "# Public fixture\n\nA separate content check fails.\n")
    git(adoption_repo, "add", "--", JOURNAL)
    delivered = commit(adoption_repo, "Include the journal")
    assert "Validation fixture passes" not in (adoption_repo / JOURNAL).read_text(encoding="utf-8")
    committed = inspect(adoption_repo, delivered, [optional, claim])
    assert committed.returncode == 0
    assert "journal [present]" in committed.stdout


@pytest.mark.parametrize(
    "path", ("../outside.md", ".git/config", "GIT~1/config", "C:/outside.md", "folder/x.md:stream")
)
def test_rejects_nonportable_input_before_checking_paths(adoption_repo: Path, path: str) -> None:
    """Exact portable paths exclude traversal, Git metadata and filesystem aliases."""
    reviewed = git(adoption_repo, "rev-parse", "HEAD")
    result = inspect(adoption_repo, reviewed, [expectation("path", "claimed", path, "PR")])
    assert result.returncode == 2
    assert result.stdout == ""
    assert "path" in result.stderr
    assert path not in result.stderr


def test_literal_path_and_full_object_id(adoption_repo: Path) -> None:
    """Use literal exact spelling and require a commit identity rather than a moving ref."""
    write(adoption_repo, "notes/[phase].md", "# Phase notes\n")
    git(adoption_repo, "add", "--", "notes/[phase].md")
    reviewed = commit(adoption_repo, "Add the exact path")
    claim = expectation("phase", "claimed", "notes/[phase].md", "Review handoff")
    assert inspect(adoption_repo, reviewed, [claim]).returncode == 0
    for ref in ("HEAD", reviewed[:10], git(adoption_repo, "rev-parse", "HEAD^{tree}")):
        result = inspect(adoption_repo, ref, [claim])
        assert result.returncode == 2
        assert "full object ID" in result.stderr


@pytest.mark.parametrize("expected_entry", ("file", "directory"))
def test_staged_directory_children_are_not_untracked(
    adoption_repo: Path, expected_entry: str
) -> None:
    """Staged children explain the directory without satisfying a reviewed expectation."""
    before = git(adoption_repo, "rev-parse", "HEAD")
    path = f"{JOURNAL}/entry.md"
    write(adoption_repo, path, "# Synthetic directory entry\n")
    git(adoption_repo, "add", "--", path)
    row = {**expectation("claim", "claimed", JOURNAL, "PR description"), "entry": expected_entry}
    pending = inspect(adoption_repo, before, [row])
    assert pending.returncode == 1, pending.stderr
    assert "index staged-only directory; working tree directory" in pending.stdout
    assert "Reviewed tree missing" in pending.stdout
    assert "untracked directory" not in pending.stdout

    committed = commit(adoption_repo, "Commit journal directory")
    result = inspect(adoption_repo, committed, [row])
    assert result.returncode == (0 if expected_entry == "directory" else 1), result.stderr
    assert "Reviewed tree directory" in result.stdout


@pytest.fixture
def byte_checker(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Load the real reader functions without creating a Git fixture or child."""
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    return run_path(str(SCRIPT))


@pytest.mark.parametrize("with_repository", [False, True])
def test_checker_capture_uses_selected_profile_and_environment(
    byte_checker: dict[str, Any],
    bounded_core: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    with_repository: bool,
) -> None:
    """Bound every checker query while retaining real policy configuration channels."""
    preserved = {
        "GIT_CONFIG_GLOBAL": str(tmp_path / "owned-global"),
        "GIT_CONFIG_SYSTEM": str(tmp_path / "owned-system"),
        "GIT_CONFIG_PARAMETERS": "'fixture.intent=kept'",
    }
    for name, value in preserved.items():
        monkeypatch.setenv(name, value)
    removed = ("GIT_TEST_FSMONITOR", "GIT_DIR", "GIT_TRACE")
    for name in removed:
        monkeypatch.setenv(name, "owned-unused-sentinel")
    calls: list[list[str]] = []

    def capture(arguments: Sequence[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(list(arguments))
        assert options["timeout_seconds"] == 60
        assert options["maximum_retained_bytes"] == 8 * 1024 * 1024
        assert options["stop_wait_seconds"] == 2
        assert options["collection_seconds"] == 2
        environment = options["env"]
        for name, value in preserved.items():
            assert environment[name] == value
        for name in removed:
            assert name not in environment
        assert environment["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert environment["GIT_TERMINAL_PROMPT"] == "0"
        return subprocess.CompletedProcess(arguments, 7, b"owned\xff", b"detail\xfe")

    monkeypatch.setattr(bounded_core, "run_bounded_process", capture)
    repo = tmp_path if with_repository else None
    result = byte_checker["capture_source_git"](repo, ["--version"])
    expected = ["git", "--no-replace-objects"]
    if repo is not None:
        expected.extend(("-C", str(repo)))
    assert calls == [[*expected, "--version"]]
    assert (result.returncode, result.stdout, result.stderr) == (7, b"owned\xff", b"detail\xfe")


@pytest.mark.parametrize(
    ("raw", "code", "expected"),
    ((b"\0", 0, b""), (b" \xff\r\n\0", 0, b" \xff\r\n"), (b"", 1, b""), (b"detail", 7, b"detail")),
)
def test_opt_in_config_scalar_preserves_bytes_and_status(
    byte_checker: dict[str, Any], tmp_path: Path, raw: bytes, code: int, expected: bytes
) -> None:
    """One framing terminator is removed without decoding or stripping the value."""
    module = importlib.import_module("materialize_downstream_adoption")
    calls: list[tuple[Path | None, list[str]]] = []

    def capture(repo: Path | None, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        calls.append((repo, list(args)))
        return subprocess.CompletedProcess(list(args), code, raw, b"owned detail\xff")

    result = module.effective_git_config_value(tmp_path, "fixture.value", byte_runner=capture)
    assert calls == [(tmp_path, ["config", "-z", "--get", "fixture.value"])]
    assert (result.returncode, result.stdout, result.stderr) == (
        code,
        expected,
        b"owned detail\xff",
    )


@pytest.mark.parametrize(
    ("raw", "code"),
    ((b"", 0), (b"missing", 0), (b"a\0b\0", 0), (b"x\0trailing", 0), (b"unexpected", 1)),
)
def test_opt_in_config_scalar_rejects_incomplete_evidence(
    byte_checker: dict[str, Any], tmp_path: Path, raw: bytes, code: int
) -> None:
    """Missing, multiple and unexpected scalar records fail before interpretation."""
    module = importlib.import_module("materialize_downstream_adoption")

    def capture(repo: Path | None, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        assert repo == tmp_path
        return subprocess.CompletedProcess(list(args), code, raw, b"")

    with pytest.raises(module.MaterializationError, match="Git configuration"):
        module.local_git_config_value(tmp_path, "fixture.value", byte_runner=capture)


def test_opt_in_config_keys_preserve_native_record_content(
    byte_checker: dict[str, Any], tmp_path: Path
) -> None:
    """A line break inside a framed key is not another record or display escape."""
    module = importlib.import_module("materialize_downstream_adoption")

    def capture(repo: Path | None, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        assert repo == tmp_path
        assert list(args) == ["config", "-z", "--name-only", "--get-regexp", "owned-pattern"]
        return subprocess.CompletedProcess(
            list(args), 0, b"core.fsmonitor\0remote.line\nname.promisor\0", b""
        )

    assert module.git_config_key_names(tmp_path, "owned-pattern", byte_runner=capture) == (
        "core.fsmonitor",
        "remote.line\nname.promisor",
    )


@pytest.mark.parametrize(
    ("raw", "code"),
    ((b"", 0), (b"missing", 0), (b"\0", 0), (b"a\0\0", 0), (b"unexpected", 1)),
)
def test_opt_in_config_keys_reject_incomplete_evidence(
    byte_checker: dict[str, Any], tmp_path: Path, raw: bytes, code: int
) -> None:
    """Framing and missing-match status cannot silently discard key evidence."""
    module = importlib.import_module("materialize_downstream_adoption")

    def capture(repo: Path | None, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        assert repo == tmp_path
        return subprocess.CompletedProcess(list(args), code, raw, b"")

    with pytest.raises(module.MaterializationError, match="Git configuration"):
        module.git_config_key_names(tmp_path, "owned-pattern", byte_runner=capture)


def test_opt_in_config_keys_handle_native_decoding_failure(
    byte_checker: dict[str, Any], tmp_path: Path
) -> None:
    """Representable keys round trip; native decoding errors reach the caller unchanged."""
    module = importlib.import_module("materialize_downstream_adoption")
    raw_key = b"remote.\xff.promisor"

    def capture(repo: Path | None, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        assert repo == tmp_path
        return subprocess.CompletedProcess(list(args), 0, raw_key + b"\0", b"")

    try:
        expected = os.fsdecode(raw_key)
    except UnicodeError:
        with pytest.raises(UnicodeError):
            module.git_config_key_names(tmp_path, "owned-pattern", byte_runner=capture)
    else:
        assert module.git_config_key_names(tmp_path, "owned-pattern", byte_runner=capture) == (
            expected,
        )


def test_opt_in_config_decoder_error_uses_public_error_boundary(
    byte_checker: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Native evidence decoding failures return the existing generic public diagnostic."""
    main = byte_checker["main"]

    def root_record(repo: Path, *args: str) -> bytes:
        assert repo == tmp_path
        return os.fsencode(str(tmp_path)) + b"\n"

    def native_error(*, byte_runner: Any) -> NoReturn:
        assert byte_runner is byte_checker["capture_source_git"]
        raise UnicodeDecodeError("utf-8", b"owned\xff", 5, 6, "owned invalid evidence")

    monkeypatch.setitem(main.__globals__, "git", root_record)
    monkeypatch.setitem(main.__globals__, "detect_git_version", native_error)
    assert (
        main(
            [
                "--repo-root",
                str(tmp_path),
                "--reviewed-commit",
                "a" * 40,
                "--expectations",
                "-",
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Unable to read adoption artifact evidence.\n"


def test_opt_in_config_preserves_legacy_default_calls(
    byte_checker: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Omitting the runner keeps legacy arguments, text results and call forms."""
    module = importlib.import_module("materialize_downstream_adoption")
    calls: list[list[str]] = []

    def legacy(repo: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        assert repo == tmp_path
        calls.append(list(args))
        return subprocess.CompletedProcess(list(args), 0, "fixture.key\n", "")

    monkeypatch.setattr(module, "run_source_git", legacy)
    assert module.effective_git_config_value(tmp_path, "fixture.key").stdout == "fixture.key\n"
    assert module.local_git_config_value(tmp_path, "fixture.key").stdout == "fixture.key\n"
    assert module.git_config_key_names(tmp_path, "owned-pattern") == ("fixture.key",)
    assert calls == [
        ["config", "--get", "fixture.key"],
        ["config", "--local", "--get", "fixture.key"],
        ["config", "--name-only", "--get-regexp", "owned-pattern"],
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    (
        (b"", {}),
        (b"A\0notes/\xc3\xa9.md\0", {"notes/é.md": "added"}),
        (b"M100\0rewrite\0", {"rewrite": "modified"}),
        (b"A\0line\xe2\x80\xa8separator\0", {"line\u2028separator": "added"}),
        (
            b"R100\0old\tname\0new\nname\0",
            {"old\tname": 'renamed to "new\\nname"', "new\nname": 'renamed from "old\\tname"'},
        ),
        (
            b"C100\0source\0target\0",
            {"source": 'copied to "target"', "target": 'copied from "source"'},
        ),
    ),
)
def test_byte_grammar_complete_changes(
    byte_checker: dict[str, Any], raw: bytes, expected: dict[str, str]
) -> None:
    """Preserve complete valid semantic names, status meaning and rename arity."""
    assert byte_checker["changed_paths"](raw) == expected


@pytest.mark.parametrize(
    "raw",
    (
        b"A\0path",
        b"A\0\0",
        b"R100\0source\0",
        b"R\0source\0target\0",
        b"M101\0path\0",
        b"Q\0path\0",
        b"A1\0path\0",
        b"A\0bad\xff\0",
        b"A\0good\0M\0bad\xff\0",
        b"\0",
    ),
)
def test_byte_grammar_rejects_incomplete_changes(byte_checker: dict[str, Any], raw: bytes) -> None:
    """A complete-looking prefix cannot hide malformed or invalid later evidence."""
    with pytest.raises(byte_checker["ArtifactCheckError"]):
        byte_checker["changed_paths"](raw)


@pytest.mark.parametrize("width", (40, 64))
@pytest.mark.parametrize(
    ("metadata", "expected"),
    (
        (b"100644 blob", "file"),
        (b"100755 blob", "file"),
        (b"120000 blob", "symlink"),
        (b"040000 tree", "directory"),
        (b"160000 commit", "gitlink"),
        (b"100664 blob", "incompatible entry"),
    ),
)
def test_byte_grammar_tree_reader(
    byte_checker: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    width: int,
    metadata: bytes,
    expected: str,
) -> None:
    """Use the actual reader and retain ancestor, mode/type and object-width meaning."""
    revision = "a" * width
    rows = (
        b"040000 tree "
        + b"b" * width
        + b"\tfolder\0"
        + metadata
        + b" "
        + b"c" * width
        + b"\tfolder/wanted\0"
    )
    calls: list[tuple[str, ...]] = []

    def observe(repo: Path, *arguments: str) -> bytes:
        assert repo == tmp_path
        calls.append(arguments)
        return rows

    monkeypatch.setitem(byte_checker["tree_kind"].__globals__, "git", observe)
    assert byte_checker["tree_kind"](tmp_path, revision, "folder/wanted") == expected
    assert calls == [
        (
            "--literal-pathspecs",
            "ls-tree",
            "-z",
            "-t",
            "--full-tree",
            revision,
            "--",
            "folder/wanted",
        )
    ]


@pytest.mark.parametrize(
    "rows",
    (
        b"100644 blob " + b"a" * 40 + b"\twanted",
        b"100644 tree " + b"a" * 40 + b"\twanted\0",
        b"100644 blob " + b"a" * 39 + b"\twanted\0",
        b"100644 blob " + b"g" * 40 + b"\twanted\0",
        b"100644  blob " + b"a" * 40 + b"\twanted\0",
        b"100644 blob " + b"a" * 40 + b" wanted\0",
        b"100644 blob " + b"a" * 40 + b"\tbad\xff\0",
        b"100644 blob " + b"a" * 40 + b"\twanted\0bad\0",
    ),
)
def test_byte_grammar_tree_rejects_every_bad_row(
    byte_checker: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: bytes
) -> None:
    """Validate later rows even when the requested valid match appears first."""
    calls: list[tuple[str, ...]] = []

    def observe(repo: Path, *arguments: str) -> bytes:
        calls.append(arguments)
        return rows

    monkeypatch.setitem(byte_checker["tree_kind"].__globals__, "git", observe)
    with pytest.raises(byte_checker["ArtifactCheckError"]):
        byte_checker["tree_kind"](tmp_path, "a" * 40, "wanted")
    assert len(calls) == 1 and calls[0][-1] == "wanted"


@pytest.mark.parametrize(
    ("raw", "survives"),
    (
        (b"folder/gone\0", False),
        (b"folder/gone\0folder/still-\xc3\xa9\0", True),
    ),
)
def test_byte_grammar_descendant_reader(
    byte_checker: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raw: bytes,
    survives: bool,
) -> None:
    """Observe the actual descendant branch with independent expected index state."""
    calls: list[tuple[str, ...]] = []

    def observe(repo: Path, *arguments: str) -> bytes:
        calls.append(arguments)
        return raw

    monkeypatch.setitem(byte_checker["index_observation"].__globals__, "git", observe)
    observed = byte_checker["index_observation"](
        tmp_path, "folder", "directory", "a" * 40, "directory", {"folder/gone": "deleted"}
    )
    assert observed.contains_path is survives
    assert observed.label == "descendant removals staged"
    assert len(calls) == 1 and "--name-only" in calls[0] and "-z" in calls[0]


@pytest.mark.parametrize("raw", (b"folder/still\0bad\xff\0", b"folder/still\0unterminated"))
def test_byte_grammar_descendant_cannot_shortcut(
    byte_checker: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: bytes
) -> None:
    """An early surviving descendant cannot bypass later UTF8/framing validation."""
    calls: list[tuple[str, ...]] = []

    def observe(repo: Path, *arguments: str) -> bytes:
        calls.append(arguments)
        return raw

    monkeypatch.setitem(byte_checker["index_observation"].__globals__, "git", observe)
    with pytest.raises(byte_checker["ArtifactCheckError"]):
        byte_checker["index_observation"](
            tmp_path, "folder", "directory", "a" * 40, "directory", {"folder/gone": "deleted"}
        )
    assert len(calls) == 1


@pytest.mark.parametrize("width", (40, 64))
@pytest.mark.parametrize("reader", ("pinned_commit", "head_commit"))
def test_byte_grammar_commit_queries_capture_bytes(
    byte_checker: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    width: int,
    reader: str,
) -> None:
    """Keep full canonical identities and inspect every actual raw-mode query."""
    identity = "a" * width
    calls: list[bool] = []

    def observe(
        repo: Path, arguments: Sequence[str], *, text: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        calls.append(text)
        return subprocess.CompletedProcess(arguments, 0, identity.encode("ascii") + b"\n", b"")

    monkeypatch.setitem(byte_checker[reader].__globals__, "run_source_git", observe)
    args = (tmp_path, identity.upper()) if reader == "pinned_commit" else (tmp_path,)
    assert byte_checker[reader](*args) == identity
    assert calls == ([False] if reader == "pinned_commit" else [False, False])


@pytest.mark.parametrize("width", (40, 64))
def test_byte_grammar_parent_identity(byte_checker: dict[str, Any], width: int) -> None:
    """Read the full parent record without restricting valid multi-parent commits."""
    reviewed, first, second = "a" * width, "b" * width, "c" * width
    assert byte_checker["comparison_parent"](f"{reviewed}\n".encode("ascii"), reviewed) is None
    assert (
        byte_checker["comparison_parent"](
            f"{reviewed} {first} {second}\n".encode("ascii"), reviewed
        )
        == first
    )


@pytest.mark.parametrize(
    "raw",
    (
        b"a" * 40,
        b"d" * 40 + b"\n",
        b"a" * 40 + b" " + b"b" * 39 + b"\n",
        b"a" * 40 + b"  " + b"b" * 40 + b"\n",
        b"a" * 40 + b" " + b"g" * 40 + b"\n",
    ),
)
def test_byte_grammar_parent_refuses_partial_identity(
    byte_checker: dict[str, Any], raw: bytes
) -> None:
    """Wrong, abbreviated or incomplete identity records do not select a parent."""
    with pytest.raises(byte_checker["ArtifactCheckError"]):
        byte_checker["comparison_parent"](raw, "a" * 40)


def test_byte_grammar_native_root_preserves_whitespace(
    byte_checker: dict[str, Any], tmp_path: Path
) -> None:
    """Preserve native text before filesystem access; do not claim NT names exist."""
    expected = str(tmp_path) + " \t"
    assert byte_checker["native_root_text"](os.fsencode(expected) + b"\n") == expected


@pytest.mark.skipif(
    os.name == "nt", reason="Requires POSIX native surrogate-escaped filesystem identity."
)
def test_byte_grammar_native_root_preserves_posix_bytes(byte_checker: dict[str, Any]) -> None:
    """A native invalid-UTF8 path byte is not a semantic Git-name failure."""
    assert byte_checker["native_root_text"](b"/tmp/native-\xff \r\n") == "/tmp/native-\udcff \r"


@pytest.mark.parametrize("raw", (b"", b"relative\n", b"/bad\0\n", b"\n"))
def test_byte_grammar_native_root_refuses_bad_framing(
    byte_checker: dict[str, Any], raw: bytes
) -> None:
    """Incomplete or nonabsolute root evidence is controlled, not normalized away."""
    with pytest.raises(byte_checker["ArtifactCheckError"]):
        byte_checker["native_root_text"](raw)


@pytest.mark.parametrize("valid", (False, True))
def test_byte_grammar_main_root_boundary(
    byte_checker: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    valid: bool,
) -> None:
    """Reach real main and prove valid siblings reach the next seam exactly once."""
    calls: list[str] = []

    def observe(repo: Path, *arguments: str) -> bytes:
        calls.append("git")
        return os.fsencode(str(tmp_path)) + b"\n" if valid else b"relative\n"

    def version_boundary(*, byte_runner: Any) -> NoReturn:
        assert byte_runner is byte_checker["capture_source_git"]
        calls.append("version")
        raise RepositoryBoundaryReached

    monkeypatch.setitem(byte_checker["main"].__globals__, "git", observe)
    monkeypatch.setitem(byte_checker["main"].__globals__, "detect_git_version", version_boundary)
    arguments = ["--repo-root", str(tmp_path), "--reviewed-commit", "a" * 40, "--expectations", "-"]
    if valid:
        with pytest.raises(RepositoryBoundaryReached):
            byte_checker["main"](arguments)
        assert calls == ["git", "version"]
    else:
        assert byte_checker["main"](arguments) == 2
        captured = capsys.readouterr()
        assert captured.out == "" and "Malformed Git worktree-root evidence" in captured.err
        assert str(tmp_path) not in captured.err
        assert calls == ["git"]


class RepositoryBoundaryReached(Exception):
    """Identify the first real repository boundary without performing I/O."""


@pytest.fixture
def argument_main(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[FunctionType, list[tuple[str, object]]]:
    """Instrument main's first path/Git operations after ordinary module loading."""
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    main = cast(FunctionType, run_path(str(SCRIPT))["main"])
    calls: list[tuple[str, object]] = []

    class UnreadPath:
        def __init__(self, value: object) -> None:
            calls.append(("path", value))
            raise RepositoryBoundaryReached

        @staticmethod
        def cwd() -> NoReturn:
            calls.append(("cwd", None))
            raise RepositoryBoundaryReached

    def unread_git(*arguments: object) -> NoReturn:
        calls.append(("git", arguments))
        raise RepositoryBoundaryReached

    monkeypatch.setitem(main.__globals__, "Path", UnreadPath)
    monkeypatch.setitem(main.__globals__, "git", unread_git)
    return main, calls


@pytest.mark.parametrize(
    "option", ("--repo-root", "--reviewed-commit", "--comparison-commit", "--expectations")
)
def test_raw_empty_option_precedes_repository_access(
    argument_main: tuple[FunctionType, list[tuple[str, object]]],
    capsys: pytest.CaptureFixture[str],
    option: str,
) -> None:
    """Refuse every effective empty value before Path/default/Git/content reads."""
    main, calls = argument_main
    with pytest.raises(SystemExit) as error:
        main(["--reviewed-commit", "a" * 40, "--expectations", "-", option, ""])
    captured = capsys.readouterr()
    assert error.value.code == 2 and captured.out == ""
    assert f"{option} requires a nonempty value." in captured.err
    assert calls == []


@pytest.mark.parametrize(
    ("arguments", "diagnostic"),
    (
        (["--repo-root", "", "--expectations", "-"], "required: --reviewed-commit"),
        (
            ["--reviewed-commit", "a" * 40, "--expectations", "-", "--repo-root", "", "--unknown"],
            "unrecognized arguments: --unknown",
        ),
        (
            ["--reviewed-commit", "a" * 40, "--expectations", "-", "--repo-root"],
            "expected one argument",
        ),
    ),
)
def test_raw_empty_keeps_parser_error_precedence(
    argument_main: tuple[FunctionType, list[tuple[str, object]]],
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    diagnostic: str,
) -> None:
    """Keep syntax and missing-required errors ahead of effective-value checks."""
    main, calls = argument_main
    with pytest.raises(SystemExit) as error:
        main(arguments)
    captured = capsys.readouterr()
    assert error.value.code == 2 and captured.out == ""
    assert diagnostic in captured.err
    assert "requires a nonempty value" not in captured.err
    assert calls == []


@pytest.mark.parametrize(
    ("arguments", "boundary"),
    (
        ([], ("cwd", None)),
        (["--repo-root", "  "], ("path", "  ")),
        (["--repo-root", "native-\udcff"], ("path", "native-\udcff")),
        (["--expectations", "  "], ("cwd", None)),
    ),
)
def test_raw_empty_preserves_nonempty_and_omitted_values(
    argument_main: tuple[FunctionType, list[tuple[str, object]]],
    arguments: list[str],
    boundary: tuple[str, object],
) -> None:
    """Reach the first boundary exactly once for defaults, stdin and raw path values."""
    main, calls = argument_main
    with pytest.raises(RepositoryBoundaryReached):
        main(["--reviewed-commit", "a" * 40, "--expectations", "-", *arguments])
    assert calls == [boundary]


def test_empty_comparison_is_a_usage_error(adoption_repo: Path) -> None:
    """An explicitly empty comparison cannot silently select the default."""
    head = git(adoption_repo, "rev-parse", "HEAD")
    row = expectation("journal", "claimed", JOURNAL, "PR description")
    result = inspect(adoption_repo, head, [row], "--comparison-commit", "")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "full object ID" in result.stderr


def test_utf8_inventory_stdin_and_file(
    adoption_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep source attribution independent of the console code page."""
    path = "local-inventory.json"
    row = expectation("notes", "optional", JOURNAL, "Caf\u00e9 adoption notes")
    head = git(adoption_repo, "rev-parse", "HEAD")
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    write(adoption_repo, path, json.dumps([row], ensure_ascii=False))
    for args in ((), ("--expectations", path)):
        result = inspect(adoption_repo, head, [row], *args)
        assert result.returncode == 0, result.stderr
        assert r"Caf\u00e9 adoption notes" in result.stdout


def test_deployed_checker_creates_no_bytecode(adoption_repo: Path) -> None:
    """Use the documented invocation with the helper deployed inside the fixture."""
    source = SCRIPT.parents[2]
    for relative in (".template-sync/scripts", ".github/scripts"):
        shutil.copytree(
            source / relative,
            adoption_repo / relative,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    deployed = adoption_repo / SCRIPT.relative_to(source)
    head = git(adoption_repo, "rev-parse", "HEAD")
    row = expectation("journal", "optional", JOURNAL, "Unclaimed optional output")
    assert not list(adoption_repo.rglob("*.pyc"))
    result = inspect(adoption_repo, head, [row], checker=deployed)
    assert result.returncode == 0, result.stderr
    assert not list(adoption_repo.rglob("*.pyc"))


def test_cached_removal_and_replacement_directory(adoption_repo: Path) -> None:
    """Explain the current index and surviving copy without changing the reviewed result."""
    write(adoption_repo, JOURNAL, "# Synthetic journal\n")
    git(adoption_repo, "add", "--", JOURNAL)
    head = commit(adoption_repo, "Deliver the journal in the reviewed commit")
    row = expectation("journal", "claimed", JOURNAL, "PR promises the journal file")

    git(adoption_repo, "rm", "--cached", "--", JOURNAL)
    retained = inspect(adoption_repo, head, [row])
    assert retained.returncode == 0, retained.stderr
    assert "index deleted; working tree untracked file" in retained.stdout
    assert "Reviewed tree file" in retained.stdout

    (adoption_repo / JOURNAL).unlink()
    write(adoption_repo, f"{JOURNAL}/notes.md", "# Staged replacement directory\n")
    git(adoption_repo, "add", "--", JOURNAL)
    replaced = inspect(adoption_repo, head, [row])
    assert replaced.returncode == 0, replaced.stderr
    assert "index deleted, replacement directory staged; working tree directory" in replaced.stdout
    assert "Reviewed tree file" in replaced.stdout


def test_sha256_requires_canonical_full_id(tmp_path: Path) -> None:
    """Reject SHA-256 abbreviations that happen to have the SHA-1 full width."""
    git(tmp_path, "init", "--quiet", "--object-format=sha256")
    git(tmp_path, "config", "user.name", "Fixture Maintainer")
    git(tmp_path, "config", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "commit.gpgSign", "false")
    write(tmp_path, JOURNAL, "# Synthetic journal\n")
    git(tmp_path, "add", "--", JOURNAL)
    head = commit(tmp_path, "Deliver the journal")
    assert len(head) == 64
    row = expectation("journal", "claimed", JOURNAL, "PR promises the journal file")

    result = inspect(tmp_path, head[:40], [row])
    assert result.returncode == 2
    assert result.stderr == "Malformed Git commit identity.\n"
    comparison = inspect(tmp_path, head, [row], "--comparison-commit", head[:40])
    assert comparison.returncode == 2
    assert comparison.stderr == "Malformed Git commit identity.\n"
    assert inspect(tmp_path, head, [row]).returncode == 0


def test_older_git_guards_partial_repository_before_objects(
    adoption_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Apply the shared read-only object policy before resolving the requested commit."""
    git(adoption_repo, "config", "remote.fixture.promisor", "true")
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    loaded = run_path(str(SCRIPT))
    main = loaded["main"]
    version_type = loaded["GitVersion"]
    monkeypatch.setitem(
        main.__globals__, "detect_git_version", lambda **_kwargs: version_type(2, 44)
    )
    status = main(
        ["--repo-root", str(adoption_repo), "--reviewed-commit", "a" * 40, "--expectations", "-"]
    )
    observed = capsys.readouterr()
    assert status == 2 and observed.out == ""
    assert "Unable to guarantee read-only object lookup" in observed.err


@pytest.fixture
def bounded_core(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Load the actual co-retained engine rather than another collector copy."""
    folder = SCRIPT.parents[2] / ".github/scripts"
    monkeypatch.syspath_prepend(str(folder))
    core = importlib.import_module("instruction_contract_core")
    assert core.__file__ is not None
    assert Path(core.__file__).samefile(folder / "instruction_contract_core.py")
    return core


@pytest.mark.parametrize("status", [0, 1, 7])
def test_native_capture_preserves_complete_bytes_and_status(bounded_core: Any, status: int) -> None:
    """Native empty/nonzero statuses and invalid UTF8 remain raw evidence."""
    code = "import os,sys;os.write(1,b'\\x00\\xffraw');os.write(2,b'err\\xfe');sys.exit(int(sys.argv[1]))"
    result = bounded_core.run_bounded_process(
        [sys.executable, "-c", code, str(status)],
        env=dict(os.environ),
        timeout_seconds=5,
        maximum_retained_bytes=64,
    )
    assert result.returncode == status
    assert result.stdout == b"\x00\xffraw" and result.stderr == b"err\xfe"


@pytest.mark.parametrize("stream", [1, 2])
def test_native_capture_refuses_either_stream_overflow(bounded_core: Any, stream: int) -> None:
    """A native zero exit never legitimizes a stream exceeding its retention cap."""
    with pytest.raises(bounded_core.BoundedProcessCaptureError) as caught:
        bounded_core.run_bounded_process(
            [sys.executable, "-c", f"import os;os.write({stream},b'x'*65)"],
            env=dict(os.environ),
            timeout_seconds=5,
            maximum_retained_bytes=16,
        )
    error = caught.value
    assert error.reason == "output-limit"
    assert ("stdout-limit" if stream == 1 else "stderr-limit") in error.flags
    assert (error.stdout if stream == 1 else error.stderr) == b"x" * 16
    assert (error.stderr if stream == 1 else error.stdout) == b""


@pytest.mark.parametrize("stream_name", ["stdout", "stderr"])
@pytest.mark.parametrize("fault", ["read", "close", "empty-nonbytes"])
def test_capture_requires_bytes_eof_and_clean_close(
    bounded_core: Any,
    monkeypatch: pytest.MonkeyPatch,
    stream_name: str,
    fault: str,
) -> None:
    """A completed child cannot legitimize truncated or unsuccessfully closed evidence."""
    original = RuntimeError("owned stream failure")

    class FaultingStream:
        """Return one prefix before an explicitly selected terminal fault."""

        def __init__(self) -> None:
            """Track the independent first-read state."""
            self.first = True

        def read(self, _size: int) -> bytes | bytearray:
            """Return a prefix, followed by the selected failure or real EOF."""
            if self.first:
                self.first = False
                return b"owned prefix"
            if fault == "read":
                raise original
            return bytearray() if fault == "empty-nonbytes" else b""

        def close(self) -> None:
            """Expose a close failure after affirmative byte EOF when selected."""
            if fault == "close":
                raise original

    process = SimpleNamespace(stdout=io.BytesIO(), stderr=io.BytesIO(), returncode=0)
    setattr(process, stream_name, FaultingStream())
    process.wait = lambda *, timeout: 0
    process.kill = lambda: None
    monkeypatch.setattr(bounded_core.subprocess, "Popen", lambda *args, **kwargs: process)
    with pytest.raises(bounded_core.BoundedProcessCaptureError) as caught:
        bounded_core.run_bounded_process(["owned-process-stand-in"], env={})
    error = caught.value
    assert error.reason == "reader" and error.returncode == 0
    assert getattr(error, stream_name) == b"owned prefix"
    assert getattr(error, "stderr" if stream_name == "stdout" else "stdout") == b""
    assert stream_name + "-incomplete" in error.flags
    if fault == "empty-nonbytes":
        assert isinstance(error.__cause__, OSError)
        assert str(error.__cause__) == "Process stream did not return bytes."
    else:
        assert error.__cause__ is original
    assert (stream_name + "-close-error" in error.flags) is (fault == "close")


@pytest.mark.parametrize("cancellation", [False, True])
def test_capture_partial_setup_keeps_primary_and_completes_cleanup(
    bounded_core: Any, monkeypatch: pytest.MonkeyPatch, cancellation: bool
) -> None:
    """A launched reader retains ownership when start raises before returning."""
    primary = (
        KeyboardInterrupt("owned start interruption")
        if cancellation
        else RuntimeError("owned start failure")
    )
    secondary = RuntimeError("owned unstarted-close failure")
    entered, release = threading.Event(), threading.Event()
    owner = threading.get_ident()
    calls: list[tuple[str, Any]] = []
    actual_thread = threading.Thread
    created: list[Any] = []

    class HeldStream:
        """Keep one actual reader owned until its collection step releases it."""

        first = True

        def read(self, _size: int) -> bytes:
            """Return a known prefix and wait for the owning test's release."""
            if self.first:
                self.first = False
                return b"owned prefix"
            entered.set()
            assert release.wait(3), "Owned reader was not released"
            return b""

        def close(self) -> None:
            """Record the thread that performs the active stream's close."""
            calls.append(("stdout-close", threading.get_ident()))

    class UnstartedStream:
        """Fail only the coordinator-owned close of the reader that never starts."""

        def close(self) -> NoReturn:
            """Expose a secondary cleanup failure with a stable identity."""
            calls.append(("stderr-close", threading.get_ident()))
            raise secondary

    class ThreadSeam:
        """Launch the first reader before exposing the original start interruption."""

        def __init__(self, **kwargs: Any) -> None:
            """Retain each actual thread for guaranteed test-owned teardown."""
            self.inner = actual_thread(**kwargs)
            self.position = len(created)
            created.append(self)

        def start(self) -> None:
            """Confirm the first reader is active, then fail before start returns."""
            assert self.position == 0, "The second reader must remain never attempted"
            self.inner.start()
            assert entered.wait(2), "Owned reader did not enter its held read"
            raise primary

        def join(self, *, timeout: float) -> None:
            """Release and collect the started reader using the observed finite budget."""
            calls.append(("join", timeout))
            release.set()
            self.inner.join(timeout)

        def is_alive(self) -> bool:
            """Expose the actual first reader's terminal state."""
            return self.inner.is_alive()

    process = SimpleNamespace(stdout=HeldStream(), stderr=UnstartedStream(), returncode=None)

    def wait(*, timeout: float) -> int:
        """Record the finite direct-child reap independently of reader completion."""
        calls.append(("wait", timeout))
        process.returncode = -9
        return -9

    process.wait = wait
    process.kill = lambda: calls.append(("kill", None))
    monkeypatch.setattr(bounded_core.threading, "Thread", ThreadSeam)
    monkeypatch.setattr(bounded_core.subprocess, "Popen", lambda *args, **kwargs: process)
    try:
        expected = KeyboardInterrupt if cancellation else bounded_core.BoundedProcessCaptureError
        with pytest.raises(expected) as caught:
            bounded_core.run_bounded_process(
                ["owned-process-stand-in"],
                env={},
                stop_wait_seconds=0.25,
                collection_seconds=0.5,
            )
        if cancellation:
            assert caught.value is primary
        else:
            error = cast(Any, caught.value)
            assert error.reason == "setup" and error.__cause__ is primary
            assert (
                error.returncode == -9 and error.stdout == b"owned prefix" and error.stderr == b""
            )
            assert {
                "setup-error",
                "start-uncertain",
                "stderr-close-error",
                "stderr-incomplete",
            } <= error.flags
            assert "incomplete-collection" not in error.flags
        assert [name for name, _ in calls[:4]] == ["kill", "wait", "stderr-close", "join"]
        assert calls[1][1] == 0.25 and 0 <= calls[3][1] <= 0.5
        assert [(name, who == owner) for name, who in calls if name.endswith("-close")] == [
            ("stderr-close", True),
            ("stdout-close", False),
        ]
    finally:
        release.set()
        for thread in created:
            if thread.inner.ident is not None:
                thread.inner.join(2)
                assert not thread.inner.is_alive(), "Owned reader remained active"


@pytest.mark.parametrize("cleanup_fault", ["none", "wait", "stop", "reap-timeout"])
def test_capture_wait_failure_attempts_every_bounded_cleanup(
    bounded_core: Any, monkeypatch: pytest.MonkeyPatch, cleanup_fault: str
) -> None:
    """Keep the original wait failure while observing stop, reap and both finite joins."""
    primary = RuntimeError("owned initial wait failure")
    secondary = RuntimeError("owned cleanup failure")
    waits: list[float] = []
    joins: list[tuple[threading.Thread, float]] = []
    stops: list[bool] = []
    process = SimpleNamespace(stdout=io.BytesIO(b"prefix"), stderr=io.BytesIO(), returncode=None)
    original_join = threading.Thread.join

    def wait(*, timeout: float) -> int:
        """Fail the initial wait, then expose the selected independent reap result."""
        waits.append(timeout)
        if len(waits) == 1:
            raise primary
        if cleanup_fault == "wait":
            raise secondary
        if cleanup_fault == "reap-timeout":
            raise subprocess.TimeoutExpired("owned-process-stand-in", timeout)
        process.returncode = -9
        return -9

    def stop() -> None:
        """Allow an ordinary stop failure without suppressing the reap attempt."""
        stops.append(True)
        if cleanup_fault == "stop":
            raise secondary

    def join(thread: threading.Thread, *, timeout: float) -> None:
        """Observe each finite share of the one collection deadline."""
        joins.append((thread, timeout))
        original_join(thread, timeout)

    process.wait, process.kill = wait, stop
    monkeypatch.setattr(bounded_core.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(bounded_core.threading.Thread, "join", join)
    with pytest.raises(bounded_core.BoundedProcessCaptureError) as caught:
        bounded_core.run_bounded_process(
            ["owned-process-stand-in"],
            env={},
            timeout_seconds=3,
            stop_wait_seconds=0.25,
            collection_seconds=0.5,
        )
    error = caught.value
    assert error.reason == "wait" and error.__cause__ is primary
    assert error.stdout == b"prefix" and error.stderr == b""
    assert len(waits) == 2 and 0 <= waits[0] <= 3 and waits[1] == 0.25
    assert stops == [True] and len(joins) == 2
    assert 0 <= joins[1][1] <= joins[0][1] <= 0.5
    assert all(not thread.is_alive() for thread, _ in joins)
    assert ("stop-error" in error.flags) is (cleanup_fault == "stop")
    assert ("reap-error" in error.flags) is (cleanup_fault == "wait")
    assert ("reap-timeout" in error.flags) is (cleanup_fault == "reap-timeout")
    assert error.returncode == (None if cleanup_fault in {"wait", "reap-timeout"} else -9)


@pytest.mark.parametrize("fault", ["join-before", "join-after", "state-query"])
def test_capture_join_failure_does_not_skip_other_reader(
    bounded_core: Any, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """API failures preserve their cause without claiming that the read deadline expired."""
    original = RuntimeError("owned collection API failure")
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    actual_thread = threading.Thread
    created: list[Any] = []
    joins: list[tuple[int, float]] = []

    class HeldStream:
        """Retain one active stream for independent test-owned completion."""

        first = True

        def read(self, _size: int) -> bytes:
            """Expose the prefix before entering the explicitly held read."""
            if self.first:
                self.first = False
                return b"prefix"
            entered.set()
            assert release.wait(3), "Owned read was not released"
            return b""

        def close(self) -> None:
            """Observe actual reader-owned closure after the separate release."""
            closed.set()

    class ThreadSeam:
        """Expose separate immediate join and state-query failure boundaries."""

        def __init__(self, **kwargs: Any) -> None:
            """Keep every real reader available for bounded test teardown."""
            self.inner = actual_thread(**kwargs)
            self.position = len(created)
            created.append(self)

        def start(self) -> None:
            """Start each actual reader normally."""
            self.inner.start()

        def join(self, *, timeout: float) -> None:
            """Inject the selected API fault without consuming a normal wait budget."""
            joins.append((self.position, timeout))
            if self.position == 0:
                if fault == "join-before":
                    raise original
                if fault == "state-query":
                    return
                release.set()
                self.inner.join(timeout)
                raise original
            self.inner.join(timeout)

        def is_alive(self) -> bool:
            """Fail the selected state query rather than fabricate EOF evidence."""
            if self.position == 0 and fault == "state-query":
                raise original
            return self.inner.is_alive()

    process = SimpleNamespace(stdout=HeldStream(), stderr=io.BytesIO(), returncode=0)

    def wait(*, timeout: float) -> int:
        """Confirm the actual read is held before direct-child completion is reported."""
        assert timeout >= 0 and entered.wait(2)
        return 0

    process.wait = wait
    process.kill = lambda: pytest.fail("Completed direct child required no stop")
    monkeypatch.setattr(bounded_core.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(bounded_core.threading, "Thread", ThreadSeam)
    try:
        with pytest.raises(bounded_core.BoundedProcessCaptureError) as caught:
            bounded_core.run_bounded_process(
                ["owned-process-stand-in"], env={}, collection_seconds=0.5
            )
        assert caught.value.reason == "cleanup" and caught.value.__cause__ is original
        assert caught.value.returncode == 0 and caught.value.stdout == b"prefix"
        expected_flag = "collection-state-error" if fault == "state-query" else "join-error"
        assert expected_flag in caught.value.flags
        assert [position for position, _ in joins] == [0, 1]
        assert 0 <= joins[1][1] <= joins[0][1] <= 0.5
        assert closed.is_set() is (fault == "join-after")
    finally:
        release.set()
        for thread in created:
            thread.inner.join(2)
            assert not thread.inner.is_alive(), "Owned reader remained active"
        assert closed.is_set()


@pytest.mark.parametrize("reason", ["setup", "wait", "cleanup", "unknown-operation"])
def test_git_adapter_does_not_mislabel_lifecycle_failure_as_output_limit(
    bounded_core: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reason: str
) -> None:
    """Preserve a static controlled lifecycle diagnostic and its original cause."""
    original = RuntimeError("owned lifecycle cause")

    def fail(*_args: Any, **_kwargs: Any) -> NoReturn:
        """Supply failed bounded evidence without invoking Git or decoding its bytes."""
        raise bounded_core.BoundedProcessCaptureError(
            reason, b"prefix", b"\xff", None, frozenset({"owned-failure"})
        ) from original

    monkeypatch.setattr(bounded_core, "run_bounded_process", fail)
    with pytest.raises(bounded_core.InstructionContractValidationError) as caught:
        bounded_core.run_bounded_git(tmp_path, ["owned-query"])
    assert str(caught.value) == "Git inventory process could not be collected completely."
    assert caught.value.__cause__ is original


@pytest.mark.parametrize(
    ("returncode", "stderr", "allowed", "expected", "message"),
    [
        (0, b"\xff", (0,), b"owned output", None),
        (1, b"ignored diagnostic", (0, 1), b"owned output", None),
        (7, b"first detail\nlast detail\n", (0,), None, "Git inventory failed: last detail"),
        (7, b"x" * 510, (0,), None, "Git inventory failed: " + "x" * 500),
        (7, b"", (0,), None, "Git inventory failed with exit code 7."),
        (7, b"\xff", (0,), None, "Git inventory failed and emitted non-UTF-8 diagnostics."),
    ],
)
def test_public_git_adapter_retains_original_status_and_diagnostics(
    bounded_core: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    returncode: int,
    stderr: bytes,
    allowed: tuple[int, ...],
    expected: bytes | None,
    message: str | None,
) -> None:
    """Preserve the existing wrapper contract through the generic byte collector."""
    calls: list[list[str]] = []

    def capture(arguments: Sequence[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        """Supply complete native evidence without starting an external command."""
        calls.append(list(arguments))
        assert options == {
            "env": bounded_core.sanitized_git_environment(),
            "timeout_seconds": 30,
            "maximum_retained_bytes": 1024 * 1024,
            "stop_wait_seconds": 0,
            "collection_seconds": None,
        }
        return subprocess.CompletedProcess(list(arguments), returncode, b"owned output", stderr)

    monkeypatch.setattr(bounded_core, "run_bounded_process", capture)
    if message is None:
        assert (
            bounded_core.run_bounded_git(tmp_path, ["owned-query"], allowed_returncodes=allowed)
            == expected
        )
    else:
        with pytest.raises(bounded_core.InstructionContractValidationError) as caught:
            bounded_core.run_bounded_git(tmp_path, ["owned-query"], allowed_returncodes=allowed)
        assert type(caught.value) is bounded_core.InstructionContractValidationError
        assert str(caught.value) == message
    assert calls == [["git", "-C", str(tmp_path), "owned-query"]]


def test_native_capture_timeout_retains_obtained_prefix(bounded_core: Any) -> None:
    """Execution expiry stays distinct from a successful partial record."""
    with pytest.raises(bounded_core.BoundedProcessCaptureError) as caught:
        bounded_core.run_bounded_process(
            [sys.executable, "-c", "import os,time;os.write(1,b'prefix');time.sleep(20)"],
            env=dict(os.environ),
            timeout_seconds=1.5,
            stop_wait_seconds=1,
            collection_seconds=1,
            maximum_retained_bytes=64,
        )
    error = caught.value
    assert error.reason == "execution-timeout" and "execution-timeout" in error.flags
    assert error.stdout == b"prefix" and error.returncode is not None
    assert "reap-timeout" not in error.flags


def test_native_capture_uses_caller_owned_regular_stdin(bounded_core: Any) -> None:
    """Synthetic regular-file stdin establishes EOF without an input-pipe writer."""
    with tempfile.TemporaryFile() as supplied:
        supplied.write(b"input\x00\xff")
        supplied.seek(0)
        result = bounded_core.run_bounded_process(
            [sys.executable, "-c", "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read())"],
            env=dict(os.environ),
            stdin=supplied,
            timeout_seconds=5,
            maximum_retained_bytes=64,
        )
        assert not supplied.closed
    assert result.returncode == 0 and result.stdout == b"input\x00\xff" and result.stderr == b""


def test_native_capture_keeps_consumer_failure_cause(bounded_core: Any) -> None:
    """A callback failure cannot be accepted as a native-success result."""
    original = ValueError("owned consumer failure")

    def refuse(_chunk: bytes) -> NoReturn:
        raise original

    with pytest.raises(bounded_core.BoundedProcessCaptureError) as caught:
        bounded_core.run_bounded_process(
            [sys.executable, "-c", "import os;os.write(1,b'known bytes')"],
            env=dict(os.environ),
            timeout_seconds=5,
            receive_stdout=refuse,
        )
    assert caught.value.reason == "consumer" and caught.value.__cause__ is original
    assert "owned consumer failure" not in str(caught.value)


def test_native_capture_collection_deadline_and_owned_reader_completion(
    bounded_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A held read thread has finite collection and separately observed teardown."""
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()

    class HeldStream:
        first = True

        def read(self, _size: int) -> bytes:
            if self.first:
                self.first = False
                return b"seen"
            entered.set()
            assert release.wait(5), "Owned stream was not released"
            return b""

        def close(self) -> None:
            closed.set()

    process = SimpleNamespace(stdout=HeldStream(), stderr=io.BytesIO(), returncode=0)

    def wait(*, timeout: float) -> int:
        assert timeout >= 0 and entered.wait(2)
        return 0

    process.wait = wait
    process.kill = lambda: pytest.fail("Completed direct-child stand-in needed no stop")
    monkeypatch.setattr(bounded_core.subprocess, "Popen", lambda *args, **kwargs: process)
    try:
        with pytest.raises(bounded_core.BoundedProcessCaptureError) as caught:
            bounded_core.run_bounded_process(
                ["owned-process-stand-in"],
                env={},
                timeout_seconds=3,
                collection_seconds=0.05,
                maximum_retained_bytes=64,
            )
        assert caught.value.reason == "collection-timeout"
        assert "incomplete-collection" in caught.value.flags
        assert caught.value.returncode == 0 and caught.value.stdout == b"seen"
        assert not closed.is_set()
    finally:
        release.set()
        assert closed.wait(2), "Owned reader did not finish after its separate release"
