"""Qualify retained source checks and selective checker ownership with real files."""

from __future__ import annotations

import copy
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / ".template-sync" / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import validate_marker  # noqa: E402
from template_sync_materialization_helpers import LocalPathOwnership  # noqa: E402

from tests.test_materialize_downstream_adoption import (  # noqa: E402
    materialize_module_fixture,
    materializer,
)

CHECKERS = (
    ".github/scripts/check_invisible_characters.py",
    ".github/scripts/check_code_fences.py",
)
FENCE_FILES = (
    CHECKERS[1],
    ".github/scripts/instruction_contract_support.py",
    ".github/scripts/instruction_contract_core.py",
    ".github/scripts/markdown_source_blocks.py",
    *(
        ".github/scripts/" + name
        for name in (
            "markdown_checked_files.py",
            "markdown_checked_windows.py",
            "markdown_explicit_files.py",
            "markdown_git_query.py",
            "markdown_git_records.py",
            "markdown_git_worktree.py",
        )
    ),
    "tests/test_check_code_fences.py",
)
PROFILES = (
    ("baseline", "markdown"),
    ("baseline", "markdown", "agent-instructions"),
    ("baseline", "markdown", "github-actions"),
    ("baseline", "markdown", "azure-pipelines"),
    ("markdown", "agent-instructions"),
    ("markdown",),
    ("baseline",),
    ("baseline", "python", "agent-instructions"),
    (
        "baseline",
        "markdown",
        "agent-instructions",
        "template-sync-support",
        "instruction-enforcement",
    ),
)
pytestmark = pytest.mark.upstream_template_only


def invoke(
    target: Path, path: str, *names: str, stdlib_only: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run the actual retained entry without inheriting Python search-path overrides."""
    environment = {
        key: value for key, value in os.environ.items() if not key.upper().startswith("PYTHON")
    }
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    flags = ["-S"] if stdlib_only else []
    return subprocess.run(
        [sys.executable, "-B", *flags, str(target / path), *names],
        cwd=target,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def assert_declared_fence_closure(manifest: dict[str, Any], modules: tuple[str, ...]) -> None:
    """Check required paths through the maintained most-specific relation evaluator."""
    _, mappings = validate_marker.parse_manifest_mappings(manifest)
    for path in FENCE_FILES:
        relation = materializer.selected_relation_for_path(path, mappings)
        assert relation is not None and relation.is_retained_by(modules), path


@pytest.mark.parametrize("modules", PROFILES)
def test_actual_markdown_source_checker_profiles(tmp_path: Path, modules: tuple[str, ...]) -> None:
    """Exercise actual imports, ordinary manual routes and conditional guide/hook ownership."""
    target = materialize_module_fixture(tmp_path, modules, authorize_protected_files=True)
    retained = "markdown" in modules
    for path in (CHECKERS[0], *FENCE_FILES):
        assert (target / path).is_file() is retained, (modules, path)
        if retained:
            assert (target / path).read_bytes() == (ROOT / path).read_bytes()
    guide = target / ".github/instructions/docs.instructions.md"
    assert guide.is_file() == (retained and "agent-instructions" in modules)
    config_path = target / ".pre-commit-config.yaml"
    config = (
        yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
    )
    hooks = {hook["id"]: hook for repo in config.get("repos", []) for hook in repo["hooks"]}
    for hook_id in ("check-code-fences", "check-code-fences-tests"):
        assert (hook_id in hooks) == (retained and "baseline" in modules)
    if not retained:
        return
    if "python" not in modules:
        assert not (target / "src").exists()
    (target / "valid.md").write_bytes(b"# Ordinary\n\n```text\ncode\n```\n")
    (target / "invalid.md").write_bytes(b"```text\ncode\n")
    for path in CHECKERS:
        result = invoke(target, path, "valid.md", stdlib_only=path == CHECKERS[0])
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    bad = invoke(target, CHECKERS[1], "invalid.md")
    assert bad.returncode == 1 and not bad.stderr
    assert bad.stdout.startswith("invalid.md:1:1: fenced code block without a closing fence line:")
    assert "If your documentation writing guide includes a code fence rule" in bad.stdout
    assert "docs.instructions.md" not in bad.stdout
    empty = invoke(target, CHECKERS[1])
    assert (empty.returncode, empty.stdout, empty.stderr) == (
        1,
        "",
        "The code fence check needs one or more file names, relative to the repository root.\n",
    )


def test_incomplete_model_mapping_fails_the_declared_runtime_closure() -> None:
    """Control first: the real complete relation passes before omitting only markdown."""
    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    assert_declared_fence_closure(manifest, ("markdown",))
    broken = copy.deepcopy(manifest)
    row = next(
        row
        for row in broken["template_manifest"]["path_mappings"]
        if row["pattern"] == ".github/scripts/markdown_source_blocks.py"
    )
    row["requires_any"].remove("markdown")
    with pytest.raises(AssertionError, match="markdown_source_blocks"):
        assert_declared_fence_closure(broken, ("markdown",))


def test_source_floor_full_template_and_both_managed_pins_are_independent() -> None:
    """Bind source-floor compatibility and actual receiving pins without deriving one from another."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "PyYAML==6.0.4" in project["project"]["optional-dependencies"]["dev"]
    declared = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import check_code_fences as checker; print(checker.MANUAL_PYYAML_REQUIREMENT)",
        ],
        cwd=ROOT / ".github/scripts",
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert (declared.returncode, declared.stdout, declared.stderr) == (0, "PyYAML>=6.0.3\n", "")
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hooks = {hook["id"]: hook for repo in config["repos"] for hook in repo["hooks"]}
    for hook_id in ("check-code-fences", "check-code-fences-tests"):
        assert hooks[hook_id]["language_version"] == "python3.14"
        assert hooks[hook_id]["additional_dependencies"] == ["PyYAML==6.0.4"]
    checker = hooks["check-code-fences"]
    assert checker["types"] == ["file"]
    assert checker["files"] == r"(?i)\.(md|markdown|mdc)$"
    assert hooks["check-code-fences-tests"]["always_run"] is True
    assert hooks["check-code-fences-tests"]["pass_filenames"] is False


@pytest.mark.parametrize(
    "adopted",
    ((), CHECKERS[:1], CHECKERS[1:], CHECKERS),
    ids=("neither", "detector", "fence", "both"),
)
def test_selective_adoption_retires_only_the_matching_exact_ownership(
    tmp_path: Path,
    adopted: tuple[str, ...],
) -> None:
    """Adopt actual upstream source and preserve unadopted/local records and bytes."""
    target = materialize_module_fixture(
        tmp_path, ("baseline", "markdown", "template-sync-support"), authorize_protected_files=True
    )
    manifest = yaml.safe_load((target / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    rows = manifest["template_manifest"]["path_mappings"]
    manifest["template_manifest"]["path_mappings"] = [
        row for row in rows if row["pattern"] not in CHECKERS or row["pattern"] in adopted
    ]
    config_path = target / ".pre-commit-config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    checker_hooks = {
        "check-invisible-characters": CHECKERS[0],
        "check-invisible-characters-tests": CHECKERS[0],
        "check-code-fences": CHECKERS[1],
        "check-code-fences-tests": CHECKERS[1],
    }
    for repo in config["repos"]:
        repo["hooks"] = [
            hook
            for hook in repo["hooks"]
            if hook["id"] not in checker_hooks or checker_hooks[hook["id"]] in adopted
        ]
    config["repos"] = [repo for repo in config["repos"] if repo["hooks"]]
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    _, mappings = validate_marker.parse_manifest_mappings(manifest)
    local = b"Local checker bytes are preserved until this file is adopted.\n"
    records = []
    for path in CHECKERS:
        if path not in adopted:
            (target / path).write_bytes(local)
            records.append(
                LocalPathOwnership(
                    path=path,
                    reason="This checker remains local.",
                    overlap_exception_reason=None,
                    is_directory=False,
                )
            )
        else:
            assert (target / path).read_bytes() == (ROOT / path).read_bytes()
    unrelated = "local-tools/unrelated.py"
    (target / unrelated).parent.mkdir()
    (target / unrelated).write_bytes(b"Unrelated local content.\n")
    records.append(
        LocalPathOwnership(
            path=unrelated,
            reason="Unrelated local owner.",
            overlap_exception_reason=None,
            is_directory=False,
        )
    )
    validate_marker.validate_local_path_ownership_semantics(target, tuple(records), mappings)
    before = tuple(records)
    (target / "valid.md").write_bytes(b"# Ordinary\n\n```text\ncode\n```\n")
    for path in adopted:
        result = invoke(target, path, "valid.md", stdlib_only=path == CHECKERS[0])
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
        stale = LocalPathOwnership(
            path=path,
            reason="Stale exact checker ownership.",
            overlap_exception_reason="An exception cannot hide an exact collision.",
            is_directory=False,
        )
        with pytest.raises(validate_marker.MarkerValidationError, match="exactly collides"):
            validate_marker.validate_local_path_ownership_semantics(
                target, (*records, stale), mappings
            )
    assert tuple(records) == before
    for path in CHECKERS:
        if path not in adopted:
            assert (target / path).read_bytes() == local
    assert (target / unrelated).read_bytes() == b"Unrelated local content.\n"
