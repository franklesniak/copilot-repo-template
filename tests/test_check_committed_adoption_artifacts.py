"""Exercise committed adoption evidence with isolated real Git repositories."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from runpy import run_path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / ".template-sync/scripts/check_committed_adoption_artifacts.py"
)
TODO = "_TODO-repo-init.md"
JOURNAL = "_ADOPTION-DIFFICULTIES.md"
MARKER = ".template-sync/marker.yml"


def git(repo: Path, *arguments: str) -> str:
    """Run a fixture-only Git command."""
    result = subprocess.run(
        ["git", "--no-optional-locks", *arguments],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, (arguments, result.stderr)
    return result.stdout.strip()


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
    result = subprocess.run(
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
        input=json.dumps(list(inventory), ensure_ascii=False),
        encoding="utf-8",
        capture_output=True,
        cwd=repo,
        check=False,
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


@pytest.mark.parametrize("case", ("untracked", "ignored", "intent-to-add", "staged"))
def test_claim_checks_committed_presence(adoption_repo: Path, case: str) -> None:
    """Local-only files do not close a claim, including an intent-to-add placeholder."""
    reviewed = git(adoption_repo, "rev-parse", "HEAD")
    write(adoption_repo, JOURNAL, "# Adoption difficulties\n")
    if case == "ignored":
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
    assert "full object ID" in result.stderr
    comparison = inspect(tmp_path, head, [row], "--comparison-commit", head[:40])
    assert comparison.returncode == 2
    assert "full object ID" in comparison.stderr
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
    monkeypatch.setitem(main.__globals__, "detect_git_version", lambda: version_type(2, 44))
    status = main(
        ["--repo-root", str(adoption_repo), "--reviewed-commit", "a" * 40, "--expectations", "-"]
    )
    observed = capsys.readouterr()
    assert status == 2 and observed.out == ""
    assert "Unable to guarantee read-only object lookup" in observed.err
