"""Exercise the first-adoption bootstrap coordinator."""

from __future__ import annotations

import importlib
import io
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "bootstrap_first_adoption.py"
SCRIPT_DIR = SCRIPT_PATH.parent
MARKER_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-marker.schema.json"
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-manifest.schema.json"
SOURCE_REPO = "https://github.com/franklesniak/copilot-repo-template.git"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

bootstrap = cast(Any, importlib.import_module("bootstrap_first_adoption"))
parse_marker_decision_data = importlib.import_module(
    "template_sync_materialization_helpers"
).parse_marker_decision_data


def _run_git(repo_root: Path, *args: str) -> str:
    """Run a Git command in a fixture repository and return stdout."""
    result = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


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
                {"name": "template-sync-support", "description": "Template sync support."},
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
        tmp_path, "_TODO-repo-init.md", f"# Repository Initialization Checklist\n\n{item}\n"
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


def test_bootstrap_proposes_checkpoint_for_existing_checklist_without_it(tmp_path: Path) -> None:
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
            bootstrap.replace_or_append_state_block(updated, corrected), encoding="utf-8"
        )
        resumed = _run_bootstrap(tmp_path, "--write", "--update-existing-todo-state")
        assert "Status: `not_yet_asked`." in resumed
        assert "Status: `resolved`." not in resumed


@pytest.mark.parametrize(
    ("schema_version", "has_prior_privacy_block", "diagnostic"),
    (
        (1, False, "Invalid first-adoption privacy checkpoint."),
        (1, True, "Invalid first-adoption privacy checkpoint."),
        ("fictional-unsupported-version", False, "Unsupported bootstrap state schema_version."),
    ),
    ids=("invalid-privacy", "invalid-later-privacy", "unsupported-schema"),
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
    if schema_version == 1:
        record["synthetic-private-field"] = "fictional-unsafe-value"
    state_json = json.dumps({"schema_version": schema_version, "decisions": [record]})
    raw = f"{bootstrap.BOOTSTRAP_STATE_BEGIN}\n{state_json}\n{bootstrap.BOOTSTRAP_STATE_END}\n"
    if has_prior_privacy_block:
        safe_state = {"schema_version": 1, "decisions": [privacy.default_privacy_checkpoint()]}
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
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPT_PATH),
            "--repo-root",
            str(adopter),
            "--source-review-state-dir",
            str(state_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[ ] Review the selected local template source" in result.stdout
    assert "Reviewed commit: unset" in result.stdout
    assert "source is not a Git worktree" in result.stdout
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


def test_write_mode_creates_todo_and_journal_without_marker_by_default(tmp_path: Path) -> None:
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
            merged_state=state,
            repo_root=tmp_path,
            write=True,
            update_existing_todo_state=False,
        )

    assert todo_path.is_symlink()
    assert not target.exists()  # the symlink target was not written through


def test_resumed_run_uses_structured_state_not_markdown_checkboxes(tmp_path: Path) -> None:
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
    standalone = subprocess.run(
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
        capture_output=True,
        check=False,
        encoding=encoding,
    )
    assert standalone.returncode == 0, standalone.stderr
    assert pending == standalone.stdout.partition("## Deferred Protected Candidates\n\n")[2]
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


def test_write_draft_marker_without_preview_still_creates_marker(tmp_path: Path) -> None:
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
