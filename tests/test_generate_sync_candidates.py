"""Exercise the marker-aware sync candidate table generator."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "generate_sync_candidates.py"
SCRIPT_DIR = SCRIPT_PATH.parent
MARKER_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-marker.schema.json"
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-manifest.schema.json"
MANIFEST_PATH = REPO_ROOT / ".template-sync" / "manifest.yml"
SOURCE_REPO = "https://github.com/franklesniak/copilot-repo-template.git"
MODULE_DEFINITIONS = {
    "baseline": "Baseline files.",
    "agent-instructions": "Agent instruction files.",
    "github-actions": "GitHub Actions workflows.",
    "template-sync-support": "Template sync support files.",
    "markdown": "Markdown files.",
    "python": "Python files.",
    "json": "JSON files.",
    "yaml": "YAML files.",
    "schema": "Schema files.",
}

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

sync_candidates = cast(Any, importlib.import_module("generate_sync_candidates"))


def test_validation_commands_cover_every_manifest_module() -> None:
    """Retained-module summaries must have validation guidance for each module."""
    manifest = yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8"))
    modules = {module["name"] for module in manifest["template_manifest"]["modules"]}

    assert modules <= set(sync_candidates.VALIDATION_COMMANDS_BY_MODULE)


def test_validation_commands_keep_dependabot_github_scoped_and_azure_manual() -> None:
    """Azure-only platform summaries must not require GitHub Dependabot validation."""
    github_commands = sync_candidates.VALIDATION_COMMANDS_BY_MODULE["github-platform"]
    azure_commands = sync_candidates.VALIDATION_COMMANDS_BY_MODULE["azure-devops-platform"]

    assert any("validate-dependabot-config" in command for command in github_commands)
    assert any("test_dependabot_schema.py" in command for command in github_commands)
    assert not any("dependabot" in command.lower() for command in azure_commands)
    assert any("dependency scanning" in command.lower() for command in azure_commands)
    assert any("dependency update policy" in command.lower() for command in azure_commands)


def test_validation_commands_keep_actionlint_github_actions_scoped() -> None:
    """Azure Pipelines guidance must not require the GitHub Actions linter."""
    github_actions_commands = sync_candidates.VALIDATION_COMMANDS_BY_MODULE["github-actions"]
    azure_pipeline_commands = sync_candidates.VALIDATION_COMMANDS_BY_MODULE["azure-pipelines"]

    assert any("actionlint" in command for command in github_actions_commands)
    assert "python .github/scripts/validate_workflow_security.py" in github_actions_commands
    assert not any("validate_workflow_security" in command for command in azure_pipeline_commands)
    assert not any("actionlint" in command for command in azure_pipeline_commands)
    assert any("Azure Pipelines" in command for command in azure_pipeline_commands)


def _run(
    command: list[str], cwd: Path, *, stdin_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a test command and capture text output."""
    return subprocess.run(
        command,
        cwd=cwd,
        check=False,
        capture_output=True,
        input=stdin_text,
        text=True,
    )


def _git(repo_root: Path, *args: str) -> str:
    """Run a Git command in a fixture repository and return stdout."""
    result = _run(["git", *args], repo_root)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _write_text(repo_root: Path, relative_path: str, text: str = "placeholder\n") -> None:
    """Write a text file below a fixture repository root."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_yaml(repo_root: Path, relative_path: str, data: dict[str, Any]) -> None:
    """Write a YAML fixture below a fixture repository root."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _symlink_or_skip(
    link_path: Path, target_path: Path, *, target_is_directory: bool = True
) -> None:
    """Create a symlink, or skip when the platform refuses it."""
    try:
        link_path.symlink_to(target_path, target_is_directory=target_is_directory)
    except OSError as error:
        pytest.skip(f"Symlink creation unavailable in this environment: {error}")


@contextmanager
def _directory_junction(link_path: Path, target_path: Path, workspace: Path) -> Iterator[None]:
    """Create a native fixture junction and remove only the alias during cleanup."""
    if sys.platform != "win32":
        pytest.skip("Native Windows directory junction fixture")
    system_root = Path(os.environ.get("SystemRoot", ""))
    if not system_root.is_absolute():
        raise ValueError("Native junction fixtures require an absolute SystemRoot")
    command_processor = system_root / "System32" / "cmd.exe"
    trusted_workspace = workspace.resolve(strict=True)
    drive = trusted_workspace.drive
    if not (
        len(drive) == 2
        and drive[0].isascii()
        and drive[0].isalpha()
        and drive[1] == ":"
        and trusted_workspace.root == "\\"
    ):
        raise ValueError("Native junction fixtures require a local drive-rooted workspace")
    assert workspace.is_absolute() and link_path.is_absolute() and target_path.is_absolute()
    relative_link = link_path.relative_to(workspace)
    relative_target = target_path.relative_to(workspace)
    for relative in (relative_link, relative_target):
        assert relative.parts and all(
            part not in {".", ".."}
            and all(char.isascii() and (char.isalnum() or char in "_.-") for char in part)
            for part in relative.parts
        )
    link_path = trusted_workspace / relative_link
    target_path = trusted_workspace / relative_target
    assert link_path.parent.resolve(strict=True).is_relative_to(trusted_workspace)
    assert target_path.resolve(strict=True).is_relative_to(trusted_workspace)
    assert not link_path.exists() and not link_path.is_symlink() and not link_path.is_junction()
    is_junction = link_path.is_junction
    try:
        subprocess.run(
            [
                str(command_processor),
                "/d",
                "/c",
                "mklink",
                "/J",
                str(relative_link),
                str(relative_target),
            ],
            cwd=trusted_workspace,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        assert is_junction() and not link_path.is_symlink()
        yield
    finally:
        if is_junction():
            assert link_path.parent.resolve(strict=True).is_relative_to(trusted_workspace)
            link_path.rmdir()


def _observe_discovery_walk(
    repo_root: Path, junction: Path, monkeypatch: Any
) -> tuple[list[str], set[str]]:
    """Bound each native traversal while retaining the complete shared observation trace."""
    native_walk = os.walk
    visited: list[str] = []
    entry_kinds: set[str] = set()

    def observed_walk(
        top: Path, *, followlinks: bool = False
    ) -> Iterator[tuple[str, list[str], list[str]]]:
        for index, (dirpath, dirnames, filenames) in enumerate(
            native_walk(top, followlinks=followlinks)
        ):
            assert index < 16, "Discovery exceeded the fixture traversal budget"
            current_dir = Path(dirpath)
            visited.append(current_dir.relative_to(repo_root).as_posix())
            if current_dir == junction.parent:
                if junction.name in dirnames:
                    entry_kinds.add("directory")
                if junction.name in filenames:
                    entry_kinds.add("file")
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(sync_candidates, "os", SimpleNamespace(walk=observed_walk))
    return visited, entry_kinds


def _copy_schemas(repo_root: Path) -> None:
    """Copy the real marker and manifest schemas into a fixture repository."""
    schemas_dir = repo_root / "schemas"
    schemas_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(MARKER_SCHEMA_PATH, schemas_dir / MARKER_SCHEMA_PATH.name)
    shutil.copyfile(MANIFEST_SCHEMA_PATH, schemas_dir / MANIFEST_SCHEMA_PATH.name)


def _manifest(
    *,
    version: int = 2,
    extra_mappings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a small schema-valid manifest fixture."""
    path_mappings: list[dict[str, Any]] = [
        {"pattern": "README.md", "requires_all": ["baseline"]},
        {
            "pattern": ".github/copilot-instructions.md",
            "requires_all": ["agent-instructions"],
        },
        {
            "pattern": ".pre-commit-config.yaml",
            "requires_all": ["baseline"],
            "notes": "Contains a Python-only inline block for the python module.",
        },
        {"pattern": ".template-sync/scripts/**", "requires_all": ["template-sync-support"]},
        {"pattern": "templates/markdown/**", "requires_all": ["markdown"]},
        {"pattern": "templates/python/**", "requires_all": ["python"]},
    ]
    filtering: dict[str, str] = {
        "default_semantics": "AND",
        "path_matching": "most_specific_match_wins",
        "same_specificity_action": "union_modules",
        "unmapped_action": "surface_for_owner",
    }
    notes: dict[str, Any] = {
        "downstream_retention": "Downstream repositories keep marker data for syncs.",
    }
    if version == 1:
        path_mappings.append(
            {
                "pattern": ".github/workflows/data-ci.yml",
                "requires_all": ["github-actions", "yaml"],
            }
        )
        notes["known_limitations"] = [
            {
                "path": ".github/workflows/data-ci.yml",
                "description": "Version 1 cannot model alternative module relations.",
                "future_work": "Migrate to manifest version 2 relation semantics.",
            }
        ]
    elif version == 2:
        path_mappings.append(
            {
                "pattern": ".github/workflows/data-ci.yml",
                "requires_all": ["github-actions"],
                "requires_any": ["json", "yaml", "schema", "template-sync-support"],
            }
        )
        filtering["requires_any_semantics"] = "OR"
    else:
        raise ValueError(f"Unsupported manifest version: {version}")

    if extra_mappings is not None:
        path_mappings.extend(extra_mappings)

    return {
        "template_manifest": {
            "version": version,
            "modules": [
                {"name": name, "description": description}
                for name, description in MODULE_DEFINITIONS.items()
            ],
            "path_mappings": path_mappings,
            "filtering": filtering,
            "notes": notes,
        }
    }


def _marker(
    included_modules: list[str],
    *,
    last_reviewed_template_commit: str | None,
    local_overrides: list[dict[str, str]] | None = None,
    local_path_ownership: list[dict[str, str]] | None = None,
    deferred_candidates: list[dict[str, str]] | None = None,
    protected_decisions: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build a small schema-valid marker fixture."""
    template_sync: dict[str, Any] = {
        "source_repo": SOURCE_REPO,
        "included_modules": included_modules,
    }
    if last_reviewed_template_commit is not None:
        template_sync["last_reviewed_template_commit"] = last_reviewed_template_commit
    if local_overrides is not None:
        template_sync["local_overrides"] = local_overrides
    if local_path_ownership is not None:
        template_sync["local_path_ownership"] = local_path_ownership
    if deferred_candidates is not None:
        template_sync["deferred_protected_candidates"] = deferred_candidates
    if protected_decisions is not None:
        template_sync["protected_file_decisions"] = protected_decisions
    return {"template_sync": template_sync}


def _init_repo(
    repo_root: Path,
    *,
    manifest_version: int = 2,
    extra_mappings: list[dict[str, Any]] | None = None,
) -> None:
    """Create a fixture Git repository with schemas and a manifest."""
    _git(repo_root, "init")
    _git(repo_root, "config", "user.name", "Template Sync Tests")
    _git(repo_root, "config", "user.email", "template-sync-tests@example.invalid")
    _copy_schemas(repo_root)
    _write_yaml(
        repo_root,
        ".template-sync/manifest.yml",
        _manifest(version=manifest_version, extra_mappings=extra_mappings),
    )


def _commit_all(repo_root: Path, message: str) -> str:
    """Commit all fixture repository changes and return the commit SHA."""
    _git(repo_root, "add", ".")
    _git(repo_root, "commit", "-m", message)
    return _git(repo_root, "rev-parse", "HEAD")


def _run_generator(
    repo_root: Path, *extra_args: str, stdin_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the candidate generator against a fixture repository."""
    return _run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--repo-root",
            str(repo_root),
            *extra_args,
        ],
        repo_root,
        stdin_text=stdin_text,
    )


def _rest_result(
    status_code: int | None,
    body: Any = "",
    *,
    error: str | None = None,
    headers: tuple[tuple[str, str], ...] = (),
) -> Any:
    """Build a fake REST result for metadata tests."""
    response_body = body if isinstance(body, str) else json.dumps(body)
    return sync_candidates.RestResult(
        status_code=status_code,
        body=response_body,
        error=error,
        headers=headers,
    )


def _fixed_clock() -> datetime:
    """Return a deterministic timestamp for metadata ledger tests."""
    return datetime(2026, 6, 29, 12, 34, 56, tzinfo=UTC)


def _observation(metadata: Any, setting: str) -> Any:
    """Return one metadata observation from a test ledger."""
    observation = metadata.observation(setting)
    assert observation is not None
    return observation


def _metadata_rest_success_responses(
    repo_payload: dict[str, Any],
    labels_payload: list[dict[str, Any]] | dict[str, Any] | str | None = None,
    *,
    rulesets_payload: list[dict[str, Any]] | None = None,
    branch_protection_payload: dict[str, Any] | None = None,
    private_vulnerability_payload: dict[str, Any] | None = None,
) -> list[Any]:
    """Return the standard REST response sequence for full metadata discovery."""
    labels = [] if labels_payload is None else labels_payload
    rulesets = [] if rulesets_payload is None else rulesets_payload
    branch_protection = (
        {
            "required_status_checks": {"contexts": []},
            "enforce_admins": {"enabled": True},
        }
        if branch_protection_payload is None
        else branch_protection_payload
    )
    private_vulnerability = (
        {"enabled": False}
        if private_vulnerability_payload is None
        else private_vulnerability_payload
    )
    return [
        _rest_result(200, repo_payload),
        _rest_result(200, labels),
        _rest_result(200, rulesets),
        _rest_result(200, branch_protection),
        _rest_result(200, private_vulnerability),
    ]


class FakeRestClient:
    """Callable fake REST client that records deterministic request envelopes."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.requests: list[Any] = []

    def __call__(self, request: Any) -> Any:
        """Record one request and return the next queued response."""
        self.requests.append(request)
        if not self.responses:
            raise AssertionError(f"Unexpected REST request: {request}")
        return self.responses.pop(0)


def _summary_section_modules(output: str, heading: str) -> set[str]:
    """Return the backtick-quoted module names rendered under a `## <heading>` section."""
    modules: set[str] = set()
    in_section = False
    for line in output.splitlines():
        if line.startswith("## "):
            in_section = line == f"## {heading}"
            continue
        if in_section:
            stripped = line.strip()
            if stripped.startswith("- `") and stripped.endswith("`"):
                modules.add(stripped.removeprefix("- `").removesuffix("`"))
    return modules


def test_no_changes_reports_empty_range(tmp_path: Path) -> None:
    """A clean reviewed range produces a clear empty report."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path, "--range-head", base_sha)

    assert result.returncode == 0, result.stderr
    assert "# Template Sync Candidate Table" in result.stdout
    assert "No changed paths found in the reviewed range." in result.stdout


def test_normal_mixed_change_set_reports_marker_and_manifest_decisions(tmp_path: Path) -> None:
    """Retained, excluded, cross-module, and inline-note rows appear together."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    _write_text(tmp_path, ".github/workflows/data-ci.yml", "name: data\n")
    _write_text(tmp_path, ".pre-commit-config.yaml", "repos: []\n")
    _write_text(tmp_path, "templates/python/app.py", "print('base')\n")
    base_sha = _commit_all(tmp_path, "base")

    _write_text(tmp_path, "README.md", "head\n")
    _write_text(tmp_path, ".github/workflows/data-ci.yml", "name: data updated\n")
    _write_text(tmp_path, ".pre-commit-config.yaml", "repos:\n  - repo: local\n")
    _write_text(tmp_path, "templates/python/app.py", "print('head')\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["baseline", "github-actions", "yaml", "template-sync-support"],
            last_reviewed_template_commit=base_sha,
        ),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert f"git diff --name-status -M {base_sha}..{head_sha} --" in result.stdout
    assert "| README.md | Modified | requires all: baseline | Retained |" in result.stdout
    assert (
        "requires all: github-actions; requires any: json, schema, template-sync-support, yaml"
        in result.stdout
    )
    assert "Cross-module manifest relation matched." in result.stdout
    assert (
        "| templates/python/app.py | Modified | requires all: python | Excluded |" in result.stdout
    )
    assert "Manifest note: Contains a Python-only inline block" in result.stdout


def test_manifest_v1_requires_all_rows_are_supported(tmp_path: Path) -> None:
    """Version 1 manifests retain requires_all-only relation semantics."""
    _init_repo(tmp_path, manifest_version=1)
    _write_text(tmp_path, ".github/workflows/data-ci.yml", "name: data\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, ".github/workflows/data-ci.yml", "name: data updated\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["github-actions", "yaml"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert (
        "| .github/workflows/data-ci.yml | Modified | "
        "requires all: github-actions, yaml | Retained |"
    ) in result.stdout


def test_explicit_range_base_allows_marker_without_last_reviewed(tmp_path: Path) -> None:
    """First-sync delta reviews can pass an explicit base when the marker lacks one."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=None),
    )

    result = _run_generator(tmp_path, "--range-base", base_sha, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert f"- Range base: `{base_sha}` from `{base_sha}` (--range-base)" in result.stdout
    assert f"git diff --name-status -M {base_sha}..{head_sha} --" in result.stdout
    assert "| README.md | Modified | requires all: baseline | Retained |" in result.stdout


def test_matching_local_procedure_does_not_warn(tmp_path: Path) -> None:
    """The procedure warning is quiet when local text matches range-head upstream."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    _write_text(tmp_path, "TEMPLATE_UPDATE_PROCEDURE.md", "procedure v1\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "WARNING: Local `TEMPLATE_UPDATE_PROCEDURE.md` may be stale" not in result.stdout
    assert f"git show {head_sha}:TEMPLATE_UPDATE_PROCEDURE.md" not in result.stdout


def test_stale_local_procedure_warns_with_upstream_show_command(tmp_path: Path) -> None:
    """A stale local procedure produces a non-fatal warning with a copyable command."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    _write_text(tmp_path, "TEMPLATE_UPDATE_PROCEDURE.md", "procedure v1\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    _write_text(tmp_path, "TEMPLATE_UPDATE_PROCEDURE.md", "procedure v2\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_text(tmp_path, "TEMPLATE_UPDATE_PROCEDURE.md", "procedure v1\n")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "WARNING: Local `TEMPLATE_UPDATE_PROCEDURE.md` may be stale" in result.stdout
    assert f"git show {head_sha}:TEMPLATE_UPDATE_PROCEDURE.md" in result.stdout
    assert "| README.md | Modified | requires all: baseline | Retained |" in result.stdout


def test_missing_range_base_errors_when_marker_has_no_last_reviewed(tmp_path: Path) -> None:
    """The generator refuses to guess a baseline."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=None),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 1
    assert "No range base was provided" in result.stderr
    assert "will not guess a baseline" in result.stderr


def test_default_range_head_uses_local_template_main_ref(tmp_path: Path) -> None:
    """When no head is supplied, the local template/main ref is used without fetching."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _git(tmp_path, "update-ref", "refs/remotes/template/main", head_sha)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path)

    assert result.returncode == 0, result.stderr
    assert f"- Range head: `{head_sha}` from `template/main`" in result.stdout


def test_write_candidates_writes_table_and_preserves_stdout(tmp_path: Path) -> None:
    """The optional output path receives the table while stdout keeps the full report."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(
        tmp_path,
        "--range-head",
        head_sha,
        "--write-candidates",
        ".cache/template-sync/candidates.md",
    )

    assert result.returncode == 0, result.stderr
    assert "# Template Sync Candidate Table" in result.stdout
    assert "- Saved candidate table: `.cache/template-sync/candidates.md`" in result.stdout
    assert "| README.md | Modified | requires all: baseline | Retained |" in result.stdout

    written_table = (tmp_path / ".cache/template-sync/candidates.md").read_text(encoding="utf-8")
    assert written_table.startswith("| Path | Change | Matched module relation |")
    assert "| README.md | Modified | requires all: baseline | Retained |" in written_table
    assert "# Template Sync Candidate Table" not in written_table


def test_write_candidates_rejects_paths_outside_repository(tmp_path: Path) -> None:
    """The optional output path uses the existing repo-root traversal guard."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(
        tmp_path,
        "--range-head",
        head_sha,
        "--write-candidates",
        "../candidates.md",
    )

    assert result.returncode == 1
    assert "Path escapes the repository root: ../candidates.md" in result.stderr


def test_ledger_only_reports_manifest_marker_and_todo_decisions(tmp_path: Path) -> None:
    """The adoption ledger can be generated without a git comparison range."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["baseline"],
            last_reviewed_template_commit=None,
            local_overrides=[
                {
                    "path": "README.md",
                    "reason": "Project-specific README.",
                    "default_decision": "SKIP",
                }
            ],
        ),
    )
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        (
            "- [ ] Confirm private vulnerability reporting.\n"
            "- [x] Record adoption mode for protected files.\n"
        ),
    )

    result = _run_generator(
        tmp_path,
        "--ledger-only",
        "--write-ledger",
        ".cache/template-sync/adoption-ledger.md",
    )

    assert result.returncode == 0, result.stderr
    assert "Saved adoption ledger: `.cache/template-sync/adoption-ledger.md`" in result.stdout
    assert "# Template Adoption Ledger" in result.stdout
    assert "Generated snapshot; review artifact only." in result.stdout
    assert (
        "| README.md | all: baseline | local override | "
        "Marker local override defaults to `SKIP`: Project-specific README."
    ) in result.stdout
    assert "| .pre-commit-config.yaml | all: baseline | trim |" in result.stdout
    assert "module-scoped inline blocks" in result.stdout
    assert (
        "| .github/copilot-instructions.md | all: agent-instructions | "
        "needs maintainer decision | Protected path is not retained by included modules"
    ) in result.stdout
    assert (
        "| templates/python/** | all: python | skip | Required module(s) not included: python."
        in (result.stdout)
    )
    assert "| _TODO-repo-init.md | manual setup | manual TODO | open:" in result.stdout
    assert "[line 1](../../_TODO-repo-init.md#L1)" in result.stdout
    assert "pre-commit run --all-files" in result.stdout
    assert "manual first-adoption review" in result.stdout
    assert "No range base was provided" not in result.stderr

    written_ledger = (tmp_path / ".cache/template-sync/adoption-ledger.md").read_text(
        encoding="utf-8"
    )
    assert written_ledger.startswith("# Template Adoption Ledger")
    assert (
        ".template-sync/manifest.yml` and `.template-sync/marker.yml` remain the authoritative"
        in written_ledger
    )
    assert "| `_TODO-repo-init.md` link |" in written_ledger


@pytest.mark.parametrize("mode", ("ledger-only", "first-adoption", "ranged", "preflight"))
def test_detailed_ledger_lists_pending_candidates_without_a_manifest_row(
    tmp_path: Path, mode: str
) -> None:
    """Every marker record has a dedicated entry even if an earlier row hides it."""
    _init_repo(
        tmp_path,
        extra_mappings=[
            {
                "pattern": ".github/instructions/*.instructions.md",
                "requires_all": ["agent-instructions"],
            },
            {"pattern": "CLAUDE.md", "requires_all": ["agent-instructions"]},
        ],
    )
    _write_text(tmp_path, "README.md", "old\n")
    base = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "new\n")
    head = _commit_all(tmp_path, "template change")
    exact = ".github/copilot-instructions.md"
    wildcard = ".github/instructions/guide.instructions.md"
    neighbor = ".github/instructions/neighbor.instructions.md"
    unmapped = ".cursor/rules/unmapped.mdc"
    unmapped_override = "AGENTS.md"
    rows = [
        (unmapped, head, "Unmapped protected instruction."),
        (exact, head, "Exact overlap."),
        (wildcard, head, "Wildcard with directory override."),
        (neighbor, head, "Neighboring path remains separate."),
        (unmapped_override, base, "Unmapped path with an override."),
        ("CLAUDE.md", head, "Mapped pending candidate without an override."),
        (exact, base, "Earlier source for the same path."),
    ]
    overrides = [
        {
            "path": path,
            "reason": "Locally owned.",
            "default_decision": "SKIP",
        }
        for path in (exact, ".github/instructions/", unmapped_override)
    ]
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["baseline", "agent-instructions"],
            last_reviewed_template_commit=base,
            local_overrides=overrides,
            deferred_candidates=[
                {"path": path, "source_commit": source, "reason": reason}
                for path, source, reason in rows
            ],
        ),
    )
    modes = {
        "ledger-only": ("--ledger-only",),
        "first-adoption": ("--ledger-only", "--first-adoption"),
        "ranged": ("--ledger", "--range-head", head),
        "preflight": ("--preflight",),
    }

    result = _run_generator(tmp_path, *modes[mode])

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("## Deferred Protected Candidates\n") == 1
    legacy_output, _, section = result.stdout.partition("## Deferred Protected Candidates\n\n")
    assert f"| {exact} | all: agent-instructions | local override |" in legacy_output
    assert "| CLAUDE.md | all: agent-instructions |" in legacy_output
    assert "Mapped pending candidate without an override." in legacy_output
    expected = "".join(
        f"- `{path}` from `{source}`\n  - `{reason}`\n" for path, source, reason in sorted(rows)
    )
    assert section.startswith(expected)
    if mode == "ledger-only":
        for flags in (("--summary",), ("--range-head", head)):
            without_ledger = _run_generator(tmp_path, *flags)
            assert without_ledger.returncode == 0, without_ledger.stderr
            assert "## Deferred Protected Candidates" not in without_ledger.stdout


@pytest.mark.parametrize("multiline", (False, True), ids=("one-line", "multiline"))
@pytest.mark.parametrize("with_range", (False, True), ids=("ledger-only", "ranged"))
def test_deferred_ledger_escapes_only_the_redirected_view_when_needed(
    tmp_path: Path, monkeypatch: Any, with_range: bool, multiline: bool
) -> None:
    """Both save routes preserve UTF-8 while respecting a legacy stdout codec."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head = _commit_all(tmp_path, "head")
    reason = "Review 雪 with `a|b` and literal " + r"\u96ea"
    utf8_reason = reason
    redirected_reason = r"Review \u96ea with `a|b` and literal \\u96ea"
    if multiline:
        reason += "\r\nSeparate line."
        utf8_reason = r"Review 雪 with `a|b` and literal \\u96ea\r\nSeparate line."
        redirected_reason += r"\r\nSeparate line."
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["baseline", "agent-instructions"],
            last_reviewed_template_commit=base,
            deferred_candidates=[
                {"path": ".cursor/rules/unmapped.mdc", "source_commit": head, "reason": reason}
            ],
        ),
    )
    path = ".cache/template-sync/ledger.md"
    mode = ("--ledger", "--range-head", head) if with_range else ("--ledger-only",)
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    result = _run_generator(tmp_path, *mode, "--write-ledger", path)
    assert result.returncode == 0, result.stderr
    assert (
        "Escaped display. Control characters, lone surrogates, or non-ASCII text" in result.stdout
    )
    assert redirected_reason in result.stdout
    assert utf8_reason in (tmp_path / path).read_text(encoding="utf-8")

    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    utf8 = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--repo-root",
            str(tmp_path),
            *mode,
        ],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    assert utf8.returncode == 0, utf8.stderr
    assert ("Escaped display." in utf8.stdout) is multiline
    assert utf8_reason in utf8.stdout


def test_pending_ledger_preserves_line_breaks_as_distinct_escaped_field_text() -> None:
    """A multiline reason and a reason with spaces retain distinct spellings."""
    reason = "Review 雪\r\nthen decide " + r"\x0d"
    records = (
        sync_candidates.DeferredProtectedCandidate(
            path="AGENTS.md", source_commit="a" * 40, reason=reason
        ),
        sync_candidates.DeferredProtectedCandidate(
            path="AGENTS.md", source_commit="b" * 40, reason=reason.replace("\r\n", " ")
        ),
    )

    rendered = sync_candidates.append_deferred_candidate_section("existing ledger", records)

    assert rendered.startswith("existing ledger\n\n## Deferred Protected Candidates\n\n")
    assert "Literal backslashes are doubled." in rendered
    assert r"Review 雪\r\nthen decide \\x0d" in rendered
    assert r"Review 雪 then decide \\x0d" in rendered


def test_pending_ledger_displays_a_lone_surrogate_without_escaping_valid_unicode() -> None:
    """A schema-valid escaped surrogate must not make a new UTF-8 ledger unwritable."""
    candidate = sync_candidates.DeferredProtectedCandidate(
        path="AGENTS.md", source_commit="a" * 40, reason="Review \u96ea and escaped \ud800."
    )

    for encoding in (None, "utf-8"):
        section = sync_candidates.format_deferred_candidate_section((candidate,), encoding=encoding)
        assert "Escaped display." in section
        assert "Review \u96ea and escaped \\ud800." in section.encode("utf-8").decode("utf-8")


def test_ledger_and_summary_report_local_path_ownership(tmp_path: Path) -> None:
    """Local path ownership records render separately from local overrides."""
    _init_repo(
        tmp_path,
        extra_mappings=[
            {"pattern": "schemas/**", "requires_all": ["schema"]},
        ],
    )
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["baseline"],
            last_reviewed_template_commit=None,
            local_path_ownership=[
                {
                    "path": "docs/",
                    "reason": "Project documentation is downstream-owned.",
                },
                {
                    "path": "schemas/local-project.schema.json",
                    "reason": "Project schema is downstream-owned.",
                    "overlap_exception_reason": "It lives near template schema examples.",
                },
            ],
        ),
    )

    ledger_result = _run_generator(tmp_path, "--ledger-only")
    summary_result = _run_generator(tmp_path, "--summary")

    assert ledger_result.returncode == 0, ledger_result.stderr
    assert (
        "| docs/ | local | local ownership | Marker local path ownership: "
        "Project documentation is downstream-owned."
    ) in ledger_result.stdout
    assert (
        "| schemas/local-project.schema.json | all: schema | local ownership | "
        "Marker local path ownership: Project schema is downstream-owned. "
        "Broad manifest overlap exception: It lives near template schema examples."
    ) in ledger_result.stdout
    assert "Marker local override defaults" not in ledger_result.stdout

    assert summary_result.returncode == 0, summary_result.stderr
    assert "## Local Path Ownership" in summary_result.stdout
    assert (
        "| docs/ | Project documentation is downstream-owned. | not recorded |"
        in summary_result.stdout
    )
    assert (
        "| schemas/local-project.schema.json | Project schema is downstream-owned. | "
        "It lives near template schema examples. |"
    ) in summary_result.stdout


def test_ledger_directory_ownership_reports_manifest_proximity(tmp_path: Path) -> None:
    """A directory ownership record over a broad manifest pattern reports its modules.

    ``selected_relation_for_path`` cannot match the directory path itself against a
    glob such as ``schemas/**``, so the ledger must derive the proximate modules
    from manifest mappings under the directory prefix instead of rendering ``local``.
    """
    _init_repo(
        tmp_path,
        extra_mappings=[
            {"pattern": "schemas/**", "requires_all": ["schema"]},
        ],
    )
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["baseline"],
            last_reviewed_template_commit=None,
            local_path_ownership=[
                {
                    "path": "schemas/",
                    "reason": "Project owns the schemas directory.",
                    "overlap_exception_reason": "Downstream owns this entire tree.",
                },
            ],
        ),
    )

    ledger_result = _run_generator(tmp_path, "--ledger-only")

    assert ledger_result.returncode == 0, ledger_result.stderr
    assert (
        "| schemas/ | all: schema | local ownership | "
        "Marker local path ownership: Project owns the schemas directory. "
        "Broad manifest overlap exception: Downstream owns this entire tree. "
        "Manifest proximity is documented by this ownership record."
    ) in ledger_result.stdout
    assert "| schemas/ | local |" not in ledger_result.stdout


def test_ledger_only_without_marker_uses_empty_marker_data(tmp_path: Path) -> None:
    """The upstream template can render a ledger before a marker exists."""
    _init_repo(tmp_path)

    result = _run_generator(tmp_path, "--ledger-only")

    assert result.returncode == 0, result.stderr
    assert "# Template Adoption Ledger" in result.stdout
    assert "- Marker: `.template-sync/marker.yml`" in result.stdout
    assert "- Included modules: none" in result.stdout
    assert "No range base was provided" not in result.stderr


def test_write_ledger_rejects_paths_outside_repository(tmp_path: Path) -> None:
    """The ledger snapshot path uses the existing repo-root traversal guard."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=None),
    )

    result = _run_generator(
        tmp_path,
        "--ledger-only",
        "--write-ledger",
        "../adoption-ledger.md",
    )

    assert result.returncode == 1
    assert "Path escapes the repository root: ../adoption-ledger.md" in result.stderr


def test_ledger_only_rejects_write_candidates_flag(tmp_path: Path) -> None:
    """`--ledger-only` cannot be combined with `--write-candidates`."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=None),
    )

    result = _run_generator(
        tmp_path,
        "--ledger-only",
        "--write-candidates",
        ".cache/template-sync/candidates.md",
    )

    assert result.returncode == 1
    assert "--write-candidates cannot be used with --ledger-only." in result.stderr


def test_ledger_flag_appends_ledger_after_candidate_table(tmp_path: Path) -> None:
    """`--ledger` (non-only) prints the candidate table followed by the adoption ledger."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        "- [ ] `privacy.private_context_quarantine` Review the fictional note.\n\n"
        "<!-- first-adoption-bootstrap-state: begin v1\n"
        '{"schema_version":1,"decisions":[{"key":"privacy.private_context_quarantine"}]}\n'
        "first-adoption-bootstrap-state: end -->\n",
    )

    result = _run_generator(
        tmp_path,
        "--range-head",
        head_sha,
        "--ledger",
        "--write-ledger",
        "delta-ledger.md",
    )

    assert result.returncode == 0, result.stderr
    assert "# Template Sync Candidate Table" in result.stdout
    assert "| README.md | Modified | requires all: baseline | Retained |" in result.stdout
    assert "# Template Adoption Ledger" in result.stdout
    assert "First-Adoption Privacy Review" not in result.stdout
    assert "fictional note" not in result.stdout
    assert "First-Adoption Privacy Review" not in (tmp_path / "delta-ledger.md").read_text(
        encoding="utf-8"
    )
    assert result.stdout.index("# Template Sync Candidate Table") < result.stdout.index(
        "# Template Adoption Ledger"
    )


def test_summary_reports_clean_adoption_without_unresolved_decisions(tmp_path: Path) -> None:
    """A clean marker produces a concise PR-description-ready summary."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions", "baseline"],
            last_reviewed_template_commit=None,
            protected_decisions=[
                {
                    "path": ".github/copilot-instructions.md",
                    "decision": "MERGE",
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Owner authorized protected edits on 2026-06-04.",
                    "authorized_scope": ".github/copilot-instructions.md only.",
                }
            ],
        ),
    )
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        (
            "# Repository Initialization Checklist\n"
            "\n"
            "## Manual GitHub Settings\n"
            "\n"
            "- [x] Private vulnerability reporting decision recorded.\n"
            "\n"
            "## Maintainer Policy Decisions\n"
            "\n"
            "- [x] Adoption mode recorded.\n"
            "\n"
            "## Protected-File Adoption Decisions\n"
            "\n"
            "- [x] Protected-file edits authorized by maintainer.\n"
            "\n"
            "## Unresolved Settings\n"
            "\n"
            "- [x] No unresolved settings remain.\n"
        ),
    )

    result = _run_generator(tmp_path, "--summary")

    assert result.returncode == 0, result.stderr
    assert "# Template Adoption Summary" in result.stdout
    assert "# Template Adoption Ledger" not in result.stdout
    assert "## Included Modules" in result.stdout
    assert "## Excluded Modules" in result.stdout
    included_modules = _summary_section_modules(result.stdout, "Included Modules")
    excluded_modules = _summary_section_modules(result.stdout, "Excluded Modules")
    assert "agent-instructions" in included_modules
    assert "baseline" in included_modules
    assert "agent-instructions" not in excluded_modules
    assert "python" in excluded_modules
    assert "python" not in included_modules
    assert (
        "| .github/copilot-instructions.md | MERGE | minimal-preservation | authorized |"
        in result.stdout
    )
    assert (
        "- Unresolved maintainer decisions remain in available machine-readable state: No."
        in result.stdout
    )
    assert "No unchecked items in machine-interpretable checklist sections." in result.stdout
    assert "First-adoption privacy review:" not in result.stdout
    assert "python .template-sync/scripts/run_first_adoption_checks.py" in result.stdout
    assert 'pytest tests/ -m "not slow" -v --cov --cov-report=term-missing' not in result.stdout


@pytest.mark.parametrize(
    "status",
    (
        "not_yet_asked",
        "asked_and_deferred",
        "unavailable_manual_review_required",
        "resolved",
    ),
)
def test_summary_reports_recorded_privacy_decision(tmp_path: Path, status: str) -> None:
    """Use authoritative state even when a visible checkbox says otherwise."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions", "baseline"],
            last_reviewed_template_commit=None,
            protected_decisions=[
                {
                    "path": ".github/copilot-instructions.md",
                    "decision": "MERGE",
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Maintainer approved guide preservation.",
                    "authorized_scope": ".github/copilot-instructions.md only.",
                }
            ],
        ),
    )
    state = cast(Any, importlib.import_module("first_adoption_state"))
    record = state.default_privacy_checkpoint()
    record["status"] = status
    if status == "resolved":
        record.update(answer="reviewed", dependent_file_status="reviewed")
    raw_state = json.dumps({"schema_version": 1, "decisions": [record]})
    checklist = (
        "# Repository Initialization Checklist\n\n"
        "## Unresolved Settings\n\n"
        "- [x] Other settings reviewed.\n\n"
        "- [ ] `privacy.private_context_quarantine` Fictional checklist reminder used for testing.\n\n"
        f"{state.BOOTSTRAP_STATE_BEGIN}\n{raw_state}\n{state.BOOTSTRAP_STATE_END}\n"
    )
    _write_text(tmp_path, "_TODO-repo-init.md", checklist)
    path = tmp_path / "_TODO-repo-init.md"
    original = path.read_bytes()

    results = {
        mode: _run_generator(tmp_path, mode, "--first-adoption")
        for mode in ("--summary", "--ledger-only")
    }
    summary = results["--summary"]
    ledger = results["--ledger-only"]

    assert summary.returncode == 0, summary.stderr
    assert ledger.returncode == 0, ledger.stderr
    expected_open = "No" if status == "resolved" else "Yes"
    assert (
        "- Unresolved maintainer decisions remain in available machine-readable state: "
        f"{expected_open}."
    ) in summary.stdout
    expected_status = f"`{status}`. {state.PRIVACY_STATUS_TEXT[status]}"
    assert f"- First-adoption privacy review: {expected_status}" in summary.stdout
    assert f"- Status: {expected_status}" in ledger.stdout
    assert "Fictional checklist reminder used for testing." not in summary.stdout
    assert path.read_bytes() == original


def test_summary_fails_closed_for_an_invalid_recorded_privacy_decision(tmp_path: Path) -> None:
    """Reject a malformed record before rendering an adoption summary."""
    _init_repo(tmp_path)
    state = cast(Any, importlib.import_module("first_adoption_state"))
    record = state.default_privacy_checkpoint()
    record["notes"] = "Fictional note outside the closed record fields."
    payload = json.dumps({"schema_version": 1, "decisions": [record]})
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        "# Repository Initialization Checklist\n\n"
        f"{state.BOOTSTRAP_STATE_BEGIN}\n{payload}\n{state.BOOTSTRAP_STATE_END}\n",
    )

    result = _run_generator(tmp_path, "--summary", "--first-adoption")

    assert result.returncode != 0
    assert not result.stdout
    assert "Invalid first-adoption privacy checkpoint." in result.stderr
    assert record["notes"] not in result.stderr


@pytest.mark.parametrize("mode", ("--summary", "--ledger-only"))
def test_generic_reports_skip_first_adoption_state(tmp_path: Path, mode: str) -> None:
    """Routine reconciliation keeps manual TODOs and ignores reserved privacy state."""
    _init_repo(tmp_path)
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        "# Repository Initialization Checklist\n\n## Unresolved Settings\n\n"
        "- [ ] Verify the repository label.\n"
        "- [ ] `privacy.private_context_quarantine` Review the fictional note.\n\n"
        "<!-- first-adoption-bootstrap-state: begin v1\n"
        '{"schema_version":1,"decisions":[{"key":"privacy.private_context_quarantine"}]}\n'
        "first-adoption-bootstrap-state: end -->\n",
    )

    result = _run_generator(tmp_path, mode)

    assert result.returncode == 0, result.stderr
    assert "Verify the repository label." in result.stdout
    assert "fictional note" not in result.stdout
    assert "First-adoption privacy review:" not in result.stdout
    assert "## First-Adoption Privacy Review" not in result.stdout


@pytest.mark.parametrize("flags", ((), ("--first-adoption",)))
def test_summary_rejects_non_utf8_without_a_traceback(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    """Both summaries give the same stable guidance for unsupported bytes."""
    _init_repo(tmp_path)
    (tmp_path / "_TODO-repo-init.md").write_bytes(b"# Initialization\n\xff\n")

    result = _run_generator(tmp_path, "--summary", *flags)

    assert result.returncode == 1
    assert not result.stdout
    assert result.stderr.strip() == "ERROR: First-adoption checklist must use UTF-8."


@pytest.mark.parametrize("present", (False, True))
def test_first_adoption_summary_distinguishes_missing_and_empty_checklists(
    tmp_path: Path, present: bool
) -> None:
    """An absent decision stays unrecorded in newly created or legacy checklists."""
    _init_repo(tmp_path)
    if present:
        (tmp_path / "_TODO-repo-init.md").touch()

    result = _run_generator(tmp_path, "--summary", "--first-adoption")

    assert result.returncode == 0, result.stderr
    expected = "found; not machine-interpretable" if present else "not found"
    assert f"First-adoption checklist: `_TODO-repo-init.md` ({expected})" in result.stdout
    assert "First-adoption privacy review: unrecorded in structured state." in result.stdout
    assert "Confirm the maintainer's current decision" in result.stdout


@pytest.mark.parametrize("manual_status", ("asked_and_deferred", "resolved"))
def test_first_adoption_reports_distinguish_manual_state_from_starter(
    tmp_path: Path, manual_status: str
) -> None:
    """No structured record is evidence of absence, not an actual maintainer decision."""
    _init_repo(tmp_path)
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        "# Repository Initialization Checklist\n\n"
        "## First-Adoption Privacy Review\n\n"
        f"- [ ] `privacy.private_context_quarantine` Review artifacts. State: `{manual_status}`.\n",
    )

    for flags in (("--preflight",), ("--ledger-only", "--first-adoption")):
        result = _run_generator(tmp_path, *flags)

        assert result.returncode == 0, result.stderr
        assert "Status: unrecorded in structured state." in result.stdout
        assert "If starting a new checkpoint, use `not_yet_asked`." in result.stdout
        assert "Status: `not_yet_asked`." not in result.stdout
        assert f"Status: `{manual_status}`." not in result.stdout


@pytest.mark.parametrize("flags", ((), ("--ledger",), ("--preflight",)))
def test_first_adoption_modifier_requires_a_supported_mode(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    """Require an explicit report mode for the first-adoption modifier."""
    _init_repo(tmp_path)

    result = _run_generator(tmp_path, "--first-adoption", *flags)

    assert result.returncode == 1
    assert not result.stdout
    assert result.stderr.strip() == "ERROR: --first-adoption requires --summary or --ledger-only."


def test_summary_reports_deferred_overrides_and_documented_todo_items(
    tmp_path: Path,
) -> None:
    """Deferred marker records and documented unchecked TODOs remain visible."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["baseline"],
            last_reviewed_template_commit=None,
            local_overrides=[
                {
                    "path": "README.md",
                    "reason": "Owner has not chosen the downstream README treatment.",
                    "default_decision": "DEFER",
                }
            ],
            deferred_candidates=[
                {
                    "path": ".github/copilot-instructions.md",
                    "source_commit": "a" * 40,
                    "reason": "Awaiting protected-file authorization.",
                }
            ],
        ),
    )
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        (
            "# Repository Initialization Checklist\n"
            "\n"
            "## Discoverable Repository State\n"
            "\n"
            "- [ ] Repository owner/name recorded from Git remote.\n"
            "\n"
            "## Maintainer Policy Decisions\n"
            "\n"
            "- [ ] Security vulnerability reporting channel selected.\n"
            "\n"
            "## Resolution Evidence\n"
            "\n"
            "- [ ] Evidence captured for resolved settings.\n"
        ),
    )

    result = _run_generator(tmp_path, "--summary")

    assert result.returncode == 0, result.stderr
    assert "| README.md | DEFER | Owner has not chosen the downstream README treatment. |" in (
        result.stdout
    )
    assert (
        "`README.md`: local override; Marker local override defaults to `DEFER`: "
        "Owner has not chosen the downstream README treatment."
    ) in result.stdout
    assert "Deferred protected candidate: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" in result.stdout
    assert (
        "- Unresolved maintainer decisions remain in available machine-readable state: Yes."
        in result.stdout
    )
    assert (
        "- Maintainer Policy Decisions: Security vulnerability reporting channel selected. "
        "(`_TODO-repo-init.md` line 9)"
    ) in result.stdout
    assert (
        "- Discoverable Repository State: Repository owner/name recorded from Git remote. "
        "(`_TODO-repo-init.md` line 5)"
    ) in result.stdout


def test_summary_surfaces_deferred_candidate_unmatched_by_manifest_rows(
    tmp_path: Path,
) -> None:
    """Deferred candidates sharing a templated reason are deduplicated by path, not text."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions", "baseline"],
            last_reviewed_template_commit=None,
            deferred_candidates=[
                {
                    "path": ".github/copilot-instructions.md",
                    "source_commit": "a" * 40,
                    "reason": "Awaiting protected-file authorization.",
                },
                {
                    "path": "AGENTS.md",
                    "source_commit": "b" * 40,
                    "reason": "Awaiting protected-file authorization.",
                },
            ],
        ),
    )

    result = _run_generator(tmp_path, "--summary")

    assert result.returncode == 0, result.stderr
    # The manifest-matched candidate is surfaced via its ledger row.
    assert "Deferred protected candidate: " + "a" * 40 in result.stdout
    # The candidate whose path matches no deferred-candidate ledger row must still be
    # surfaced even though it shares the templated reason text of the matched one.
    assert (
        "`AGENTS.md`: deferred protected candidate from `" + "b" * 40 + "`; "
        "Awaiting protected-file authorization."
    ) in result.stdout


def test_summary_reports_protected_file_removal_authorization(tmp_path: Path) -> None:
    """REMOVE-LOCAL protected decisions keep authorization fields in the summary."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            last_reviewed_template_commit=None,
            protected_decisions=[
                {
                    "path": "GEMINI.md",
                    "decision": "REMOVE-LOCAL",
                    "authorization_basis": "Owner explicitly authorized removing GEMINI.md.",
                    "authorized_scope": "GEMINI.md only.",
                    "reason": "Gemini agent not used by this repository.",
                }
            ],
        ),
    )

    result = _run_generator(tmp_path, "--summary")

    assert result.returncode == 0, result.stderr
    assert (
        "| GEMINI.md | REMOVE-LOCAL | not recorded | authorized | "
        "Owner explicitly authorized removing GEMINI.md. | GEMINI.md only. | "
        "not recorded | Gemini agent not used by this repository. |"
    ) in result.stdout


def test_summary_reports_non_interpretable_todo_without_inferring_tasks(
    tmp_path: Path,
) -> None:
    """A non-document-shaped TODO file is reported but not parsed as policy state."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=None),
    )
    _write_text(tmp_path, "_TODO-repo-init.md", "- [ ] Random local cleanup task\n")

    result = _run_generator(tmp_path, "--summary")

    assert result.returncode == 0, result.stderr
    assert "found; not machine-interpretable" in result.stdout
    assert (
        "`_TODO-repo-init.md` is present but not machine-interpretable; "
        "unchecked items were not parsed."
    ) in result.stdout
    assert "manual review is required" in result.stdout
    assert "Random local cleanup task" not in result.stdout


def test_summary_rejects_todo_when_title_is_not_first_content_line(
    tmp_path: Path,
) -> None:
    """A documented H1 that appears after preamble is not treated as interpretable."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=None),
    )
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        (
            "Downstream preamble that is not the documented title.\n"
            "\n"
            "# Repository Initialization Checklist\n"
            "\n"
            "## Maintainer Policy Decisions\n"
            "\n"
            "- [ ] Security vulnerability reporting channel selected.\n"
        ),
    )

    result = _run_generator(tmp_path, "--summary")

    assert result.returncode == 0, result.stderr
    assert "found; not machine-interpretable" in result.stdout
    assert (
        "`_TODO-repo-init.md` is present but not machine-interpretable; "
        "unchecked items were not parsed."
    ) in result.stdout
    assert "manual review is required" in result.stdout
    assert "Security vulnerability reporting channel selected." not in result.stdout


@pytest.mark.parametrize("mode_flag", ["--ledger", "--ledger-only", "--preflight"])
def test_summary_is_mutually_exclusive_with_other_review_modes(
    tmp_path: Path,
    mode_flag: str,
) -> None:
    """`--summary` is part of the existing mutually-exclusive mode group."""
    _init_repo(tmp_path)

    result = _run_generator(tmp_path, "--summary", mode_flag)

    assert result.returncode == 2
    assert "not allowed with argument" in result.stderr


def test_preflight_without_marker_reports_questionnaire_and_reused_ledger(
    tmp_path: Path,
) -> None:
    """The read-only preflight mode works before a marker is created."""
    _init_repo(tmp_path)

    result = _run_generator(tmp_path, "--preflight")

    assert result.returncode == 0, result.stderr
    assert "# First-Adoption Preflight Report" in result.stdout
    assert "Read-only planning artifact." in result.stdout
    assert "Marker: `.template-sync/marker.yml` (not found;" in result.stdout
    assert "GitHub metadata: not requested" in result.stdout
    assert "Which vulnerability reporting channel should `SECURITY.md` publish?" in result.stdout
    assert "## Raw First-Adoption State" in result.stdout
    assert "### Missing State Files" in result.stdout
    assert "`_ADOPTION-DIFFICULTIES.md`" in result.stdout
    assert "## `_TODO-repo-init.md` Starter" in result.stdout
    assert "state: `[not yet asked, asked and deferred, or unavailable" in result.stdout
    assert "## Reused Adoption Ledger" in result.stdout
    assert "# Template Adoption Ledger" in result.stdout
    assert (
        "| .github/copilot-instructions.md | all: agent-instructions | "
        "needs maintainer decision | Protected path is not retained by included modules"
    ) in result.stdout
    assert "No range base was provided" not in result.stderr


def test_preflight_github_starter_lists_four_fields_for_each_setting(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The read-only preflight emits every setting field without credentials."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    gh_config = tmp_path / ".gh-test-config"
    gh_config.mkdir()
    monkeypatch.setenv("GH_CONFIG_DIR", str(gh_config))
    for credential in (
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
    ):
        monkeypatch.delenv(credential, raising=False)

    result = _run_generator(tmp_path, "--preflight")

    assert result.returncode == 0, result.stderr
    starter = result.stdout.split("## `_TODO-repo-init.md` Starter\n", 1)[1]
    manual_settings = starter.split("## Manual GitHub Settings\n", 1)[1].split(
        "## Maintainer Policy Decisions\n", 1
    )[0]
    tasks = manual_settings.split("- [ ] ")[1:]
    assert len(tasks) == 5
    expected_fields = [
        "Owner decision",
        "Remote state verified",
        "Manual action required",
        "Official documentation URL checked",
    ]
    expected_observations = (
        ("Private vulnerability reporting",),
        ("Discussions",),
        ("Labels",),
        ("Default branch",),
        ("Repository rulesets", "Default-branch protection"),
    )
    for task, observations in zip(tasks, expected_observations, strict=True):
        fields = [
            line.removeprefix("  - **").partition(":**")[0]
            for line in task.splitlines()
            if line.startswith("  - **")
        ]
        assert fields == expected_fields
        remote = next(line for line in task.splitlines() if "**Remote state verified:**" in line)
        assert remote.count("Unobserved (not requested). Manual review remains available.") == len(
            observations
        )
        for setting in observations:
            assert (
                f"{setting}: Unobserved (not requested). Manual review remains available." in remote
            )
    assert "GitHub metadata: not requested" in result.stdout
    assert not (tmp_path / "_TODO-repo-init.md").exists()


@pytest.mark.parametrize(
    ("pagination", "collection"),
    [
        ("complete", "finished"),
        ("partial", "finished"),
        ("complete", "unfinished"),
        ("complete", "unconfirmed"),
        ("complete", "invalid-time"),
        ("complete", "after-collection"),
    ],
)
def test_preflight_evidence_preserves_owner_confirmation_and_observed_check_contexts(
    tmp_path: Path, pagination: str, collection: str
) -> None:
    """The command renders evidence supplied on stdin without contacting the host."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    revision = "a" * 40
    check = {
        "name": "Renamed Python check",
        "head_sha": revision.upper(),
        "status": "completed",
        "conclusion": "success",
        "started_at": "2026-06-04T10:00:00Z",
        "completed_at": "2026-06-04T10:03:00Z",
    }
    checks = [
        check,
        check,
        {**check, "name": "Earlier check", "head_sha": "b" * 40},
        {**check, "name": "Template example", "conclusion": "skipped"},
    ]
    if collection == "unfinished":
        checks.append({**check, "name": "Unfinished check", "status": "in_progress"})
    if collection == "invalid-time":
        checks.append({**check, "name": "Unverified timestamp check", "started_at": "unknown"})
    if collection == "after-collection":
        checks.append(
            {
                **check,
                "name": "Future check",
                "started_at": "2026-06-05T10:00:00Z",
                "completed_at": "2026-06-05T10:01:00Z",
            }
        )
    docs_url = "https://docs.github.com/en/discussions?tool=webui"
    action_completion = {
        "action": "Disabled Discussions",
        "actor": "Repository owner",
        "confirmed_on": "2026-06-04",
        "source": "Recorded configuration change",
    }
    evidence = {
        "host": "github.com",
        "repository": "example/project",
        "settings": {
            "discussions": {
                "owner_decision": {"choice": "Enable Discussions", "source": "Owner note"},
                "owner_confirmation": {
                    "setting": "discussions",
                    "value": True,
                    "actor": "Maintainer",
                    "confirmed_on": "2026-06-03",
                    "source": "Checked the Discussions tab",
                },
                "documentation_check": {"url": docs_url, "checked_on": "2026-06-05"},
                **({"action_completion": action_completion} if collection == "finished" else {}),
            },
            "branch_protection": {
                "action": "Choose required CI checks",
                "completed_checks": {
                    "revision": revision,
                    "source": "Actions run 112",
                    "observed_on": "2026-06-04",
                    "pagination": pagination,
                    "diagnostics": "Source includes workflow attempt one.",
                    "workflows_complete": collection != "unconfirmed",
                    "checks": checks,
                },
            },
        },
    }

    result = _run_generator(
        tmp_path,
        "--preflight",
        "--github-settings-evidence-stdin",
        stdin_text=json.dumps(evidence),
    )

    assert result.returncode == 0, result.stderr
    assert "GitHub metadata: not requested" in result.stdout
    starter = result.stdout.split("## `_TODO-repo-init.md` Starter\n", 1)[1]
    manual_settings = starter.split("## Manual GitHub Settings\n", 1)[1].split(
        "## Maintainer Policy Decisions\n", 1
    )[0]
    assert "Supplied owner decision: `Enable Discussions`" in manual_settings
    assert (
        "Owner confirmation for Discussions: `true`; actor `Maintainer`; date `2026-06-03`"
        in manual_settings
    )
    assert f"Checked `{docs_url}` on `2026-06-05`" in manual_settings
    if collection == "finished":
        assert "Owner completion evidence: `Disabled Discussions`" in manual_settings
        assert "actor `Repository owner`; date `2026-06-04`" in manual_settings
        assert "source `Recorded configuration change`" in manual_settings
    else:
        assert "Owner completion evidence:" not in manual_settings
        assert "When an action is complete, record its completion evidence." in manual_settings
        assert "For outstanding work" in manual_settings
    assert "Check collection for" in manual_settings
    assert "Source includes workflow attempt one." in manual_settings
    if pagination == "complete" and collection == "finished":
        assert manual_settings.count("`Renamed Python check`") == 1
        assert "Completed contexts for the maintainer to consider" in manual_settings
    else:
        expected = (
            "Collection incomplete"
            if pagination == "partial"
            else "Applicable workflows lack completed execution evidence"
        )
        assert f"{expected}. Keep required checks pending." in manual_settings
        assert "Renamed Python check" not in manual_settings
    for unrelated in (
        "Earlier check",
        "Template example",
        "Unfinished check",
        "Unverified timestamp check",
        "Future check",
    ):
        assert unrelated not in manual_settings
    assert not (tmp_path / "_TODO-repo-init.md").exists()


def test_preflight_default_branch_observation_is_separate_from_local_hint(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """A matched non-main default is verified without treating the local ref as host state."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    revision = _commit_all(tmp_path, "Create fixture")
    _git(tmp_path, "update-ref", "refs/remotes/origin/local-default", revision)
    _git(tmp_path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/local-default")

    def metadata(_root: Path, repository: str, **kwargs: Any) -> Any:
        assert repository == "example/project"
        assert kwargs["include_metadata"] is True
        observations = tuple(
            sync_candidates.GitHubObservation(
                setting=setting,
                value=value,
                observed=True,
                basis="rest",
                source="matched repository metadata",
                observed_at="2026-06-04T10:00:00Z",
            )
            for setting, value in (("repository", repository), ("default_branch", "trunk"))
        )
        return sync_candidates.GitHubMetadata(requested=True, observations=observations)

    monkeypatch.setattr(sync_candidates, "discover_github_metadata", metadata)

    assert (
        sync_candidates.main(
            ["--repo-root", str(tmp_path), "--preflight", "--include-github-metadata"]
        )
        == 0
    )
    rendered = capsys.readouterr().out
    default = rendered.split("- [ ] Default branch decision:", 1)[1].split(
        "- [ ] Repository ruleset", 1
    )[0]
    verified = next(line for line in default.splitlines() if "**Remote state verified:**" in line)
    action = next(line for line in default.splitlines() if "**Manual action required:**" in line)

    assert "Default branch: `trunk`." in verified
    assert "observed complete" in verified
    assert "`matched repository metadata`" in verified
    assert "Branch hint, from local Git or available discovery: `local-default`." in verified
    assert "`[keep recorded default branch, rename, or defer]`" in default
    assert "Preserve a deferral until its trigger." in action
    assert "rename" not in action.lower()
    assert "View all branches" in verified
    assert not (tmp_path / "_TODO-repo-init.md").exists()


def test_preflight_evidence_keeps_report_fence_and_fields_intact(tmp_path: Path) -> None:
    """Supplied formatting remains literal in the preflight CLI starter."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    example = "Review `triage`\n```\n- [ ] Sample checklist entry"
    evidence = {
        "host": "github.com",
        "repository": "example/project",
        "settings": {"labels": {"action": example}},
    }

    result = _run_generator(
        tmp_path, "--preflight", "--github-settings-evidence-stdin", stdin_text=json.dumps(evidence)
    )

    assert result.returncode == 0, result.stderr
    starter = (
        result.stdout.split("## `_TODO-repo-init.md` Starter\n", 1)[1]
        .split("\n## Module-Selection Decision Aid", 1)[0]
        .strip()
    )
    fences = [line for line in starter.splitlines() if line.startswith("```")]
    assert fences == ["```markdown", "```"]
    settings = starter.split("## Manual GitHub Settings\n", 1)[1].split(
        "\n## Maintainer Policy Decisions", 1
    )[0]
    assert settings.count("\n- [ ] ") == 5
    assert "\n- [ ] Sample checklist entry" not in starter
    label_task = settings.split("- [ ] Labels decision", 1)[1].split(
        "- [ ] Default branch decision", 1
    )[0]
    owner, remote, action, documentation = [
        line for line in label_task.splitlines() if line.startswith("  - **")
    ]
    assert "Not yet asked" in owner
    assert "Unobserved (not requested)" in remote
    assert json.dumps(example) in action
    assert "JSON-escaped literal" in action
    assert "Unchecked." in documentation
    assert not (tmp_path / "_TODO-repo-init.md").exists()


def test_preflight_rejects_settings_evidence_scoped_to_another_repository(tmp_path: Path) -> None:
    """Explicit evidence applies only to its repository and GitHub host."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")

    result = _run_generator(
        tmp_path,
        "--preflight",
        "--github-settings-evidence-stdin",
        stdin_text=json.dumps(
            {"host": "github.com", "repository": "example/mirror", "settings": {}}
        ),
    )

    assert result.returncode == 1
    assert "GitHub settings evidence does not match the adoption target." in result.stderr
    assert "Check the evidence identity against the downstream Git remote" in result.stderr
    assert "GitHub Enterprise Server API base" in result.stderr


def test_preflight_ghes_accepts_host_matched_evidence_without_opt_in_lookup(tmp_path: Path) -> None:
    """An explicit GHES remote can use checked documents without credentials."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://git.example.test/example/project.git")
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

    result = _run_generator(
        tmp_path,
        "--preflight",
        "--github-api-base",
        "https://git.example.test/api/v3",
        "--github-settings-evidence-stdin",
        stdin_text=json.dumps(evidence),
    )

    assert result.returncode == 0, result.stderr
    assert "GitHub metadata: not requested" in result.stdout
    assert f"Checked `{url}` on `2026-06-07`" in result.stdout
    assert (
        "Select the deployed version in the [GitHub Enterprise Server documentation]"
        in result.stdout
    )


def test_preflight_ghes_accepts_identity_without_claiming_observations(tmp_path: Path) -> None:
    """An offline adopter can identify the target before obtaining any observations."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://git.example.test/example/project.git")

    result = _run_generator(
        tmp_path,
        "--preflight",
        "--github-api-base",
        "https://git.example.test/api/v3",
        "--github-settings-evidence-stdin",
        stdin_text=json.dumps(
            {"host": "git.example.test", "repository": "example/project", "settings": {}}
        ),
    )

    assert result.returncode == 0, result.stderr
    assert "GitHub metadata: not requested" in result.stdout
    assert result.stdout.count("**Owner decision:**") == 5
    assert "**Remote state verified:**" in result.stdout
    assert "Unobserved (not requested)" in result.stdout


def test_preflight_rejects_unknown_nested_evidence_field(tmp_path: Path) -> None:
    """A mistyped field in a new evidence object must not vanish silently."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    evidence = {
        "host": "github.com",
        "repository": "example/project",
        "settings": {
            "discussions": {
                "owner_decision": {
                    "choice": "leave disabled",
                    "source": "owner",
                    "trigger_date": "later",
                }
            }
        },
    }

    result = _run_generator(
        tmp_path, "--preflight", "--github-settings-evidence-stdin", stdin_text=json.dumps(evidence)
    )

    assert result.returncode == 1
    assert "owner_decision contains an unsupported field" in result.stderr
    assert not (tmp_path / "_TODO-repo-init.md").exists()


@pytest.mark.parametrize(
    ("basis", "value", "observed", "expected"),
    [
        ("auth-required", None, False, "Manual review remains required."),
        ("permission-required", None, False, "Manual review remains required."),
        ("not-found-or-not-visible", None, False, "Manual review remains required."),
        ("rest", False, True, "`false` (disabled, observed)"),
        ("rest", True, True, "`true` (enabled, observed)"),
        ("rest", [], True, "observed empty list"),
        ("rest", None, True, "observed absent"),
    ],
)
def test_manual_setting_observation_keeps_meanings_distinct(
    basis: str, value: Any, observed: bool, expected: str
) -> None:
    """Missing access, explicit values, and a verified absence display differently."""
    observation = sync_candidates.GitHubObservation(
        setting="discussions",
        value=value,
        observed=observed,
        basis=basis,
        source="repository metadata",
        observed_at="2026-06-04T09:00:00Z",
        diagnostics=(("message", "Fixture diagnostic"),),
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))

    result = sync_candidates.format_manual_github_observation(metadata, "discussions")

    assert expected in result
    assert f"`{basis}`" in result
    assert "`repository metadata`" in result
    assert "`Fixture diagnostic`" in result
    if not observed:
        assert "(disabled, observed)" not in result
        assert "observed absent" not in result


@pytest.mark.parametrize("reported_repo", ["example/mirror", "example/renamed-project"])
def test_checklist_prefers_adoption_origin_to_other_github_observations(
    tmp_path: Path, reported_repo: str
) -> None:
    """A repository or host mismatch cannot confirm a setting for the target."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "aaa-mirror", "https://github.com/example/mirror.git")
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    discovery = sync_candidates.discover_repository_state(
        repo_root=tmp_path,
        marker_path=tmp_path / ".template-sync/marker.yml",
        todo_path=tmp_path / "_TODO-repo-init.md",
        include_github_metadata=False,
    )
    observations = tuple(
        sync_candidates.GitHubObservation(
            setting=setting,
            value=value,
            observed=True,
            basis="rest",
            source="other repository metadata",
            observed_at="2026-06-09T10:00:00Z",
        )
        for setting, value in (
            ("repository", reported_repo),
            ("default_branch", "other-target-only"),
            ("discussions", False),
        )
    )
    discovery = replace(
        discovery,
        github_metadata=sync_candidates.GitHubMetadata(requested=True, observations=observations),
        likely_default_branch="other-target-only",
    )

    starter = sync_candidates.format_todo_starter(discovery, sync_candidates.empty_marker_data())

    assert "Repository owner/name recorded: `example/project`" in starter
    assert "Could not match GitHub metadata to this adoption target." in starter
    assert "Verify the remote and GitHub API host." in starter
    assert reported_repo not in starter
    assert "other-target-only" not in starter
    assert "`false` (disabled, observed)" not in starter


@pytest.mark.parametrize("use_local_origin", [False, True])
def test_preflight_reports_metadata_mismatch_without_reusing_its_branch(
    tmp_path: Path, monkeypatch: Any, capsys: Any, use_local_origin: bool
) -> None:
    """The adoption summary and questionnaire agree with the starter's target."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "aaa-mirror", "https://github.com/example/mirror.git")
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    revision = _commit_all(tmp_path, "Create fixture")
    if use_local_origin:
        _git(tmp_path, "update-ref", "refs/remotes/origin/local-default", revision)
        _git(
            tmp_path,
            "symbolic-ref",
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/local-default",
        )
    observations = tuple(
        sync_candidates.GitHubObservation(
            setting=setting,
            value=value,
            observed=True,
            basis="rest",
            source="other repository metadata",
            observed_at="2026-06-09T10:00:00Z",
        )
        for setting, value in (
            ("repository", "example/mirror"),
            ("default_branch", "mirror-default"),
        )
    )
    monkeypatch.setattr(
        sync_candidates,
        "discover_github_metadata",
        lambda *_args, **_kwargs: sync_candidates.GitHubMetadata(
            requested=True, observations=observations
        ),
    )

    assert (
        sync_candidates.main(
            ["--repo-root", str(tmp_path), "--preflight", "--include-github-metadata"]
        )
        == 0
    )
    rendered = capsys.readouterr().out
    assert "- Repository owner/name: `example/project`" in rendered
    diagnostic = rendered.index("GitHub metadata did not match the adoption target")
    assert rendered.index("mirror-default") > diagnostic
    questionnaire = rendered.split("## Maintainer Questionnaire\n", 1)[1].split(
        "## Module-Selection Decision Aid\n", 1
    )[0]
    assert "mirror-default" not in questionnaire
    if use_local_origin:
        assert "Likely default branch: `local-default`" in rendered
        assert "Should the default branch remain `local-default`" in questionnaire
        assert "Repository default branch recorded: `local-default`" in questionnaire
    else:
        assert "Likely default branch: `manual review required`" in rendered
        assert "Should the default branch remain `[recorded default branch]`" in questionnaire


@pytest.mark.parametrize("include_metadata", [False, True])
def test_preflight_keeps_local_default_for_unknown_remote(
    tmp_path: Path, monkeypatch: Any, capsys: Any, include_metadata: bool
) -> None:
    """Unavailable provider attribution does not discard a real local Git hint."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://git.example.test/example/project.git")
    revision = _commit_all(tmp_path, "Create fixture")
    _git(tmp_path, "update-ref", "refs/remotes/origin/local-default", revision)
    _git(tmp_path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/local-default")
    monkeypatch.setattr(
        sync_candidates,
        "discover_github_metadata",
        lambda *_args, **_kwargs: sync_candidates.GitHubMetadata(requested=include_metadata),
    )
    arguments = ["--repo-root", str(tmp_path), "--preflight"]
    if include_metadata:
        arguments.append("--include-github-metadata")

    assert sync_candidates.main(arguments) == 0
    rendered = capsys.readouterr().out
    assert "Repository default branch recorded: `local-default`" in rendered
    assert "Should the default branch remain `local-default`" in rendered
    assert ("No GitHub adoption target was identified." in rendered) is include_metadata
    assert "GitHub metadata did not match the adoption target." not in rendered
    assert "**Remote state verified:**" not in rendered


@pytest.mark.parametrize(
    ("rulesets", "partial", "message"),
    [
        (["Deployment", "Build"], False, None),
        (
            [{"name": "Build", "enforcement": "evaluate"}, {"name": "Deployment"}],
            False,
            "Observations differ",
        ),
        (
            [{"name": "Deployment", "id": 2}, {"name": "Deployment", "id": 3}],
            False,
            "cannot be compared by unique name",
        ),
        (["Different"], True, None),
    ],
)
def test_ruleset_confirmation_compares_only_observed_facts(
    rulesets: Any, partial: bool, message: str | None
) -> None:
    """Equivalent names and provider summaries do not report false conflicts."""
    metadata = sync_candidates.GitHubMetadata(
        requested=True,
        observations=(
            sync_candidates.GitHubObservation(
                setting="rulesets",
                value=[
                    {"id": 1, "name": "Build", "enforcement": "active"},
                    {"id": 2, "name": "Deployment", "enforcement": "active"},
                ],
                observed=True,
                basis="rest",
                source="repository rulesets",
                observed_at="2026-06-07T10:00:00Z",
                partial=partial,
            ),
        ),
    )
    confirmation = {
        "setting": "rulesets",
        "value": rulesets,
        "actor": "maintainer",
        "source": "manual observation",
        "confirmed_on": "2026-06-07",
    }

    rendered = sync_candidates.format_owner_confirmation(
        confirmation, ("rulesets",), metadata, today=datetime(2026, 6, 8, tzinfo=UTC).date()
    )

    if message is not None:
        assert message in rendered
    else:
        assert "Keep affected work pending" not in rendered


@pytest.mark.parametrize("pagination", ["complete", "partial"])
@pytest.mark.parametrize(
    ("owner_value", "complete_conflict", "partial_conflict"),
    [
        ([{"name": "Build", "enforcement": "active"}], True, True),
        ([{"name": "Build", "enforcement": "disabled", "bypass_actors_count": 0}], False, False),
        (["Build", "Independent observation"], True, False),
        ([], True, True),
    ],
)
def test_partial_ruleset_confirmation_compares_known_fields_only(
    pagination: str, owner_value: Any, complete_conflict: bool, partial_conflict: bool
) -> None:
    """A partial result can still establish a contradiction from known evidence."""
    conflict = complete_conflict if pagination == "complete" else partial_conflict
    values, partial_fields, diagnostics = sync_candidates.ruleset_summaries(
        ({"id": 1, "name": "Build", "enforcement": "disabled"},)
    )
    assert partial_fields == ("rulesets[].bypass_actors",)
    metadata = sync_candidates.GitHubMetadata(
        requested=True,
        observations=(
            sync_candidates.GitHubObservation(
                setting="rulesets",
                value=values,
                observed=True,
                basis="rest",
                source="repository rulesets",
                observed_at="2026-06-07T10:00:00Z",
                pagination=pagination,
                partial=True,
                partial_fields=partial_fields,
                diagnostics=diagnostics,
            ),
        ),
    )
    confirmation = {
        "setting": "rulesets",
        "value": owner_value,
        "actor": "maintainer",
        "source": "manual observation",
        "confirmed_on": "2026-06-07",
    }

    rendered = sync_candidates.format_owner_confirmation(
        confirmation, ("rulesets",), metadata, today=datetime(2026, 6, 8, tzinfo=UTC).date()
    )

    assert ("Observations differ" in rendered) is conflict
    assert ("Keep affected work pending" in rendered) is conflict
    observation_text = sync_candidates.format_manual_github_observation(metadata, "rulesets")
    if pagination == "complete":
        assert "Unobserved ruleset fields remain unverified." in observation_text
        assert "Unreturned rulesets" not in observation_text
    else:
        assert "Unreturned rulesets and unobserved fields remain unverified." in observation_text


@pytest.mark.parametrize(("observed_count", "cited_count"), [(0, 1), (1, 0)])
def test_truncated_ruleset_list_compares_explicit_zero_bypass_count(
    observed_count: int, cited_count: int
) -> None:
    """Zero bypass actors can disagree with a different observed count from either source."""
    values, _, _ = sync_candidates.ruleset_summaries(
        ({"name": "Build", "enforcement": "active", "bypass_actors": [{}] * observed_count},)
    )
    metadata = sync_candidates.GitHubMetadata(
        requested=True,
        observations=(
            sync_candidates.GitHubObservation(
                setting="rulesets",
                value=values,
                observed=True,
                basis="rest",
                source="repository rulesets",
                observed_at="2026-06-07T10:00:00Z",
                pagination="partial",
                partial=True,
            ),
        ),
    )
    confirmation = {
        "setting": "rulesets",
        "value": [{"name": "Build", "bypass_actors_count": cited_count}],
        "actor": "maintainer",
        "source": "manual observation",
        "confirmed_on": "2026-06-07",
    }
    rendered = sync_candidates.format_owner_confirmation(
        confirmation, ("rulesets",), metadata, today=datetime(2026, 6, 8, tzinfo=UTC).date()
    )
    assert "Observations differ" in rendered


@pytest.mark.parametrize(
    ("owner_value", "error"),
    [
        ([{"name": "Build", "enforcment": "active"}], "unsupported field"),
        ([{"name": "Build", "bypass_actors_count": False}], "invalid bypass_actors_count"),
        ([{"name": "Build", "bypass_actors_count": -1}], "invalid bypass_actors_count"),
        ([{"name": "Build", "id": True}], "invalid id"),
        ([{"name": "Build", "id": 0}], "invalid id"),
        ([{"name": "Build", "target": ""}], "invalid target"),
        ([{"enforcement": "active"}], "requires a nonempty name"),
        ([""], "requires a nonempty name"),
        ([1], "requires names or named objects"),
        ([None], "requires names or named objects"),
        ([["Build"]], "requires names or named objects"),
        (["Build", "Build"], "require distinct IDs"),
        ([{"name": "Build", "id": 1}, {"name": "Release", "id": 1}], "IDs must be unique"),
    ],
)
def test_offline_ruleset_confirmation_rejects_invalid_entries(owner_value: Any, error: str) -> None:
    """Invalid recorded settings are rejected even without provider data."""
    confirmation = {
        "setting": "rulesets",
        "value": owner_value,
        "actor": "maintainer",
        "source": "manual observation",
        "confirmed_on": "2026-06-07",
    }

    with pytest.raises(sync_candidates.CandidateGenerationError, match=error):
        sync_candidates.format_owner_confirmation(
            confirmation,
            ("rulesets",),
            sync_candidates.GitHubMetadata(requested=False),
            today=datetime(2026, 6, 8, tzinfo=UTC).date(),
        )


@pytest.mark.parametrize(
    ("items", "diagnostics", "owner_names", "conflict"),
    [
        ([{"name": "Build"}, {"name": "Release"}], [], ["Build"], False),
        ([{"name": "Build"}], [("pagination", "Fetched the next page")], ["Missing"], True),
        (
            [{"name": "Build"}],
            [
                (
                    "message",
                    (
                        "REST rulesets metadata rejected the GitHub API version header; "
                        "retried the same read-only endpoint without it."
                    ),
                )
            ],
            ["Missing"],
            True,
        ),
        ([{"name": "Build"}, 5], [], ["Missing"], False),
        ([{"name": "Build"}, {"name": "Build"}], [], [], True),
        ([{"name": "Build"}, {}], [], [], True),
        (
            [{"name": "Build", "enforcement": False}],
            [],
            [{"name": "Build", "enforcement": "active"}],
            False,
        ),
        ([{"name": "Build", "id": True}], [], [{"name": "Build", "id": 2}], False),
    ],
)
def test_ruleset_membership_uses_only_supported_observations(
    items: Any, diagnostics: list[tuple[str, str]], owner_names: Any, conflict: bool
) -> None:
    """Missing bypass details do not make a complete named collection incomplete."""
    values, partial_fields, dropped = sync_candidates.ruleset_summaries(tuple(items))
    api = sync_candidates.GitHubObservation(
        setting="rulesets",
        value=values,
        observed=True,
        basis="rest",
        source="repository rulesets",
        observed_at="2026-06-07T10:00:00Z",
        pagination="complete",
        partial=bool(partial_fields),
        partial_fields=partial_fields,
        diagnostics=tuple(diagnostics) + dropped,
    )

    assert sync_candidates.ruleset_confirmation_conflicts(owner_names, api) is conflict


def test_dropped_ruleset_row_keeps_membership_unverified() -> None:
    """A complete page with a discarded row cannot establish absence."""
    observation = sync_candidates.collection_observation_from_items(
        setting="rulesets",
        basis="rest",
        source="rulesets lookup",
        observed_at="2026-06-07T10:00:00Z",
        pagination="complete",
        items=({"name": "Build", "bypass_actors": []}, 5),
    )
    assert ("message", "ruleset item 2 was not an object") in observation.diagnostics
    assert not observation.partial_fields
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))

    shown = sync_candidates.format_manual_github_observation(metadata, "rulesets")

    assert "observed partial" in shown
    assert "Unreturned rulesets and unobserved fields remain unverified." in shown
    assert sync_candidates.ruleset_confirmation_conflicts(["Missing"], observation) is False


@pytest.mark.parametrize(
    ("name", "absent_name_conflicts"),
    (("Build", True), (None, None)),
    ids=("duplicate-name", "missing-name"),
)
def test_complete_ruleset_listing_reports_name_ambiguity_separately(
    name: str | None, absent_name_conflicts: bool | None
) -> None:
    """Complete enumeration can leave returned rulesets incomparable by name."""
    observation = sync_candidates.collection_observation_from_items(
        setting="rulesets",
        basis="rest",
        source="rulesets lookup",
        observed_at="2026-06-07T10:00:00Z",
        pagination="complete",
        items=(
            {"name": "Build", "id": 1, "bypass_actors": []},
            {"name": name, "id": 2, "bypass_actors": []},
        ),
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))

    shown = sync_candidates.format_manual_github_observation(metadata, "rulesets")

    assert "observed complete" in shown
    assert "Some returned rulesets lack a unique name for comparison." in shown
    assert "Unreturned rulesets" not in shown
    assert (
        sync_candidates.ruleset_confirmation_conflicts(["Missing"], observation)
        is absent_name_conflicts
    )
    assert sync_candidates.ruleset_confirmation_conflicts(["Build"], observation) is None
    assert sync_candidates.ruleset_confirmation_conflicts([], observation) is True


@pytest.mark.parametrize(
    ("observed", "pagination", "expected"),
    [
        ((), "complete", True),
        (({"name": "Release", "id": 3},), "complete", True),
        (({"name": "Release", "id": 3}, {"name": "Release", "id": 4}), "complete", True),
        (({"name": "Build", "id": 1, "enforcement": "disabled"},), "complete", None),
        ((), "partial", None),
        (({"id": 3},), "complete", None),
    ],
    ids=(
        "confirmed-empty",
        "complete-absent",
        "duplicate-provider-absent",
        "shared-ambiguous-name",
        "partial-empty",
        "unnameable-provider",
    ),
)
def test_ruleset_presence_conflict_with_repeated_cited_names(
    observed: tuple[object, ...], pagination: str, expected: bool | None
) -> None:
    """Known absence does not require identifying which repeated entry matches."""
    observation = sync_candidates.collection_observation_from_items(
        setting="rulesets",
        basis="rest",
        source="rulesets lookup",
        observed_at="2026-06-07T10:00:00Z",
        pagination=pagination,
        items=observed,
    )
    cited = [{"name": "Build", "id": 1, "enforcement": "active"}, {"name": "Build", "id": 2}]

    assert sync_candidates.ruleset_confirmation_conflicts(cited, observation) is expected


@pytest.mark.parametrize(
    ("identity", "pagination", "expected"),
    [
        ({"id": 7}, "complete", True),
        ({"id": 7}, "partial", True),
        ({}, "complete", None),
        ({"id": True}, "complete", None),
        ({"id": 0}, "complete", None),
        ({"id": -1}, "complete", None),
        ({"id": "7"}, "complete", None),
    ],
    ids=("valid-id", "partial-valid-id", "opaque", "boolean", "zero", "negative", "string"),
)
def test_ruleset_positive_id_disproves_confirmed_empty_without_name(
    identity: object, pagination: str, expected: bool | None
) -> None:
    """A named comparison stays pending when only a ruleset ID is available."""
    observation = sync_candidates.collection_observation_from_items(
        setting="rulesets",
        basis="rest",
        source="rulesets lookup",
        observed_at="2026-06-07T10:00:00Z",
        pagination=pagination,
        items=(identity,),
    )

    assert sync_candidates.ruleset_confirmation_conflicts([], observation) is expected
    assert sync_candidates.ruleset_confirmation_conflicts(["Missing"], observation) is None


@pytest.mark.parametrize(
    ("pagination", "partial"),
    (("complete", True), ("not-applicable", False)),
    ids=("unknown-partial-cause", "unspecified-pagination"),
)
def test_ruleset_listing_without_complete_membership_cannot_prove_absence(
    pagination: str, partial: bool
) -> None:
    """Page completion cannot establish membership when the partial cause is unknown."""
    observation = sync_candidates.GitHubObservation(
        setting="rulesets",
        value=[{"name": "Build"}],
        observed=True,
        basis="rest",
        source="rulesets lookup",
        observed_at="2026-06-07T10:00:00Z",
        pagination=pagination,
        partial=partial,
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))

    assert not sync_candidates.ruleset_listing_complete(observation)
    assert sync_candidates.ruleset_confirmation_conflicts(["Missing"], observation) is False
    assert "Unreturned rulesets" in sync_candidates.format_manual_github_observation(
        metadata, "rulesets"
    )


def test_preflight_requires_a_downstream_remote_for_settings_evidence(tmp_path: Path) -> None:
    """An evidence identity alone cannot establish the adoption target."""
    _init_repo(tmp_path)
    result = _run_generator(
        tmp_path,
        "--preflight",
        "--github-settings-evidence-stdin",
        stdin_text=json.dumps(
            {"host": "github.com", "repository": "example/project", "settings": {}}
        ),
    )

    assert result.returncode == 1
    assert "requires an identified GitHub target" in result.stderr
    assert "Check the downstream Git remote" in result.stderr
    assert not (tmp_path / "_TODO-repo-init.md").exists()


@pytest.mark.parametrize(
    ("extension", "error"),
    [
        ({"diagnostics": ["runner incomplete"]}, "diagnostics must be a string"),
        ({"diagnostics": None}, "diagnostics must be a string"),
        ({"check_extra": {"finished_at": "2026-06-04T10:03:00Z"}}, "unsupported check field"),
        ({"diagnostics": "Owner checked the original run."}, None),
    ],
)
def test_completed_check_evidence_validates_optional_diagnostics(
    extension: dict[str, Any], error: str | None
) -> None:
    """A supplied diagnostic is preserved or explicitly rejected."""
    revision = "a" * 40
    evidence = {
        "source": "Actions run 112",
        "revision": revision,
        "pagination": "complete",
        "observed_on": "2026-06-04",
        "workflows_complete": True,
        "checks": [
            {
                "name": "Observed completed context",
                "head_sha": revision,
                "status": "completed",
                "conclusion": "success",
                "started_at": "2026-06-04T10:00:00Z",
                "completed_at": "2026-06-04T10:03:00Z",
                **extension.get("check_extra", {}),
            },
        ],
    }
    if "diagnostics" in extension:
        evidence["diagnostics"] = extension["diagnostics"]

    now = datetime(2026, 6, 5, tzinfo=UTC)
    if error is not None:
        with pytest.raises(sync_candidates.CandidateGenerationError, match=error):
            sync_candidates.format_supplied_completed_checks(evidence, now)
    else:
        assert (
            "Owner checked the original run."
            in sync_candidates.format_supplied_completed_checks(evidence, now)
        )


@pytest.mark.parametrize(
    "confirmed_on",
    ["2026-06-03", "2026-06-04", "2026-06-05"],
)
def test_owner_confirmation_requires_actual_state_and_preserves_conflict(
    confirmed_on: str,
) -> None:
    """Owner evidence and a contradictory API observation remain separately visible."""
    observation = sync_candidates.GitHubObservation(
        setting="discussions",
        value=False,
        observed=True,
        basis="rest",
        source="repository metadata",
        observed_at="2026-06-04T23:30:00Z",
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))
    record = {
        "setting": "discussions",
        "actor": "Maintainer",
        "value": True,
        "source": "Checked the Discussions tab",
        "confirmed_on": confirmed_on,
    }

    result = sync_candidates.format_owner_confirmation(
        record, ("discussions",), metadata, today=date(2026, 6, 5)
    )

    assert "Owner confirmation for Discussions: `true`" in result
    assert f"date `{confirmed_on}`" in result
    assert "Observations differ. Keep affected work pending until reconciled." in result
    with pytest.raises(sync_candidates.CandidateGenerationError, match="actual state value"):
        sync_candidates.format_owner_confirmation(
            {**record, "value": "Plan to enable"},
            ("discussions",),
            metadata,
            today=date(2026, 6, 5),
        )


@pytest.mark.parametrize(
    ("setting", "value"), [("labels", "Plan to add triage"), ("default_branch", True)]
)
def test_owner_confirmation_rejects_values_without_the_setting_shape(
    setting: str, value: Any
) -> None:
    """An intent or unrelated value cannot be rendered as host confirmation."""
    record = {
        "setting": setting,
        "value": value,
        "actor": "Maintainer",
        "confirmed_on": "2026-06-06",
        "source": "Manual settings review",
    }
    with pytest.raises(sync_candidates.CandidateGenerationError, match="actual state value"):
        sync_candidates.format_owner_confirmation(
            record,
            (setting,),
            sync_candidates.GitHubMetadata(requested=False),
            today=date(2026, 6, 6),
        )


@pytest.mark.parametrize(
    ("api_labels", "owner_labels", "pagination", "partial", "conflicting"),
    [
        (["triage"], [], "partial", False, True),
        (["triage"], [], "complete", True, True),
        ([], ["triage"], "partial", False, False),
        (["triage"], ["triage", "support"], "partial", False, False),
        ([], ["triage"], "complete", False, True),
    ],
)
def test_partial_label_confirmation_reports_only_proven_conflicts(
    api_labels: list[str],
    owner_labels: list[str],
    pagination: str,
    partial: bool,
    conflicting: bool,
) -> None:
    """A returned label proves presence even if an omitted label proves nothing."""
    observation = sync_candidates.GitHubObservation(
        setting="labels",
        value=api_labels,
        observed=True,
        basis="rest",
        source="repository labels",
        observed_at="2026-06-04T23:30:00Z",
        pagination=pagination,
        partial=partial,
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))
    result = sync_candidates.format_owner_confirmation(
        {
            "setting": "labels",
            "actor": "Maintainer",
            "value": owner_labels,
            "source": "Checked the repository's labels",
            "confirmed_on": "2026-06-04",
        },
        ("labels",),
        metadata,
        today=date(2026, 6, 5),
    )

    assert ("Keep affected work pending until reconciled." in result) is conflicting


@pytest.mark.parametrize(("owner_value", "conflicting"), [(True, False), (False, True)])
def test_branch_protection_confirmation_compares_the_shared_enabled_value(
    owner_value: bool, conflicting: bool
) -> None:
    """An API settings summary can agree with scalar owner confirmation."""
    observation = sync_candidates.GitHubObservation(
        setting="branch_protection",
        value={"enabled": True, "required_checks": True},
        observed=True,
        basis="rest",
        source="branch protection API",
        observed_at="2026-06-06T10:00:00Z",
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))
    record = {
        "setting": "branch_protection",
        "actor": "Maintainer",
        "value": owner_value,
        "source": "Checked the branch protection setting",
        "confirmed_on": "2026-06-06",
    }

    result = sync_candidates.format_owner_confirmation(
        record, ("rulesets", "branch_protection"), metadata, today=date(2026, 6, 6)
    )

    assert ("Keep affected work pending until reconciled." in result) is conflicting


@pytest.mark.parametrize(
    ("origin", "api_host", "inferred_repository"),
    [
        ("https://dev.azure.com/example/project/_git/repo", "dev.azure.com", "example/project"),
        (
            "https://example.visualstudio.com/project/_git/repo",
            "example.visualstudio.com",
            "project/_git",
        ),
        ("git@ssh.dev.azure.com:v3/example/project/repo", "ssh.dev.azure.com", "v3/example"),
    ],
)
def test_preflight_rejects_github_evidence_for_identified_azure_origin(
    tmp_path: Path, origin: str, api_host: str, inferred_repository: str
) -> None:
    """An optional API base leaves a positively identified Azure origin non-GitHub."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", origin)
    evidence = {
        "host": api_host,
        "repository": inferred_repository,
        "settings": {"labels": {"owner": "Maintainer"}},
    }

    result = _run_generator(
        tmp_path,
        "--preflight",
        "--github-api-base",
        f"https://{api_host}/api/v3",
        "--github-settings-evidence-stdin",
        stdin_text=json.dumps(evidence),
    )

    assert result.returncode != 0
    assert "GitHub settings evidence requires an identified GitHub target." in result.stderr
    assert "Check the downstream Git remote" in result.stderr
    assert not (tmp_path / "_TODO-repo-init.md").exists()


def test_preflight_omits_github_setting_fields_for_azure_with_github_template_remote(
    tmp_path: Path,
) -> None:
    """A template upstream does not make an Azure adoption a GitHub adoption."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://dev.azure.com/example/project/_git/repo")
    _git(tmp_path, "remote", "add", "template", SOURCE_REPO)

    result = _run_generator(tmp_path, "--preflight")

    assert result.returncode == 0, result.stderr
    starter = result.stdout.split("## `_TODO-repo-init.md` Starter\n", 1)[1]
    assert "## Manual GitHub Settings" in starter
    assert "**Remote state verified:**" not in starter


@pytest.mark.parametrize(
    ("remotes", "is_azure"),
    [
        ((), False),
        ((("origin", "git@enterprise.example:owner/project.git"),), False),
        ((("origin", "https://dev.azure.com.example/owner/_git/project"),), False),
        ((("origin", "https://dev.azure.com/owner/project"),), False),
        (
            (
                ("a-mirror", "https://dev.azure.com/example/project/_git/repo"),
                ("b-mirror", "https://enterprise.example/owner/project.git"),
            ),
            False,
        ),
        ((("origin", "git@ssh.dev.azure.com:v3/example/project/repo"),), True),
        ((("origin", "https://example.visualstudio.com/project/_git/repo"),), True),
        ((("origin", "https://dev.azure.com/example/_git/repo"),), True),
    ],
)
def test_preflight_distinguishes_unknown_and_identified_azure_targets(
    tmp_path: Path, remotes: tuple[tuple[str, str], ...], is_azure: bool
) -> None:
    """An identified Azure target marks retained GitHub tasks as inapplicable."""
    _init_repo(tmp_path)
    for name, url in remotes:
        _git(tmp_path, "remote", "add", name, url)
    _git(tmp_path, "remote", "add", "template", SOURCE_REPO)

    result = _run_generator(tmp_path, "--preflight")

    assert result.returncode == 0, result.stderr
    starter = result.stdout.split("## `_TODO-repo-init.md` Starter\n", 1)[1]
    settings = starter.split("## Manual GitHub Settings\n", 1)[1].split(
        "## Maintainer Policy Decisions\n", 1
    )[0]
    assert "**Remote state verified:**" not in settings
    assert ("identified Azure Repos target" in settings) is is_azure
    assert ("Keep the legacy checklist entries for reference" in settings) is is_azure
    assert ("from the downstream Git remote." in settings) is not is_azure
    tasks = [line for line in settings.splitlines() if line.startswith("- [ ] ")]
    assert len(tasks) == 5
    assert "Private vulnerability reporting" in tasks[0]
    assert "GitHub Discussions" in tasks[1]
    assert "Labels decision" in tasks[2]
    assert "Default branch" in tasks[3]
    assert "Repository ruleset or branch-protection" in tasks[4]
    assert not (tmp_path / "_TODO-repo-init.md").exists()


def test_checklist_observation_renders_every_returned_label() -> None:
    """The task shows a late triage label without expanding compact ledger output."""
    labels = [*(f"fixture-{index}" for index in range(9)), "triage"]
    observation = sync_candidates.GitHubObservation(
        setting="labels",
        value=labels,
        observed=True,
        basis="rest",
        source="labels lookup",
        observed_at="2026-06-03T01:02:03Z",
        pagination="complete",
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))

    result = sync_candidates.format_manual_github_observation(metadata, "labels")

    assert all(f"`{label}`" in result for label in labels)
    assert "more" not in result
    compact = sync_candidates.format_github_observation_value(observation)
    assert "2 more" in compact
    assert "`triage`" not in compact


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        (
            "branch_protection",
            {"enabled": True, "requirements": "policy detail " * 25, "tail": "<end>"},
        ),
        ("rulesets", [{"name": "normal"}, {"name": "long " * 43, "tail": "final"}]),
    ],
)
def test_checklist_uses_reversible_complete_structured_observations(
    setting: str, value: dict[str, object] | list[dict[str, object]]
) -> None:
    """Long policy observations retain their members, order and value types."""
    observation = sync_candidates.GitHubObservation(
        setting=setting,
        value=value,
        observed=True,
        basis="rest",
        source="policy lookup",
        observed_at="2026-06-03T01:02:03Z",
        pagination="complete",
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))

    result = sync_candidates.format_manual_github_observation(metadata, setting)

    assert json.loads(result.split("`", 2)[1]) == value
    assert "<end>" not in result
    assert "..." in sync_candidates.format_github_observation_value(observation)


def test_checklist_literal_marks_external_escapes_and_empty_strings() -> None:
    """Code spans distinguish otherwise identical displays and preserve literal meaning."""
    raw = "first\nsecond"
    json_spelling = json.dumps(raw)
    escaped = sync_candidates.checklist_literal(raw)
    printable = sync_candidates.checklist_literal(json_spelling)

    assert escaped == f"{printable} (JSON-escaped literal)"
    assert json.loads(escaped.split("`")[1]) == raw
    assert sync_candidates.checklist_literal("") == '`""` (JSON-escaped literal)'


@pytest.mark.parametrize(
    ("field", "setting", "record"),
    [
        ("confirmed_on", "discussions", "owner_confirmation"),
        ("confirmed_on", "discussions", "action_completion"),
        ("checked_on", "discussions", "documentation_check"),
        ("observed_on", "branch_protection", "completed_checks"),
    ],
)
def test_preflight_rejects_future_dates_for_supplied_evidence(
    tmp_path: Path, field: str, setting: str, record: str
) -> None:
    """A future calendar date cannot confirm a setting, check, or completed action."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    future = (datetime.now(UTC).date() + timedelta(days=2)).isoformat()
    records: dict[str, dict[str, object]] = {
        "owner_confirmation": {
            "setting": setting,
            "value": False,
            "source": "Owner's note",
            "actor": "Owner",
        },
        "action_completion": {
            "action": "Disabled Discussions",
            "source": "Owner's note",
            "actor": "Owner",
        },
        "documentation_check": {"url": "https://docs.github.com/en/discussions"},
        "completed_checks": {"source": "Owner's note", "revision": "a" * 40},
    }
    supplied = {
        "host": "github.com",
        "repository": "example/project",
        "settings": {setting: {record: {**records[record], field: future}}},
    }
    result = _run_generator(
        tmp_path, "--preflight", "--github-settings-evidence-stdin", stdin_text=json.dumps(supplied)
    )

    assert result.returncode != 0
    assert f"{field} cannot be a future UTC date" in result.stderr
    assert not (tmp_path / "_TODO-repo-init.md").exists()


@pytest.mark.parametrize(
    ("completed_at", "valid"),
    [
        ("2026-06-04T01:00:00+02:00", True),
        ("2026-06-04T02:00:00+02:00", True),
        ("2026-06-04T02:01:00+02:00", False),
        ("2026-06-04T00:01:00Z", False),
        ("2026-06-04T00:00:00", False),
    ],
)
def test_completed_check_time_cannot_exceed_current_instant(completed_at: str, valid: bool) -> None:
    """Even an otherwise complete run that finishes later today stays pending."""
    now = datetime(2026, 6, 4, 0, 0, tzinfo=UTC)
    revision = "e" * 40
    evidence = {
        "source": "Actions run 112",
        "revision": revision,
        "pagination": "complete",
        "observed_on": "2026-06-04",
        "workflows_complete": True,
        "checks": [
            {
                "name": "Observed completed context",
                "head_sha": revision,
                "status": "completed",
                "conclusion": "success",
                "started_at": "2026-06-03T22:59:00Z",
                "completed_at": completed_at,
            }
        ],
    }

    rendered = sync_candidates.format_supplied_completed_checks(evidence, now)

    assert ("Observed completed context" in rendered) is valid
    assert ("Keep required checks pending" in rendered) is not valid


def test_partial_github_collection_keeps_absence_unverified() -> None:
    """Incomplete pagination must not turn an empty page into an empty collection."""
    observation = sync_candidates.GitHubObservation(
        setting="labels",
        value=[],
        observed=True,
        basis="rest",
        source="labels lookup",
        observed_at="2026-06-03T01:02:03Z",
        pagination="partial",
        partial=False,
        diagnostics=(("message", "Did not finish collecting pages."),),
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))

    result = sync_candidates.format_manual_github_observation(metadata, "labels")

    assert "no items returned by this partial observation" in result
    assert "observed partial" in result
    assert "Labels missing from this partial result remain unverified." in result
    assert "`Did not finish collecting pages.`" in result
    assert "`2026-06-03T01:02:03Z`" in result
    assert "observed empty list" not in result


def test_preflight_full_state_lists_entries_hidden_by_default(tmp_path: Path) -> None:
    """Default raw state output is bounded; full-state output lists every entry."""
    _init_repo(tmp_path)
    for index in range(12):
        _write_text(tmp_path, f"notes/file-{index:02}.md", "untracked\n")

    bounded = _run_generator(tmp_path, "--preflight")
    full = _run_generator(tmp_path, "--preflight", "--full-state")

    assert bounded.returncode == 0, bounded.stderr
    assert full.returncode == 0, full.stderr
    assert "Remainder:" in bounded.stdout
    assert "`notes/file-11.md`" not in bounded.stdout
    assert "`notes/file-11.md`" in full.stdout
    assert "Remainder:" not in full.stdout


def test_questionnaire_alias_with_marker_reports_protected_questions(
    tmp_path: Path,
) -> None:
    """`--questionnaire` aliases preflight and reuses protected ledger decisions."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/project.git")
    _write_text(tmp_path, ".github/copilot-instructions.md", "instructions\n")
    _write_text(tmp_path, "_TODO-repo-init.md", "- [ ] Existing adoption note\n")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["agent-instructions", "baseline"], last_reviewed_template_commit=None),
    )

    result = _run_generator(tmp_path, "--questionnaire")

    assert result.returncode == 0, result.stderr
    assert "Repository owner/name: `example/project`" in result.stdout
    assert (
        "Marker: `.template-sync/marker.yml` (found; included modules: "
        "`agent-instructions`, `baseline`;"
    ) in result.stdout
    assert "First-adoption checklist: `_TODO-repo-init.md` (found)" in result.stdout
    assert "Agent instruction files: `.github/copilot-instructions.md`" in result.stdout
    assert (
        "Does the maintainer authorize the selected action for "
        "`.github/copilot-instructions.md`?"
    ) in result.stdout
    assert (
        "| .github/copilot-instructions.md | all: agent-instructions | "
        "needs maintainer decision | Protected retained path requires explicit owner "
        "authorization."
    ) in result.stdout


def test_preflight_rejects_write_flags(tmp_path: Path) -> None:
    """Preflight remains read-only even though ledger mode can write snapshots."""
    _init_repo(tmp_path)

    result = _run_generator(tmp_path, "--preflight", "--write-ledger", "ledger.md")

    assert result.returncode == 1
    assert "--write-ledger cannot be used with --preflight." in result.stderr


def test_full_state_requires_preflight(tmp_path: Path) -> None:
    """The raw full-state switch belongs to the preflight report only."""
    _init_repo(tmp_path)

    result = _run_generator(tmp_path, "--ledger-only", "--full-state")

    assert result.returncode == 1
    assert "--full-state can only be used with --preflight." in result.stderr


def test_github_metadata_not_requested_skips_provider(tmp_path: Path) -> None:
    """GitHub-only metadata lookup is not attempted without explicit opt-in."""
    calls: list[list[str]] = []

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="{}", stderr="")

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=False,
        command_runner=runner,
    )

    assert calls == []
    assert metadata.requested is False
    assert metadata.available is False
    assert metadata.source == "not requested"


def test_github_metadata_provider_reports_visible_values(tmp_path: Path) -> None:
    """The optional GitHub metadata provider can be mocked without network access."""
    calls: list[list[str]] = []

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if command == ["gh", "api", "/repos/example/project"]:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    {
                        "full_name": "example/project",
                        "visibility": "public",
                        "default_branch": "main",
                        "has_discussions": True,
                        "security_and_analysis": {
                            "secret_scanning": {"status": "enabled"},
                        },
                    }
                ),
                stderr="",
            )
        if command == [
            "gh",
            "api",
            "--paginate",
            "--slurp",
            "/repos/example/project/labels?per_page=100",
        ]:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps([[{"name": "triage"}, {"name": "bug"}]]),
                stderr="",
            )
        if command == [
            "gh",
            "api",
            "--paginate",
            "--slurp",
            "/repos/example/project/rulesets?per_page=100",
        ]:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    [
                        [
                            {
                                "id": 1,
                                "name": "default",
                                "target": "branch",
                                "enforcement": "active",
                                "bypass_actors": [],
                            }
                        ]
                    ]
                ),
                stderr="",
            )
        if command == ["gh", "api", "/repos/example/project/branches/main/protection"]:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    {
                        "required_status_checks": {"contexts": []},
                        "enforce_admins": {"enabled": True},
                    }
                ),
                stderr="",
            )
        if command == ["gh", "api", "/repos/example/project/private-vulnerability-reporting"]:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps({"enabled": False}),
                stderr="",
            )
        raise AssertionError(f"Unexpected command: {command}")

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        clock=_fixed_clock,
    )

    assert not any(command[:3] == ["gh", "label", "list"] for command in calls)
    assert metadata.requested is True
    assert metadata.available is True
    assert metadata.repository == "example/project"
    assert metadata.visibility == "public"
    assert metadata.default_branch == "main"
    assert metadata.discussions_enabled == "enabled"
    assert metadata.labels == ("bug", "triage")
    assert metadata.repository_source == "gh"
    assert metadata.visibility_source == "gh"
    assert metadata.default_branch_source == "gh"
    assert metadata.discussions_source == "gh"
    assert metadata.labels_source == "gh"
    assert _observation(metadata, "private_vulnerability_reporting").value is False
    assert _observation(metadata, "rulesets").pagination == "complete"
    assert _observation(metadata, "repository").observed_at == "2026-06-29T12:34:56Z"


def test_github_metadata_rest_fallback_reports_public_values_after_missing_gh(
    tmp_path: Path,
) -> None:
    """Missing gh is not a dead end for public-safe REST metadata."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", command[0])

    rest_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "full_name": "example/project",
                "visibility": "public",
                "default_branch": "main",
                "has_discussions": False,
                "security_and_analysis": {"secret_scanning": {"status": "disabled"}},
            },
            [{"name": "triage"}, {"name": "bug"}],
            rulesets_payload=[],
            private_vulnerability_payload={"enabled": False},
        )
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    assert metadata.requested is True
    assert metadata.available is True
    assert metadata.source == "rest"
    assert metadata.repository == "example/project"
    assert metadata.visibility == "public"
    assert metadata.default_branch == "main"
    assert metadata.discussions_enabled == "disabled"
    assert metadata.labels == ("bug", "triage")
    assert _observation(metadata, "discussions").value is False
    assert _observation(metadata, "private_vulnerability_reporting").value is False
    assert _observation(metadata, "rulesets").value == []
    assert _observation(metadata, "rulesets").pagination == "complete"
    assert metadata.repository_source == "rest"
    assert metadata.visibility_source == "rest"
    assert metadata.default_branch_source == "rest"
    assert metadata.discussions_source == "rest"
    assert metadata.labels_source == "rest"
    assert metadata.error is not None
    assert "gh unavailable: FileNotFoundError: No such file or directory" in metadata.error

    assert [request.method for request in rest_client.requests] == ["GET"] * 5
    assert rest_client.requests[0].url == "https://api.github.com/repos/example/project"
    assert (
        rest_client.requests[1].url
        == "https://api.github.com/repos/example/project/labels?per_page=100&page=1"
    )
    assert (
        rest_client.requests[2].url
        == "https://api.github.com/repos/example/project/rulesets?per_page=100&page=1"
    )
    assert (
        rest_client.requests[3].url
        == "https://api.github.com/repos/example/project/branches/main/protection"
    )
    assert (
        rest_client.requests[4].url
        == "https://api.github.com/repos/example/project/private-vulnerability-reporting"
    )
    headers = dict(rest_client.requests[0].headers)
    assert headers["Accept"] == "application/vnd.github+json"
    assert headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert headers["User-Agent"] == "copilot-repo-template-preflight/1.0"
    assert "Authorization" not in headers
    assert "example" not in headers["User-Agent"]
    assert rest_client.requests[0].timeout == sync_candidates.GITHUB_REST_TIMEOUT_SECONDS

    rendered = sync_candidates.format_github_metadata(metadata)
    assert "Repository owner/name | `example/project` | observed complete (`rest`)" in rendered
    assert "Default branch | `main` | observed complete (`rest`)" in rendered
    assert "Labels | `bug`, `triage` | observed complete (`rest`)" in rendered
    assert "Repository rulesets | observed empty list | observed complete (`rest`)" in rendered
    assert "Private vulnerability reporting | `false` (disabled, observed)" in rendered


def test_github_metadata_rest_fallback_handles_unauthenticated_gh(
    tmp_path: Path,
) -> None:
    """Unauthenticated gh falls through to public REST reads."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh auth required\n")

    rest_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "full_name": "example/project",
                "private": False,
                "default_branch": "trunk",
                "has_discussions": True,
            },
            [],
        )
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    assert metadata.available is True
    assert metadata.source == "rest"
    assert metadata.visibility == "public"
    assert metadata.default_branch == "trunk"
    assert metadata.discussions_enabled == "enabled"
    assert metadata.labels == ()
    assert metadata.labels_source == "rest"
    assert metadata.error is not None
    assert "gh auth required" in metadata.error
    # An auth failure must not be relabeled as gh being missing/broken: the
    # self-describing "gh ... unavailable" message is kept verbatim, not double
    # prefixed with "gh unavailable:".
    assert "gh unavailable: gh repo metadata" not in metadata.error


def test_github_metadata_rest_fallback_handles_malformed_gh_json(tmp_path: Path) -> None:
    """Malformed gh JSON is unusable, so public REST fallback is attempted."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, stdout="{", stderr="")

    rest_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "full_name": "example/project",
                "visibility": "public",
                "default_branch": "main",
                "has_discussions": True,
            },
            [],
        )
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    assert metadata.available is True
    assert metadata.source == "rest"
    assert metadata.error is not None
    assert "gh repo metadata returned malformed JSON" in metadata.error


@pytest.mark.parametrize(
    ("status_code", "message", "expected_basis"),
    [
        (401, "Requires authentication", "auth-required"),
        (403, "Resource not accessible by integration", "permission-required"),
        (403, "API rate limit exceeded for 203.0.113.10", "rate-limited"),
    ],
)
def test_github_metadata_rest_auth_permission_and_rate_limit_are_not_version_retries(
    tmp_path: Path,
    status_code: int,
    message: str,
    expected_basis: str,
) -> None:
    """Auth, permission, and rate-limit responses remain distinguishable failures."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient([_rest_result(status_code, {"message": message})])

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
    )

    assert metadata.available is False
    # The compatibility ``source`` summary must stay in the legacy vocabulary
    # ("not requested" / "manual" / "gh" / "rest") and not leak a per-observation
    # basis token such as "auth-required" or "rate-limited".
    assert metadata.source == "manual"
    assert _observation(metadata, "repository").basis == expected_basis
    assert metadata.error is not None
    assert f"HTTP {status_code}: {message}" in metadata.error
    assert len(rest_client.requests) == 1
    assert "X-GitHub-Api-Version" in dict(rest_client.requests[0].headers)


def test_github_metadata_rest_timeout_degrades_to_manual_review(tmp_path: Path) -> None:
    """Transport failures are reported as unavailable metadata, not fatal errors."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient([_rest_result(None, error="TimeoutError: timed out")])

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
    )

    assert metadata.available is False
    assert metadata.error is not None
    assert "REST repo metadata unavailable: TimeoutError: timed out" in metadata.error


def test_github_metadata_rest_malformed_json_degrades_to_manual_review(
    tmp_path: Path,
) -> None:
    """Malformed REST JSON is reported without aborting the preflight."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient([_rest_result(200, "{")])

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
    )

    assert metadata.available is False
    assert metadata.error is not None
    assert "REST repo metadata returned malformed JSON" in metadata.error


def test_github_metadata_rest_unexpected_payload_types_are_reported(
    tmp_path: Path,
) -> None:
    """Unexpected REST payload shapes become diagnostics instead of crashes."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    repo_payload_client = FakeRestClient([_rest_result(200, [])])
    repo_payload_metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=repo_payload_client,
    )

    assert repo_payload_metadata.available is False
    assert repo_payload_metadata.error is not None
    assert "REST repo metadata returned a non-object JSON payload" in repo_payload_metadata.error

    labels_payload_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "full_name": "example/project",
                "visibility": "public",
                "default_branch": "main",
                "has_discussions": True,
            },
            {"name": "not-a-list"},
        )
    )
    labels_payload_metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=labels_payload_client,
    )

    assert labels_payload_metadata.available is True
    assert labels_payload_metadata.labels_source == "manual"
    assert labels_payload_metadata.error is not None
    assert "REST labels metadata returned a non-list JSON payload" in labels_payload_metadata.error
    assert _observation(labels_payload_metadata, "labels").value is None
    assert _observation(labels_payload_metadata, "labels").basis == "malformed-response"


def test_github_metadata_rest_uses_ghes_api_base_override(tmp_path: Path) -> None:
    """An explicit API base allows GHES remotes without assuming github.com."""
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", "https://github.company.com/octo/widget.git")

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "full_name": "octo/widget",
                "visibility": "internal",
                "default_branch": "main",
                "has_discussions": False,
            },
            [],
        )
    )

    discovery = sync_candidates.discover_repository_state(
        repo_root=tmp_path,
        marker_path=tmp_path / ".template-sync" / "marker.yml",
        todo_path=tmp_path / "_TODO-repo-init.md",
        include_github_metadata=True,
        github_api_base="https://github.company.com/api/v3",
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    assert discovery.owner_name == "octo/widget"
    assert discovery.github_metadata.available is True
    assert discovery.github_metadata.source == "rest"
    assert rest_client.requests[0].url == "https://github.company.com/api/v3/repos/octo/widget"


def test_github_metadata_gh_targets_ghes_host_via_hostname(tmp_path: Path) -> None:
    """A non-default API base routes authenticated gh reads to that host via --hostname."""
    commands: list[list[str]] = []

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if command[-1] == "/repos/octo/widget":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    {
                        "full_name": "octo/widget",
                        "visibility": "internal",
                        "default_branch": "main",
                        "has_discussions": True,
                    }
                ),
                stderr="",
            )
        if "--paginate" in command:
            return subprocess.CompletedProcess(command, 0, stdout="[]", stderr="")
        return subprocess.CompletedProcess(
            command, 0, stdout=json.dumps({"enabled": False}), stderr=""
        )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "octo/widget",
        include_metadata=True,
        command_runner=runner,
        github_api_base="https://github.company.com/api/v3",
        clock=_fixed_clock,
    )

    assert metadata.available is True
    # gh was attempted first (not skipped) and observed the GHES repo.
    assert metadata.source == "gh"
    assert metadata.repository == "octo/widget"
    # Every gh api call targets the GHES host instead of assuming github.com.
    gh_calls = [command for command in commands if command[:2] == ["gh", "api"]]
    assert gh_calls
    assert all("--hostname" in command for command in gh_calls)
    assert all("github.company.com" in command for command in gh_calls)


def test_github_metadata_rest_retries_ghes_version_header_rejection(
    tmp_path: Path,
) -> None:
    """GHES version-header incompatibility gets one read-only retry without the header."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        [
            _rest_result(400, {"message": "X-GitHub-Api-Version is not supported"}),
            _rest_result(
                200,
                {
                    "full_name": "example/project",
                    "visibility": "public",
                    "default_branch": "main",
                    "has_discussions": True,
                },
            ),
            _rest_result(200, []),
            _rest_result(200, []),
            _rest_result(
                200,
                {
                    "required_status_checks": {"contexts": []},
                    "enforce_admins": {"enabled": True},
                },
            ),
            _rest_result(200, {"enabled": False}),
        ]
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    assert metadata.available is True
    assert metadata.source == "rest"
    assert metadata.error is not None
    assert "rejected the GitHub API version header" in metadata.error
    # read_github_rest_json already prefixes the label, so the caller must not
    # add it again and produce "REST repo metadata: REST repo metadata ...".
    assert "REST repo metadata: REST repo metadata" not in metadata.error
    assert rest_client.requests[0].url == rest_client.requests[1].url
    assert "X-GitHub-Api-Version" in dict(rest_client.requests[0].headers)
    assert "X-GitHub-Api-Version" not in dict(rest_client.requests[1].headers)
    assert rest_client.requests[0].method == "GET"
    assert rest_client.requests[1].method == "GET"


def test_github_metadata_rest_repository_source_is_manual_without_full_name(
    tmp_path: Path,
) -> None:
    """When REST omits full_name, the repository is locally inferred and labeled manual."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "visibility": "public",
                "default_branch": "main",
                "has_discussions": True,
            },
            [],
        )
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    assert metadata.available is True
    assert metadata.source == "rest"
    # full_name was absent, so the GitHub metadata value stays unobserved/null
    # instead of treating the locally inferred owner/name as a remote observation.
    assert metadata.repository is None
    assert metadata.repository_source == "manual"
    assert _observation(metadata, "repository").value is None
    assert _observation(metadata, "repository").basis == "manual-review"
    # Fields that were present in the REST payload remain sourced from rest.
    assert metadata.visibility == "public"
    assert metadata.visibility_source == "rest"
    assert metadata.default_branch_source == "rest"


def test_github_metadata_rest_failed_version_header_retry_is_unavailable(
    tmp_path: Path,
) -> None:
    """If the GHES version-header retry also fails, metadata stays unavailable."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        [
            _rest_result(400, {"message": "Unsupported API version header"}),
            _rest_result(404, {"message": "Not Found"}),
        ]
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
    )

    assert metadata.available is False
    assert metadata.error is not None
    assert "retried the same read-only endpoint without it" in metadata.error
    assert "Retry failed: HTTP 404: Not Found" in metadata.error
    assert len(rest_client.requests) == 2


@pytest.mark.parametrize(
    ("membership_complete", "expected_caution"),
    (
        (True, "Unobserved ruleset fields remain unverified."),
        (False, "Unreturned rulesets and unobserved fields remain unverified."),
    ),
    ids=("normal-pages", "dropped-row"),
)
def test_github_metadata_rest_paginates_collections_and_marks_rulesets_partial(
    tmp_path: Path, membership_complete: bool, expected_caution: str
) -> None:
    """REST collection pagination follows Link evidence and marks partial objects."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    last_ruleset_page: list[object] = [
        {"id": 2, "name": "protect-release", "enforcement": "active"}
    ]
    if not membership_complete:
        last_ruleset_page.append(5)
    rest_client = FakeRestClient(
        [
            _rest_result(
                200,
                {
                    "full_name": "example/project",
                    "visibility": "public",
                    "default_branch": "main",
                    "has_discussions": True,
                },
            ),
            _rest_result(
                200,
                [{"name": "bug"}],
                headers=(
                    (
                        "Link",
                        '<https://api.github.com/repositories/1/labels?page=2>; rel="next"',
                    ),
                ),
            ),
            _rest_result(200, [{"name": "triage"}]),
            _rest_result(
                200,
                [
                    {
                        "id": 1,
                        "name": "protect-main",
                        "target": "branch",
                        "enforcement": "active",
                    }
                ],
                headers=(
                    ("Link", '<https://api.github.com/repositories/1/rulesets?page=2>; rel="next"'),
                ),
            ),
            _rest_result(200, last_ruleset_page),
            _rest_result(200, {"required_status_checks": {"contexts": []}}),
            _rest_result(200, {"enabled": False}),
        ]
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    labels = _observation(metadata, "labels")
    rulesets = _observation(metadata, "rulesets")

    assert metadata.labels == ("bug", "triage")
    assert labels.pagination == "complete"
    assert rest_client.requests[1].url.endswith("/labels?per_page=100&page=1")
    assert rest_client.requests[2].url.endswith("/labels?per_page=100&page=2")
    assert rulesets.partial is True
    assert rulesets.partial_fields == ("rulesets[].bypass_actors",)

    assert rulesets.pagination == "complete"
    assert rest_client.requests[4].url.endswith("/rulesets?per_page=100&page=2")
    assert sync_candidates.ruleset_listing_complete(rulesets) is membership_complete
    assert (
        sync_candidates.ruleset_confirmation_conflicts(["not-returned"], rulesets)
        is membership_complete
    )
    assert sync_candidates.ruleset_confirmation_conflicts(["protect-release"], rulesets) is False
    assert expected_caution in sync_candidates.format_manual_github_observation(
        metadata, "rulesets"
    )


def test_github_metadata_rest_marks_collection_partial_after_late_page_failure(
    tmp_path: Path,
) -> None:
    """A later page failure keeps earlier collection items but marks the result partial."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        [
            _rest_result(
                200,
                {
                    "full_name": "example/project",
                    "visibility": "public",
                    "default_branch": "main",
                    "has_discussions": True,
                },
            ),
            _rest_result(
                200,
                [{"name": "bug"}],
                headers=(
                    (
                        "Link",
                        '<https://api.github.com/repositories/1/labels?page=2>; rel="next"',
                    ),
                ),
            ),
            _rest_result(
                403,
                {"message": "Resource not accessible by integration"},
                headers=(
                    (
                        "X-Accepted-GitHub-Permissions",
                        "metadata=read; administration=read",
                    ),
                ),
            ),
            _rest_result(200, []),
            _rest_result(200, {"required_status_checks": {"contexts": []}}),
            _rest_result(200, {"enabled": False}),
        ]
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    labels = _observation(metadata, "labels")

    assert labels.observed is True
    assert labels.value == ["bug"]
    assert labels.pagination == "partial"
    assert any(key == "accepted_permissions" for key, _value in labels.diagnostics)
    assert "administration=read" in sync_candidates.github_observation_diagnostic_text(labels)


def test_github_metadata_rest_rate_limit_headers_are_classified(tmp_path: Path) -> None:
    """Rate-limit basis uses status plus headers, not status code alone."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        [
            _rest_result(
                429,
                {"message": "You have exceeded a secondary rate limit."},
                headers=(
                    ("x-ratelimit-remaining", "0"),
                    ("x-ratelimit-reset", "1790000000"),
                    ("retry-after", "60"),
                ),
            )
        ]
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    repository = _observation(metadata, "repository")

    assert metadata.available is False
    assert repository.value is None
    assert repository.basis == "rate-limited"
    assert ("rate_limit_remaining", "0") in repository.diagnostics
    assert ("retry_after", "60") in repository.diagnostics


def test_github_metadata_rest_skips_branch_protection_without_default_branch(
    tmp_path: Path,
) -> None:
    """Branch protection is dependency-unobserved when the branch is unknown."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        [
            _rest_result(
                200,
                {
                    "full_name": "example/project",
                    "visibility": "public",
                    "has_discussions": True,
                },
            ),
            _rest_result(200, []),
            _rest_result(200, []),
            _rest_result(200, {"enabled": False}),
        ]
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    branch_protection = _observation(metadata, "branch_protection")

    assert branch_protection.value is None
    assert branch_protection.basis == "dependency-unobserved"
    assert not any("/branches/" in request.url for request in rest_client.requests)


def test_github_metadata_rest_private_vulnerability_404_is_not_disabled(
    tmp_path: Path,
) -> None:
    """Endpoint-specific 404 leaves private reporting unknown, not disabled."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        [
            *_metadata_rest_success_responses(
                {
                    "full_name": "example/project",
                    "visibility": "public",
                    "default_branch": "main",
                    "has_discussions": True,
                },
                [],
            )[:-1],
            _rest_result(404, {"message": "Not Found"}),
        ]
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    private_reporting = _observation(metadata, "private_vulnerability_reporting")
    rendered = sync_candidates.format_github_metadata(metadata)

    assert private_reporting.value is None
    assert private_reporting.basis == "not-found-or-not-visible"
    # An unavailable endpoint (payload is None) must keep the read's basis and must
    # not be described as a malformed object.
    assert all("was not an object" not in value for _key, value in private_reporting.diagnostics)
    assert "Private vulnerability reporting | `null` (not observed)" in rendered
    assert "Private vulnerability reporting | `false`" not in rendered


def test_github_metadata_rest_private_vulnerability_non_object_is_malformed(
    tmp_path: Path,
) -> None:
    """A present-but-non-object private-reporting payload is malformed, not unavailable."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh unavailable\n")

    rest_client = FakeRestClient(
        [
            *_metadata_rest_success_responses(
                {
                    "full_name": "example/project",
                    "visibility": "public",
                    "default_branch": "main",
                    "has_discussions": True,
                },
                [],
            )[:-1],
            _rest_result(200, ["unexpected"]),
        ]
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    private_reporting = _observation(metadata, "private_vulnerability_reporting")
    assert private_reporting.observed is False
    assert private_reporting.basis == "malformed-response"
    assert any("was not an object" in value for _key, value in private_reporting.diagnostics)


def test_github_metadata_security_and_analysis_missing_is_manual_review(
    tmp_path: Path,
) -> None:
    """A successful payload without security_and_analysis is manual-review, not permission-required."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", command[0])

    rest_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "full_name": "example/project",
                "visibility": "public",
                "default_branch": "main",
                "has_discussions": True,
            },
            [],
        )
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    security = _observation(metadata, "security_and_analysis")
    assert security.observed is False
    # A missing field in an otherwise-successful payload is not proof of a permission
    # failure (it is also absent on older API versions, GHES, and for non-admin callers).
    assert security.basis == "manual-review"
    assert security.value is None
    message = dict(security.diagnostics).get("message", "")
    assert "security_and_analysis was not present" in message
    assert "admin" in message


def test_markdown_code_span_is_safe_for_backticks_pipes_and_newlines() -> None:
    """The code-span helper survives backticks, pipes, CR/LF, and edge backticks."""
    # No special characters: single-backtick span, no padding.
    assert sync_candidates.markdown_code_span("plain") == "`plain`"
    # Embedded backtick runs force a fence one backtick longer than the longest run.
    assert sync_candidates.markdown_code_span("a`b") == "``a`b``"
    assert sync_candidates.markdown_code_span("a``b") == "```a``b```"
    # Leading/trailing backticks require space padding (CommonMark).
    assert sync_candidates.markdown_code_span("`x`") == "`` `x` ``"
    # Pipes are escaped so the GFM table parser keeps them inside the cell.
    assert sync_candidates.markdown_code_span("a|b") == "`a\\|b`"
    # CR/LF are flattened so a value cannot break out of its table row.
    assert sync_candidates.markdown_code_span("a\r\nb") == "`a b`"
    assert sync_candidates.markdown_code_span("a\nb") == "`a b`"
    # Backslashes are preserved verbatim because they are literal inside a code span.
    assert sync_candidates.markdown_code_span("C:\\path") == "`C:\\path`"


def test_format_github_metadata_renders_backtick_unsafe_values_without_breaking_table() -> None:
    """Labels containing backticks or pipes stay inside one well-formed table cell."""
    observation = sync_candidates.GitHubObservation(
        setting="labels",
        value=["needs `review`", "area|core"],
        observed=True,
        basis="rest",
        source="REST repos/example/project/labels",
        observed_at="2026-06-29T12:34:56Z",
        pagination="complete",
    )
    metadata = sync_candidates.GitHubMetadata(requested=True, observations=(observation,))

    rendered = sync_candidates.format_github_metadata(metadata)
    labels_row = next(line for line in rendered.splitlines() if line.startswith("| Labels "))

    # Backticks/pipes in values must not add table columns: exactly four cells.
    assert labels_row.count(" | ") == 3
    # The backtick-containing label is fenced with a longer run and padded.
    assert "`` needs `review` ``" in labels_row
    # The pipe is escaped so it stays inside the cell instead of splitting the row.
    assert "`area\\|core`" in labels_row


def test_github_boolean_observation_classifies_missing_vs_malformed() -> None:
    """Missing boolean fields are manual-review; present non-bools are malformed."""
    observed = sync_candidates.github_boolean_observation(
        setting="discussions", value=True, source="REST", observed_at="t", basis="rest"
    )
    assert observed.observed is True
    assert observed.value is True
    assert observed.basis == "rest"

    missing = sync_candidates.github_boolean_observation(
        setting="discussions", value=None, source="REST", observed_at="t", basis="rest"
    )
    assert missing.observed is False
    assert missing.value is None
    assert missing.basis == "manual-review"

    malformed = sync_candidates.github_boolean_observation(
        setting="discussions", value="yes", source="REST", observed_at="t", basis="rest"
    )
    assert malformed.observed is False
    assert malformed.basis == "malformed-response"
    assert any("was not a boolean" in value for _key, value in malformed.diagnostics)


def test_github_metadata_missing_discussions_is_manual_review_not_malformed(
    tmp_path: Path,
) -> None:
    """A successful payload without a Discussions flag is unobserved manual-review, not malformed."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", command[0])

    rest_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "full_name": "example/project",
                "visibility": "public",
                "default_branch": "main",
                # has_discussions / hasDiscussionsEnabled intentionally omitted.
            },
            [],
        )
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    discussions = _observation(metadata, "discussions")
    assert discussions.observed is False
    assert discussions.value is None
    assert discussions.basis == "manual-review"


def test_link_header_has_next_is_case_insensitive() -> None:
    """rel="next" detection tolerates case variations in Link header parameters."""
    assert sync_candidates.link_header_has_next(
        (("Link", '<https://api.github.com/x?page=2>; rel="next"'),)
    )
    assert sync_candidates.link_header_has_next(
        (("Link", '<https://api.github.com/x?page=2>; REL="next"'),)
    )
    assert sync_candidates.link_header_has_next(
        (("link", '<https://api.github.com/x?page=2>; rel="Next"'),)
    )
    assert not sync_candidates.link_header_has_next(
        (("Link", '<https://api.github.com/x?page=1>; rel="prev"'),)
    )


def test_ruleset_summaries_skips_malformed_items_without_collapsing() -> None:
    """Malformed ruleset items are skipped with a diagnostic; the result stays a list."""
    summaries, _partial_fields, diagnostics = sync_candidates.ruleset_summaries(
        (
            {
                "id": 1,
                "name": "default",
                "target": "branch",
                "enforcement": "active",
                "bypass_actors": [],
            },
            "not-an-object",
        )
    )
    assert isinstance(summaries, list)
    assert len(summaries) == 1
    assert summaries[0]["name"] == "default"
    assert any("was not an object" in value for _key, value in diagnostics)


def test_github_api_base_validation_rejects_credential_bearing_urls() -> None:
    """The API base must not preserve or print credential-bearing URLs."""
    with pytest.raises(sync_candidates.CandidateGenerationError) as exc_info:
        sync_candidates.normalize_github_api_base("https://token@example.com/api/v3")

    assert "must not contain credentials" in str(exc_info.value)
    assert "token" not in str(exc_info.value)


def test_run_rest_request_rejects_non_get_methods() -> None:
    """The REST helper enforces its read-only contract by refusing non-GET methods."""
    request = sync_candidates.RestRequest(
        method="POST",
        url="https://api.github.com/repos/example/project",
        headers=sync_candidates.rest_headers(include_version_header=True),
        timeout=sync_candidates.GITHUB_REST_TIMEOUT_SECONDS,
    )

    with pytest.raises(ValueError) as exc_info:
        sync_candidates.run_rest_request(request)

    assert "GET" in str(exc_info.value)
    assert "POST" in str(exc_info.value)


def test_format_remotes_redacts_embedded_credentials() -> None:
    """Remote URLs with embedded user-info are redacted in the report."""
    remotes = (
        sync_candidates.RemoteInfo(
            name="origin",
            url="https://maintainer:ghp_secrettoken@github.com/example/project.git",
            purpose="fetch",
        ),
        sync_candidates.RemoteInfo(
            name="bare-token",
            url="https://ghp_anothersecret@github.com/example/project.git",
            purpose="push",
        ),
        sync_candidates.RemoteInfo(
            name="scheme-relative",
            url="//ghp_schemerelative@github.com/example/project.git",
            purpose="fetch",
        ),
        sync_candidates.RemoteInfo(
            name="ssh",
            url="git@github.com:example/project.git",
            purpose="push",
        ),
    )

    rendered = sync_candidates.format_remotes(remotes)

    assert "ghp_secrettoken" not in rendered
    assert "ghp_anothersecret" not in rendered
    assert "ghp_schemerelative" not in rendered
    assert "maintainer:" not in rendered
    assert "https://***@github.com/example/project.git" in rendered
    # Scheme-relative authorities must also be redacted, not just scheme:// URLs.
    assert "//***@github.com/example/project.git" in rendered
    # SCP-style SSH URLs cannot embed a password and are preserved verbatim.
    assert "git@github.com:example/project.git" in rendered


def test_redact_url_userinfo_handles_url_forms() -> None:
    """The canonical redactor covers scheme, scheme-relative, SCP, and malformed forms."""
    redact = sync_candidates.redact_url_userinfo

    assert (
        redact("https://maintainer:token@github.com/org/repo.git")
        == "https://***@github.com/org/repo.git"
    )
    assert (
        redact("https://ghp_token@github.com/org/repo.git") == "https://***@github.com/org/repo.git"
    )
    # Scheme-relative authority must also be redacted.
    assert redact("//user:token@host/path") == "//***@host/path"
    # SCP-style SSH remotes have no URL authority and are preserved.
    assert redact("git@github.com:org/repo.git") == "git@github.com:org/repo.git"
    # No user-info: unchanged.
    assert redact("https://github.com/org/repo.git") == "https://github.com/org/repo.git"
    # Unparseable authority (malformed IPv6): fail-safe redaction that drops the scheme.
    assert redact("https://user:secret@[::1/path") == "***@[::1/path"


def test_infer_repository_name_anchors_github_host() -> None:
    """Owner/name inference matches the URL authority, not any github substring."""

    def infer(url: str) -> str | None:
        return cast(
            str | None,
            sync_candidates.infer_repository_name(
                (sync_candidates.RemoteInfo(name="origin", url=url, purpose="fetch"),)
            ),
        )

    # Genuine GitHub remotes (scheme, SCP, user-info, and subdomain) resolve.
    assert infer("https://github.com/example/project.git") == "example/project"
    assert infer("git@github.com:example/project.git") == "example/project"
    assert infer("https://user:token@github.com/example/project") == "example/project"
    assert infer("https://team.github.com/example/project.git") == "example/project"
    # Look-alike or unrelated hosts MUST NOT be misclassified as GitHub.
    assert infer("https://notgithub.com/example/project.git") is None
    assert infer("https://github.com.evil.com/example/project.git") is None
    assert infer("git@gitlab.com:example/project.git") is None

    # The first genuine GitHub remote wins even if a look-alike precedes it.
    remotes = (
        sync_candidates.RemoteInfo(
            name="decoy", url="https://notgithub.com/decoy/repo.git", purpose="fetch"
        ),
        sync_candidates.RemoteInfo(
            name="origin", url="https://github.com/example/project.git", purpose="fetch"
        ),
    )
    assert sync_candidates.infer_repository_name(remotes) == "example/project"


def test_github_metadata_handles_non_object_json(tmp_path: Path) -> None:
    """Non-object JSON from gh repo view falls through to public REST fallback."""

    def runner(repo_root: Path, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, stdout="null", stderr="")

    rest_client = FakeRestClient(
        _metadata_rest_success_responses(
            {
                "full_name": "example/project",
                "visibility": "public",
                "default_branch": "main",
                "has_discussions": True,
            },
            [],
        )
    )

    metadata = sync_candidates.discover_github_metadata(
        tmp_path,
        "example/project",
        include_metadata=True,
        command_runner=runner,
        rest_client=rest_client,
        clock=_fixed_clock,
    )

    assert metadata.requested is True
    assert metadata.available is True
    assert metadata.source == "rest"
    assert metadata.error is not None
    assert "non-object" in metadata.error


def test_list_directory_files_skips_symlinked_ancestor(tmp_path: Path, monkeypatch: Any) -> None:
    """A symlinked ancestor directory is not iterated outside the repo root."""
    outside = tmp_path / "outside" / "workflows"
    outside.mkdir(parents=True)
    (outside / "leak.yml").write_text("name: leak\n", encoding="utf-8")

    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    # `.github` is a symlink whose target lives outside the repo root.
    _symlink_or_skip(repo_root / ".github", tmp_path / "outside")

    escaping_dir = (repo_root / ".github" / "workflows").resolve()
    original_iterdir = Path.iterdir

    def guarded_iterdir(self: Path) -> Any:
        if self.resolve() == escaping_dir:
            raise AssertionError(f"iterated outside repo root: {self}")
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", guarded_iterdir)

    result = sync_candidates.list_directory_files(repo_root, ".github/workflows", (".yml", ".yaml"))

    assert result == ()


def test_path_has_symlink_component_detects_symlinked_ancestor(tmp_path: Path) -> None:
    """A symlinked ancestor (or leaf) is detected; fully real paths pass."""
    repo_root = tmp_path / "repo"
    (repo_root / "real" / "nested").mkdir(parents=True)
    (repo_root / "real" / "nested" / "file.txt").write_text("x\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    # `.github` is a symlink whose target lives outside the repo root.
    _symlink_or_skip(repo_root / ".github", outside)

    # A symlinked ancestor and a symlinked leaf are both rejected.
    assert sync_candidates.path_has_symlink_component(repo_root, ".github/workflows") is True
    assert sync_candidates.path_has_symlink_component(repo_root, ".github") is True
    # Fully real paths are accepted whether or not they exist.
    assert sync_candidates.path_has_symlink_component(repo_root, "real/nested") is False
    assert sync_candidates.path_has_symlink_component(repo_root, "real/nested/file.txt") is False
    assert sync_candidates.path_has_symlink_component(repo_root, "does/not/exist") is False


def test_repository_path_exists_rejects_symlinked_ancestor(tmp_path: Path) -> None:
    """A path reached through a symlinked ancestor is not treated as a repo path."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "config.yml").write_text("name: leak\n", encoding="utf-8")
    # `.github` is a symlink whose target lives outside the repo root.
    _symlink_or_skip(repo_root / ".github", outside)

    # The file exists *through* the symlink, but must be rejected as out-of-boundary.
    assert sync_candidates.repository_path_exists(repo_root, ".github/config.yml") is False

    # A genuine in-repo file is accepted.
    (repo_root / "real").mkdir()
    (repo_root / "real" / "in_repo.yml").write_text("ok\n", encoding="utf-8")
    assert sync_candidates.repository_path_exists(repo_root, "real/in_repo.yml") is True


def test_iter_repo_files_preserves_ordinary_files_and_skipped_directories(tmp_path: Path) -> None:
    """Ordinary files appear once while existing discovery exclusions stay excluded."""
    _write_text(tmp_path, "regular.py")
    _write_text(tmp_path, "normal/data.txt")
    _write_text(tmp_path, ".git/hidden.py")
    _write_text(tmp_path, "node_modules/hidden.tf")
    _write_text(tmp_path, ".venv/hidden.md")

    files = sync_candidates.iter_repo_files(tmp_path)

    assert tuple(path.relative_to(tmp_path).as_posix() for path in files) == (
        "normal/data.txt",
        "regular.py",
    )


@pytest.mark.parametrize("kind", ["directory", "file"])
def test_iter_repo_files_preserves_symlink_pruning(tmp_path: Path, kind: str) -> None:
    """An in-root alias cannot duplicate an eligible ordinary file."""
    _write_text(tmp_path, "target/regular.py")
    target = tmp_path / ("target" if kind == "directory" else "target/regular.py")
    link = tmp_path / ("alias" if kind == "directory" else "alias.py")
    _symlink_or_skip(link, target, target_is_directory=kind == "directory")

    assert sync_candidates.relative_file_set(tmp_path) == frozenset({"target/regular.py"})


@pytest.mark.parametrize("kind", ["directory", "file"])
def test_iter_repo_files_preserves_resolved_containment(
    tmp_path: Path, monkeypatch: Any, kind: str
) -> None:
    """Controlled resolution still excludes an otherwise ordinary out-of-root candidate."""
    repo_root = tmp_path / "repo"
    _write_text(repo_root, "regular.py")
    _write_text(repo_root, "rejected/hidden.py")
    outside = tmp_path / "outside"
    outside.mkdir()
    rejected = repo_root / ("rejected" if kind == "directory" else "rejected/hidden.py")
    native_resolve = Path.resolve

    def controlled_resolve(path: Path, strict: bool = False) -> Path:
        return outside if path == rejected else native_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", controlled_resolve)

    assert sync_candidates.relative_file_set(repo_root) == frozenset({"regular.py"})


def test_directory_junction_rejects_unsupported_workspace(tmp_path: Path, monkeypatch: Any) -> None:
    """A controlled UNC workspace is refused before any shell is invoked."""
    if sys.platform != "win32":
        pytest.skip("Native Windows directory junction fixture")
    native_resolve = Path.resolve
    workspace_resolutions: list[tuple[Path, bool]] = []

    def controlled_resolve(path: Path, *, strict: bool = False) -> Path:
        if path == tmp_path:
            workspace_resolutions.append((path, strict))
            return Path("//fixture-host/share/owned")
        return native_resolve(path, strict=strict)

    def refuse_shell(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Unsupported workspace reached subprocess creation")

    monkeypatch.setattr(Path, "resolve", controlled_resolve)
    monkeypatch.setattr(subprocess, "run", refuse_shell)
    with (
        pytest.raises(ValueError, match="local drive-rooted workspace"),
        _directory_junction(tmp_path / "alias", tmp_path / "target", tmp_path),
    ):
        raise AssertionError("Unsupported workspace entered the fixture")

    assert workspace_resolutions == [(tmp_path, True)]


@pytest.mark.parametrize("kind", ["contained", "outside", "parent"])
def test_iter_repo_files_prunes_native_junctions(
    tmp_path: Path, monkeypatch: Any, kind: str
) -> None:
    """Native aliases are pruned before descent, including a potential parent cycle."""
    repo_root = tmp_path / "repo"
    _write_text(repo_root, "regular.py")
    _write_text(repo_root, "normal/data.txt")
    expected = {"regular.py", "normal/data.txt"}
    link = repo_root / "alias"
    if kind == "contained":
        target = repo_root / "target"
        _write_text(target, "only.tf")
        expected.add("target/only.tf")
    elif kind == "outside":
        target = tmp_path / "outside"
        _write_text(target, "only.tf")
    else:
        target = repo_root
        link = repo_root / "normal" / "parent"

    with _directory_junction(link, target, tmp_path):
        visited, entry_kinds = _observe_discovery_walk(repo_root, link, monkeypatch)
        files = sync_candidates.iter_repo_files(repo_root)

        assert tuple(path.relative_to(repo_root).as_posix() for path in files) == tuple(
            sorted(expected)
        )
        relative_link = link.relative_to(repo_root).as_posix()
        assert all(
            path != relative_link and not path.startswith(relative_link + "/") for path in visited
        )
        assert entry_kinds and entry_kinds <= {"directory", "file"}
        print(f"Native Windows junction {kind}: entries={sorted(entry_kinds)}; dirs={len(visited)}")


def test_discover_tooling_stacks_prunes_contained_junction_independently(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Loss of pruning changes the real caller even though containment still accepts the alias."""
    repo_root = tmp_path / "repo"
    _write_text(repo_root, "regular.py")
    _write_text(repo_root, ".github/workflows/ci.yml", "name: local\n")
    target = repo_root / ".git" / "payload"
    _write_text(target, "hidden.tf")
    link = repo_root / "alias"

    with _directory_junction(link, target, tmp_path):
        assert link.resolve().is_relative_to(repo_root.resolve())
        visited, entry_kinds = _observe_discovery_walk(repo_root, link, monkeypatch)
        workflows = sync_candidates.discover_workflows(repo_root)
        assert workflows == (".github/workflows/ci.yml",)
        expected = ("GitHub Actions", "Python", "YAML")
        assert sync_candidates.discover_tooling_stacks(repo_root, workflows) == expected
        assert "alias" not in visited

        native_is_junction = Path.is_junction
        with monkeypatch.context() as bypass:
            bypass.setattr(
                Path,
                "is_junction",
                lambda path: False if path == link else native_is_junction(path),
            )
            assert "alias/hidden.tf" in sync_candidates.relative_file_set(repo_root)
            assert "Terraform" in sync_candidates.discover_tooling_stacks(repo_root, workflows)

        assert sync_candidates.discover_tooling_stacks(repo_root, workflows) == expected
        print(
            f"Native contained caller: entries={sorted(entry_kinds)}; pruning-only bypass detected"
        )


def test_discover_tooling_stacks_preserves_ordinary_classifications(tmp_path: Path) -> None:
    """The filtered inventory retains each existing ordinary language and tooling classification."""
    for relative in (
        "README.md",
        "package.json",
        "src/main.py",
        "scripts/build.ps1",
        "infra/main.tf",
        "schemas/example.schema.json",
        ".github/workflows/ci.yml",
        ".template-sync/state.txt",
    ):
        _write_text(tmp_path, relative)

    assert sync_candidates.discover_tooling_stacks(
        tmp_path, sync_candidates.discover_workflows(tmp_path)
    ) == (
        "GitHub Actions",
        "Markdown",
        "Node/npm",
        "Python",
        "PowerShell",
        "Terraform",
        "JSON",
        "YAML",
        "JSON Schema",
        "Template sync support",
    )


def test_discovery_observer_budgets_repeated_finite_walks_separately(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Earlier finite calls must not exhaust a later call's allowance or erase their trace."""
    expected = {f"dir{index}/file.txt" for index in range(8)}
    for relative in expected:
        _write_text(tmp_path, relative)
    visited, entry_kinds = _observe_discovery_walk(tmp_path, tmp_path / "unused-alias", monkeypatch)

    for _ in range(2):
        files = sync_candidates.iter_repo_files(tmp_path)
        assert {path.relative_to(tmp_path).as_posix() for path in files} == expected

    expected_directories = {".", *(f"dir{index}" for index in range(8))}
    assert len(visited) == 18
    assert set(visited) == expected_directories
    assert all(visited.count(directory) == 2 for directory in expected_directories)
    assert not entry_kinds


def test_discovery_observer_refuses_seventeenth_entry_in_one_walk(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A single over-budget traversal still stops before recording its seventeenth entry."""
    for index in range(16):
        (tmp_path / f"dir{index}").mkdir()
    visited, _ = _observe_discovery_walk(tmp_path, tmp_path / "unused-alias", monkeypatch)

    with pytest.raises(AssertionError, match="Discovery exceeded the fixture traversal budget"):
        sync_candidates.iter_repo_files(tmp_path)

    assert len(visited) == len(set(visited)) == 16
    assert "." in visited


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows directory junction fixture")
def test_directory_junction_uses_absolute_system_command_processor(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A native junction uses the system executable despite an unrelated COMSPEC value."""
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "alias"
    expected = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    monkeypatch.setenv("COMSPEC", "unrelated-command-processor")
    native_run = subprocess.run
    commands: list[list[str]] = []

    def recorded_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        commands.append(command.copy())
        return native_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", recorded_run)
    with _directory_junction(link, target, tmp_path):
        assert link.is_junction()

    assert len(commands) == 1
    assert Path(commands[0][0]).is_absolute()
    assert Path(commands[0][0]) == expected
    assert commands[0][1:] == ["/d", "/c", "mklink", "/J", "alias", "target"]
    assert target.is_dir() and not link.is_junction()


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows directory junction fixture")
@pytest.mark.parametrize("system_root", [None, "relative-system-root"])
def test_directory_junction_refuses_invalid_system_root_before_execution(
    tmp_path: Path, monkeypatch: Any, system_root: str | None
) -> None:
    """Missing and relative executable roots are refused without spawning or leaking the value."""
    target = tmp_path / "target"
    target.mkdir()
    if system_root is None:
        monkeypatch.delenv("SystemRoot", raising=False)
    else:
        monkeypatch.setenv("SystemRoot", system_root)

    def unexpected_run(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("Invalid SystemRoot reached subprocess execution")

    monkeypatch.setattr(subprocess, "run", unexpected_run)
    with (
        pytest.raises(ValueError, match="SystemRoot") as failure,
        _directory_junction(tmp_path / "alias", target, tmp_path),
    ):
        pytest.fail("Invalid SystemRoot entered the junction fixture")

    if system_root is not None:
        assert system_root not in str(failure.value)
    assert not (tmp_path / "alias").is_junction()
    assert target.is_dir()


def test_unmapped_paths_are_flagged(tmp_path: Path) -> None:
    """Changed paths outside the manifest surface as owner-review items."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "docs/unmapped.md", "new\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "| docs/unmapped.md | Added | UNMAPPED | Unmapped |" in result.stdout
    assert "owner must assign or confirm a module" in result.stdout


def test_unknown_manifest_modules_are_flagged(tmp_path: Path) -> None:
    """Mappings that reference modules absent from the manifest are surfaced."""
    _init_repo(
        tmp_path,
        extra_mappings=[
            {"pattern": "future.md", "requires_all": ["future-module"]},
        ],
    )
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "future.md", "new\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["baseline"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "| future.md | Added | requires all: future-module | Excluded |" in result.stdout
    assert "Unknown module(s): future-module." in result.stdout


def test_local_overrides_are_reported(tmp_path: Path) -> None:
    """Marker local overrides appear as defaults, not automatic decisions."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["baseline"],
            last_reviewed_template_commit=base_sha,
            local_overrides=[
                {
                    "path": "README.md",
                    "reason": "Project-specific README.",
                    "default_decision": "SKIP",
                }
            ],
        ),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "SKIP: Project-specific README." in result.stdout
    assert "Local override present; use it as a default" in result.stdout


def test_catalog_is_protected_without_becoming_an_agent_entry_point(tmp_path: Path) -> None:
    """Catalog evolution needs authority even when the agent module is not retained."""
    _init_repo(tmp_path)
    catalog_path = ".template-sync/instruction-contracts.yml"
    _write_text(tmp_path, catalog_path, "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, catalog_path, "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["template-sync-support"], last_reviewed_template_commit=base_sha),
    )
    result = _run_generator(tmp_path, "--range-head", head_sha)
    assert result.returncode == 0, result.stderr
    assert "| .template-sync/instruction-contracts.yml | Modified |" in result.stdout
    assert (
        "Protected instruction/governance file; explicit owner authorization is required."
        in result.stdout
    )
    assert catalog_path not in sync_candidates.discover_agent_instruction_files(tmp_path)
    _write_text(tmp_path, "AGENTS.md", "Agent guidance\n")
    assert "AGENTS.md" in sync_candidates.discover_agent_instruction_files(tmp_path)


def test_deferred_protected_candidates_and_protected_files_are_flagged(tmp_path: Path) -> None:
    """Deferred protected marker entries and protected paths are visible."""
    _init_repo(tmp_path)
    _write_text(tmp_path, ".github/copilot-instructions.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, ".github/copilot-instructions.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            last_reviewed_template_commit=base_sha,
            deferred_candidates=[
                {
                    "path": ".github/copilot-instructions.md",
                    "source_commit": head_sha,
                    "reason": "Awaiting owner authorization.",
                }
            ],
        ),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "Awaiting owner authorization." in result.stdout
    assert "| .github/copilot-instructions.md | Modified |" in result.stdout
    assert (
        "Protected instruction/governance file; explicit owner authorization is required."
        in result.stdout
    )


def test_protected_file_decision_is_reported_in_candidate_table(tmp_path: Path) -> None:
    """Changed protected paths show matching protected decision records."""
    _init_repo(tmp_path)
    _write_text(tmp_path, ".github/copilot-instructions.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, ".github/copilot-instructions.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            last_reviewed_template_commit=base_sha,
            protected_decisions=[
                {
                    "path": ".github/copilot-instructions.md",
                    "decision": "MERGE",
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Owner authorized protected edits on 2026-05-27.",
                    "authorized_scope": ".github/copilot-instructions.md only.",
                }
            ],
        ),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "Protected file decision" in result.stdout
    assert "decision=MERGE; adoption_mode=minimal-preservation" in result.stdout
    assert "Protected file decision record present in marker." in result.stdout


def test_candidate_generator_reports_same_local_roster_skip_on_two_updates(tmp_path: Path) -> None:
    """The read-only generator reuses the exact protected declaration from its marker."""
    roster = ".github/decision-making-stakeholders.md"
    _init_repo(
        tmp_path, extra_mappings=[{"pattern": roster, "requires_all": ["agent-instructions"]}]
    )
    _write_text(tmp_path, roster, "Default roles A\n")
    base = _commit_all(tmp_path, "Default roles A")
    heads = []
    for revision in ("B", "C"):
        _write_text(tmp_path, roster, f"Default roles {revision}\n")
        heads.append(_commit_all(tmp_path, f"Default roles {revision}"))

    customized = "Équipe locale\r\nBesoin de diagnostics clairs\r\n".encode()
    (tmp_path / roster).write_bytes(customized)
    marker_path = tmp_path / ".template-sync/marker.yml"
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            last_reviewed_template_commit=base,
            protected_decisions=[
                {
                    "path": roster,
                    "decision": "SKIP",
                    "reason": "Fixture owner retained the local roster.",
                }
            ],
        ),
    )
    saved_marker = marker_path.read_bytes()
    for head in heads:
        result = _run_generator(tmp_path, "--range-head", head)
        assert result.returncode == 0, result.stderr
        assert f"| {roster} | Modified |" in result.stdout
        assert "decision=SKIP" in result.stdout
        assert (tmp_path / roster).read_bytes() == customized
        assert marker_path.read_bytes() == saved_marker


def test_ledger_reports_protected_decision_modes_and_remove_local_section(
    tmp_path: Path,
) -> None:
    """The adoption ledger distinguishes tailored decisions and removals."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            last_reviewed_template_commit=None,
            protected_decisions=[
                {
                    "path": ".github/copilot-instructions.md",
                    "decision": "TAKE",
                    "adoption_mode": "tailored",
                    "authorization_basis": "Owner authorized protected edits on 2026-05-27.",
                    "authorized_scope": ".github/copilot-instructions.md only.",
                    "tailored_authorization_basis": "Owner authorized a tailored rewrite.",
                },
                {
                    "path": "GEMINI.md",
                    "decision": "REMOVE-LOCAL",
                    "authorization_basis": "Owner explicitly authorized removing GEMINI.md.",
                    "authorized_scope": "GEMINI.md only.",
                    "reason": "Gemini agent not used by this repository.",
                },
            ],
        ),
    )

    result = _run_generator(tmp_path, "--ledger-only")

    assert result.returncode == 0, result.stderr
    assert (
        "| .github/copilot-instructions.md | all: agent-instructions | protected decision: TAKE |"
        in (result.stdout)
    )
    assert "tailored (authorized protected-file decision)" in result.stdout
    assert "tailored_authorization_basis: Owner authorized a tailored rewrite." in result.stdout
    assert "| GEMINI.md | unmapped | protected decision: REMOVE-LOCAL |" in result.stdout
    assert "## REMOVE-LOCAL Authorizations" in result.stdout
    assert "authorization_basis: Owner explicitly authorized removing GEMINI.md." in result.stdout
    assert "authorized_scope: GEMINI.md only." in result.stdout
    assert "reason: Gemini agent not used by this repository." in result.stdout


def test_ledger_reports_protected_decision_overlap_side_by_side(tmp_path: Path) -> None:
    """Ledger protected decision context shows compatible local override overlap."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            last_reviewed_template_commit=None,
            local_overrides=[
                {
                    "path": ".github/copilot-instructions.md",
                    "reason": "Use minimal-preservation with a local policy note.",
                    "default_decision": "MERGE",
                }
            ],
            protected_decisions=[
                {
                    "path": ".github/copilot-instructions.md",
                    "decision": "MERGE",
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Owner authorized protected edits on 2026-05-27.",
                    "authorized_scope": ".github/copilot-instructions.md only.",
                }
            ],
        ),
    )

    result = _run_generator(tmp_path, "--ledger-only")

    assert result.returncode == 0, result.stderr
    assert "## Protected File Decision Records" in result.stdout
    assert (
        "protected_file_decisions: decision=MERGE; adoption_mode=minimal-preservation"
        in result.stdout
    )
    assert (
        "local_overrides: path=.github/copilot-instructions.md; default_decision=MERGE; "
        "reason=Use minimal-preservation with a local policy note."
    ) in result.stdout


def test_authorized_protected_decision_does_not_require_maintainer_decision(
    tmp_path: Path,
) -> None:
    """Authorized TAKE/MERGE protected decisions do not re-flag maintainer review."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            last_reviewed_template_commit=None,
            protected_decisions=[
                {
                    "path": ".github/copilot-instructions.md",
                    "decision": "MERGE",
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Owner authorized protected edits on 2026-05-27.",
                    "authorized_scope": ".github/copilot-instructions.md only.",
                }
            ],
        ),
    )

    result = _run_generator(tmp_path, "--ledger-only")

    assert result.returncode == 0, result.stderr
    assert (
        "| .github/copilot-instructions.md | all: agent-instructions "
        "| protected decision: MERGE | Authorized minimal-preservation protected-file edit."
    ) in result.stdout
    assert (
        "authorization_basis: Owner authorized protected edits on 2026-05-27. "
        "authorized_scope: .github/copilot-instructions.md only. | Yes | No |"
    ) in result.stdout


def test_unmatched_protected_decision_for_non_protected_path_reports_no(
    tmp_path: Path,
) -> None:
    """Non-protected paths in protected_file_decisions report protected_file=No."""
    _init_repo(tmp_path)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            last_reviewed_template_commit=None,
            protected_decisions=[
                {
                    "path": "docs/non-protected-note.md",
                    "decision": "SKIP",
                    "reason": "Owner has decided not to adopt this file.",
                }
            ],
        ),
    )

    result = _run_generator(tmp_path, "--ledger-only")

    assert result.returncode == 0, result.stderr
    assert (
        "| docs/non-protected-note.md | unmapped | protected decision: SKIP "
        "| Protected decision `SKIP`: Owner has decided not to adopt this file. | No |"
    ) in result.stdout


def test_renamed_files_preserve_old_and_new_paths(tmp_path: Path) -> None:
    """Rename rows keep both paths and identify the rename status."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "templates/markdown/intro.md", "same content\n")
    base_sha = _commit_all(tmp_path, "base")
    _git(tmp_path, "mv", "templates/markdown/intro.md", "templates/markdown/getting-started.md")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["markdown"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "templates/markdown/intro.md -> templates/markdown/getting-started.md" in result.stdout
    assert "Renamed (R100)" in result.stdout
    assert "Renamed from templates/markdown/intro.md." in result.stdout


def test_rename_across_module_boundaries_is_flagged(tmp_path: Path) -> None:
    """A rename whose old and new paths map to different modules is surfaced."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "templates/markdown/intro.md", "same content\n")
    base_sha = _commit_all(tmp_path, "base")
    (tmp_path / "templates/markdown/intro.md").unlink()
    _write_text(tmp_path, "templates/python/intro.md", "same content\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(["markdown", "python"], last_reviewed_template_commit=base_sha),
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 0, result.stderr
    assert "templates/markdown/intro.md -> templates/python/intro.md" in result.stdout
    assert "Renamed from templates/markdown/intro.md." in result.stdout
    assert (
        "Rename crosses module mapping boundaries: old path resolves to "
        "requires all: markdown; new path resolves to requires all: python." in result.stdout
    )


def test_invalid_marker_schema_is_rejected(tmp_path: Path) -> None:
    """Marker and manifest files must pass the checked-in schemas before output."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "README.md", "base\n")
    base_sha = _commit_all(tmp_path, "base")
    _write_text(tmp_path, "README.md", "head\n")
    head_sha = _commit_all(tmp_path, "head")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        {
            "template_sync": {
                "source_repo": SOURCE_REPO,
                "last_reviewed_template_commit": base_sha,
                "included_modules": ["not-a-real-module"],
            }
        },
    )

    result = _run_generator(tmp_path, "--range-head", head_sha)

    assert result.returncode == 1
    assert "Schema validation failed for .template-sync/marker.yml" in result.stderr


@pytest.mark.parametrize(
    "agent_module",
    [
        "agent-copilot",
        "agent-codex",
        "agent-claude",
        "agent-cursor",
        "agent-gemini",
        "agent-hermes",
    ],
)
def test_agent_selection_guidance_does_not_require_optional_enforcement(agent_module: str) -> None:
    """Policy-only agents require review without silently selecting optional tooling."""
    modules = frozenset({"agent-instructions", agent_module})
    guidance = sync_candidates.validation_commands_for_modules(modules)
    assert "manual" in guidance
    for unrelated in ("python ", "pytest ", "npm ", "pre-commit ", "validate_instruction_profile"):
        assert unrelated not in guidance
    assert (
        sync_candidates.adoption_mode_for_modules(
            frozenset({agent_module}), (), False, "minimal-preservation"
        )
        == "minimal-preservation"
    )


def test_enforcement_guidance_uses_portable_profile_dispatcher() -> None:
    """Selected enforcement names its portable CLI independently of project/host modules."""
    guidance = sync_candidates.validation_commands_for_modules(
        frozenset({"instruction-enforcement"})
    )
    assert "python .github/scripts/validate_instruction_profile.py" in guidance
    assert "selected modules" in guidance
    assert "local exception declarations" in guidance
    for unrelated in (".template-sync/", "pytest ", "npm ", "pre-commit "):
        assert unrelated not in guidance
    assert (
        sync_candidates.adoption_mode_for_modules(
            frozenset({"instruction-enforcement"}), (), False, "tailored"
        )
        == "tailored"
    )
