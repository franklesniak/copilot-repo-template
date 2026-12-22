"""Exercise aggregate downstream partial-adoption validation."""

from __future__ import annotations

import errno
import importlib
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Collection
from contextlib import ExitStack
from dataclasses import replace
from importlib import import_module
from io import BytesIO, TextIOWrapper
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

if TYPE_CHECKING:
    from pytest import CaptureFixture, MonkeyPatch


@pytest.fixture(autouse=True)
def _isolate_git_configuration(monkeypatch: Any) -> None:
    """Exclude host Git settings from fixture and report subprocesses."""
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    monkeypatch.delenv("GIT_CONFIG", raising=False)


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "validate_downstream_adoption.py"
CONTRACTS_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-instruction-contracts.schema.json"
MARKER_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-marker.schema.json"
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-manifest.schema.json"
SOURCE_REPO = "https://github.com/franklesniak/copilot-repo-template.git"
FULL_SHA = "0123456789abcdef0123456789abcdef01234567"
PARTIAL_MODULES = [
    "baseline",
    "agent-instructions",
    "github-actions",
    "github-platform",
    "github-templates",
    "markdown",
    "powershell",
    "schema",
    "template-sync-support",
    "yaml",
]
MODULE_DEFINITIONS = {
    "baseline": "Baseline files.",
    "agent-instructions": "Agent instruction files.",
    "github-platform": "GitHub platform files.",
    "github-actions": "GitHub Actions workflows.",
    "github-templates": "GitHub collaboration surfaces.",
    "azure-devops-platform": "Azure DevOps platform files.",
    "azure-pipelines": "Azure Pipelines files.",
    "azure-devops-collaboration": "Azure DevOps collaboration surfaces.",
    "template-onboarding": "Template onboarding files.",
    "template-sync-support": "Template sync support files.",
    "markdown": "Markdown files.",
    "powershell": "PowerShell files.",
    "json": "JSON files.",
    "yaml": "YAML files.",
    "schema": "Schema files.",
    "python": "Python project files.",
    "terraform": "Terraform files.",
}


def _write_text(repo_root: Path, relative_path: str, text: str = "placeholder\n") -> None:
    """Write text below a fixture repository root."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_yaml(repo_root: Path, relative_path: str, data: dict[str, Any]) -> None:
    """Write YAML below a fixture repository root."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _copy_schemas(repo_root: Path) -> None:
    """Copy real template-sync schemas into a fixture repository."""
    schemas_dir = repo_root / "schemas"
    schemas_dir.mkdir(parents=True, exist_ok=True)
    for source_path in (CONTRACTS_SCHEMA_PATH, MARKER_SCHEMA_PATH, MANIFEST_SCHEMA_PATH):
        shutil.copyfile(source_path, schemas_dir / source_path.name)


def _run_git(repo_root: Path, *args: str) -> None:
    """Run a git command in ``repo_root`` for validator fixtures."""
    subprocess.run(
        ["git", *args],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )


def _run_validator(
    repo_root: Path, *extra_args: str, script_name: str = SCRIPT_PATH.name
) -> subprocess.CompletedProcess[str]:
    """Run a template-sync validator, defaulting to the aggregate command."""
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH.with_name(script_name)),
            "--repo-root",
            str(repo_root),
            *extra_args,
        ],
        check=False,
        capture_output=True,
        text=True,
    )


def _section_entries(output: str, heading: str) -> set[str]:
    """Return bullet entries rendered under a named output section."""
    entries: set[str] = set()
    in_section = False

    for line in output.splitlines():
        if line and not line.startswith(" ") and line.endswith(":"):
            in_section = line == f"{heading}:"
            continue
        if in_section and line.startswith("  - "):
            entries.add(line.removeprefix("  - ").strip())
    return entries


def test_retained_instruction_catalog_bytes_match(monkeypatch: MonkeyPatch) -> None:
    """Check the deployed pair in the retained downstream pytest gate."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    fixed_inputs = (
        validator.validate_marker.DEFAULT_MARKER_PATH,
        validator.validate_marker.DEFAULT_MANIFEST_PATH,
        validator.validate_marker.DEFAULT_MARKER_SCHEMA_PATH,
        validator.validate_marker.DEFAULT_MANIFEST_SCHEMA_PATH,
    )
    validator.instruction_contract_core.refuse_misspelled_inputs(REPO_ROOT, fixed_inputs)
    marker_path, manifest_path, marker_schema_path, manifest_schema_path = (
        validator.validate_marker.resolve_repo_path(REPO_ROOT, relative_path)
        for relative_path in fixed_inputs
    )
    profile = validator.validate_instruction_contracts.load_marker_instruction_profile(REPO_ROOT)
    if profile is not None and profile["context"] == "upstream-template":
        pytest.skip("Live catalog comparison is inactive in the upstream profile.")
    if not marker_path.exists():
        assert (
            profile is None or profile["context"] != "downstream"
        ), "The downstream profile requires its marker before live catalog comparison."
        pytest.skip("No configured downstream marker; live catalog comparison is inactive.")
    assert marker_path.is_file(), (
        "Live catalog comparison requires a regular marker: "
        f"{validator.validate_marker.DEFAULT_MARKER_PATH}."
    )
    modules, mappings = validator.load_validated_manifest_context(
        REPO_ROOT, manifest_path, manifest_schema_path
    )
    included_modules, _, _, _, _ = validator.load_validated_marker_context(
        REPO_ROOT, marker_path, marker_schema_path, modules
    )
    comparison = validator.compare_instruction_catalogs(REPO_ROOT, mappings, included_modules)
    if not comparison.applicable:
        pytest.skip("The configured downstream selection excludes one or both catalogs.")
    assert not comparison.failures, "\n".join(comparison.failures)


def _prepare_live_catalog_input_guard(repo_root: Path, monkeypatch: MonkeyPatch) -> Any:
    """Create indexed fixed inputs and fail if the consumer reaches profile reads."""
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for relative_path in (
        ".template-sync/marker.yml",
        ".template-sync/manifest.yml",
        "schemas/template-sync-marker.schema.json",
        "schemas/template-sync-manifest.schema.json",
    ):
        _write_text(repo_root, relative_path)
    _run_git(repo_root, "init", "--quiet")
    _run_git(repo_root, "add", "--", ".template-sync", "schemas")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")

    def refuse_profile_read(_repo_root: Path) -> None:
        raise AssertionError("Unsafe fixed input reached profile reading or mode selection.")

    monkeypatch.setattr(
        validator.validate_instruction_contracts,
        "load_marker_instruction_profile",
        refuse_profile_read,
    )
    monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", repo_root)
    return validator


@pytest.mark.parametrize("hazard", ["symlink", "filesystem", "index"])
@pytest.mark.parametrize(
    "relative_path",
    [
        ".template-sync/marker.yml",
        ".template-sync/manifest.yml",
        "schemas/template-sync-marker.schema.json",
        "schemas/template-sync-manifest.schema.json",
    ],
)
def test_live_catalog_comparison_preflights_fixed_inputs(
    tmp_path: Path, monkeypatch: MonkeyPatch, relative_path: str, hazard: str
) -> None:
    """Reject each unsafe input before profile reads or marker-based inactivity."""
    validator = _prepare_live_catalog_input_guard(tmp_path, monkeypatch)
    source = tmp_path / relative_path
    variant = source.with_name(source.name.title())
    if hazard == "symlink":
        external = tmp_path.parent / f"{tmp_path.name}-external-input"
        external.write_bytes(b"unread fixture sentinel\n")
        source.unlink()
        try:
            source.symlink_to(external)
        except (OSError, NotImplementedError) as link_error:
            pytest.skip(f"Native symlink creation is unavailable: {type(link_error).__name__}")
    elif hazard == "filesystem":
        temporary = source.with_name("unused-spelling.tmp")
        source.rename(temporary)
        temporary.rename(variant)
    else:
        blob = subprocess.run(
            ["git", "hash-object", "--", relative_path],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        _run_git(tmp_path, "update-index", "--force-remove", "--", relative_path)
        _run_git(
            tmp_path,
            "update-index",
            "--add",
            "--cacheinfo",
            f"100644,{blob},{variant.relative_to(tmp_path).as_posix()}",
        )
    with pytest.raises(
        validator.instruction_contract_core.InstructionContractValidationError
    ) as error:
        test_retained_instruction_catalog_bytes_match(monkeypatch)
    assert relative_path in str(error.value)
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize("directory", [".template-sync", "schemas"])
def test_live_catalog_comparison_preflights_ancestor_links(
    tmp_path: Path, monkeypatch: MonkeyPatch, directory: str
) -> None:
    """Refuse linked configuration ancestors before any profile/content read."""
    validator = _prepare_live_catalog_input_guard(tmp_path, monkeypatch)
    source = tmp_path / directory
    external = tmp_path.parent / f"{tmp_path.name}-external-directory"
    source.rename(external)
    try:
        source.symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError) as link_error:
        pytest.skip(f"Native symlink creation is unavailable: {type(link_error).__name__}")
    with pytest.raises(
        validator.instruction_contract_core.InstructionContractValidationError
    ) as error:
        test_retained_instruction_catalog_bytes_match(monkeypatch)
    assert directory in str(error.value)
    assert str(external) not in str(error.value)


def test_live_catalog_comparison_refuses_directory_marker(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A present non-file marker must fail instead of selecting legacy inactivity."""
    validator = _prepare_live_catalog_input_guard(tmp_path, monkeypatch)
    marker = tmp_path / ".template-sync/marker.yml"
    marker.unlink()
    marker.mkdir()
    monkeypatch.setattr(
        validator.validate_instruction_contracts,
        "load_marker_instruction_profile",
        lambda _repo_root: None,
    )
    with pytest.raises(AssertionError, match="requires a regular marker"):
        test_retained_instruction_catalog_bytes_match(monkeypatch)


def _manifest() -> dict[str, Any]:
    """Build a schema-valid manifest fixture with retained and excluded modules."""
    return {
        "template_manifest": {
            "version": 2,
            "modules": [
                {"name": name, "description": description}
                for name, description in MODULE_DEFINITIONS.items()
            ],
            "path_mappings": [
                {"pattern": ".template-sync/marker.yml", "requires_all": ["template-sync-support"]},
                {
                    "pattern": ".template-sync/manifest.yml",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": ".template-sync/instruction-contracts.yml",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": ".template-sync/scripts/**",
                    "requires_all": ["template-sync-support"],
                },
                {"pattern": "AGENTS.md", "requires_all": ["agent-instructions"]},
                {"pattern": "README.md", "requires_all": ["baseline"]},
                {"pattern": ".pre-commit-config.yaml", "requires_all": ["baseline"]},
                {"pattern": ".github/dependabot.yml", "requires_all": ["github-platform"]},
                {
                    "pattern": ".github/workflows/data-ci.yml",
                    "requires_all": ["github-actions"],
                    "requires_any": ["yaml", "schema", "template-sync-support"],
                },
                {"pattern": ".github/ISSUE_TEMPLATE/**", "requires_all": ["github-templates"]},
                {
                    "pattern": ".azuredevops/pull_request_template.md",
                    "requires_all": ["azure-devops-collaboration"],
                },
                {
                    "pattern": "docs/azure-devops-support.md",
                    "requires_any": [
                        "azure-devops-platform",
                        "azure-pipelines",
                        "azure-devops-collaboration",
                    ],
                },
                {"pattern": ".yamllint.yml", "requires_all": ["yaml"]},
                {
                    "pattern": "schemas/template-sync-manifest.schema.json",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": "schemas/template-sync-marker.schema.json",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": "schemas/template-sync-instruction-contracts.schema.json",
                    "requires_all": ["template-sync-support"],
                },
                {"pattern": "schemas/**", "requires_all": ["schema"]},
                {"pattern": "templates/powershell/**", "requires_all": ["powershell"]},
                {"pattern": "templates/json/**", "requires_all": ["json"]},
                {"pattern": "pyproject.toml", "requires_all": ["python"]},
                {"pattern": "src/copilot_repo_template/**", "requires_all": ["python"]},
                {"pattern": ".github/workflows/python-ci.yml", "requires_all": ["python"]},
                {"pattern": "modules/**", "requires_all": ["terraform"]},
                {
                    "pattern": "GETTING_STARTED_NEW_REPO.md",
                    "requires_all": ["template-onboarding"],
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
                "downstream_retention": "Downstream repositories keep marker data for syncs.",
            },
        }
    }


def _contracts() -> dict[str, Any]:
    """Build a schema-valid instruction-contract fixture."""
    return {
        "instruction_contracts": [
            {
                "path": "AGENTS.md",
                "requires_modules": ["agent-instructions"],
                "required_headings": ["## GitHub Plugin Usage"],
                "required_phrases": ["Protected Instruction Files"],
            },
            {
                "path": "GEMINI.md",
                "requires_modules": [
                    "agent-instructions",
                    "azure-devops-collaboration",
                ],
                "required_headings": ["## Azure DevOps PR Review Protocol"],
            },
        ]
    }


def _marker(
    included_modules: list[str] | None = None,
    *,
    local_overrides: list[dict[str, str]] | None = None,
    deferred_candidates: list[dict[str, str]] | None = None,
    protected_decisions: list[dict[str, str]] | None = None,
    waivers: list[dict[str, str]] | None = None,
    protected_guide_waivers: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build a schema-valid downstream marker fixture."""
    template_sync: dict[str, Any] = {
        "source_repo": SOURCE_REPO,
        "last_reviewed_template_commit": FULL_SHA,
        "included_modules": included_modules or PARTIAL_MODULES,
    }
    if local_overrides is not None:
        template_sync["local_overrides"] = local_overrides
    if deferred_candidates is not None:
        template_sync["deferred_protected_candidates"] = deferred_candidates
    if protected_decisions is not None:
        template_sync["protected_file_decisions"] = protected_decisions
    if waivers is not None:
        template_sync["instruction_contract_waivers"] = waivers
    if protected_guide_waivers is not None:
        template_sync["protected_guide_contract_waivers"] = protected_guide_waivers
    return {"template_sync": template_sync}


def _write_common_downstream_repo(
    repo_root: Path,
    *,
    marker: dict[str, Any] | None = None,
    readme_text: str = "# Downstream\n",
    precommit_text: str = "repos: []\n",
    agents_text: str = (
        "# Agent Instructions\n\n## Protected Instruction Files\n\n## GitHub Plugin Usage\n"
    ),
) -> None:
    """Write the common retained partial-adoption fixture files."""
    _run_git(repo_root, "init")
    _copy_schemas(repo_root)
    _write_yaml(repo_root, ".template-sync/manifest.yml", _manifest())
    _write_yaml(repo_root, ".template-sync/instruction-contracts.yml", _contracts())
    _write_yaml(repo_root, ".template-sync/marker.yml", marker or _marker())
    _write_text(repo_root, ".template-sync/scripts/validate_marker.py")
    _write_text(repo_root, ".template-sync/scripts/validate_instruction_contracts.py")
    _write_text(repo_root, ".template-sync/scripts/validate_downstream_adoption.py")
    _write_text(repo_root, "AGENTS.md", agents_text)
    _write_text(repo_root, "README.md", readme_text)
    _write_text(repo_root, ".pre-commit-config.yaml", precommit_text)
    _write_text(repo_root, ".github/dependabot.yml", "version: 2\nupdates: []\n")
    _write_text(
        repo_root,
        ".github/workflows/data-ci.yml",
        "name: Data CI\n'on': pull_request\npermissions: {}\njobs: {}\n",
    )
    _write_text(repo_root, ".yamllint.yml", "extends: default\n")
    _write_text(repo_root, "templates/powershell/Example.Tests.ps1")


def _write_retained_catalog_pair(repo_root: Path) -> None:
    """Install equal catalogs with one static, schema-valid placeholder paragraph."""
    _write_common_downstream_repo(
        repo_root, marker=_marker([*PARTIAL_MODULES, "instruction-enforcement"])
    )
    manifest = _manifest()
    manifest["template_manifest"]["modules"].append(
        {"name": "instruction-enforcement", "description": "Instruction enforcement."}
    )
    guide_path = ".github/instructions/yaml.instructions.md"
    manifest["template_manifest"]["path_mappings"].extend(
        [
            {
                "pattern": ".github/instruction-contracts.yml",
                "requires_all": ["agent-instructions", "instruction-enforcement"],
            },
            {
                "pattern": ".github/instruction-profile.yml",
                "requires_all": ["agent-instructions", "instruction-enforcement"],
            },
            {"pattern": guide_path, "requires_all": ["agent-instructions", "yaml"]},
        ]
    )
    _write_yaml(repo_root, ".template-sync/manifest.yml", manifest)
    shutil.copyfile(
        REPO_ROOT / "schemas/instruction-profile.schema.json",
        repo_root / "schemas/instruction-profile.schema.json",
    )
    _write_yaml(
        repo_root,
        ".github/instruction-profile.yml",
        {"version": 1, "mode": "marker", "context": "downstream"},
    )
    paragraph = (
        "Unresolved live adopter-substitution URLs **MUST** use literal `OWNER/REPO`, for example "
        "`https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md`. Authors **MUST NOT** use "
        "`<owner>/<repo>`, `<OWNER>/<REPO>`, or `your-org/your-repo` for that live role. Replace "
        "the token with the adopter's real owner and repository using the retained template "
        "replacement tool or an explicitly reviewed equivalent process, then verify the final "
        "host and rendered URL."
    )
    contracts = _contracts()
    contracts["instruction_contracts"].append(
        {
            "path": guide_path,
            "requires_modules": ["agent-instructions", "yaml"],
            "required_sections": [
                {
                    "heading": "### Live template URL placeholders",
                    "next_heading": "## Conservative YAML Subset",
                    "required_paragraphs": [paragraph],
                }
            ],
        }
    )
    for path in (".github/instruction-contracts.yml", ".template-sync/instruction-contracts.yml"):
        _write_yaml(repo_root, path, contracts)
    _write_text(
        repo_root,
        guide_path,
        f"# YAML Writing Style\n\n### Live template URL placeholders\n\n{paragraph}\n\n## Conservative YAML Subset\n",
    )


def _change_catalog_placeholder(repo_root: Path, relative_path: str) -> None:
    """Change one example paragraph while retaining its schema-bound tokens."""
    catalog = yaml.safe_load((repo_root / relative_path).read_text(encoding="utf-8"))
    paragraphs = catalog["instruction_contracts"][-1]["required_sections"][0]["required_paragraphs"]
    assert "`OWNER/REPO`" in paragraphs[0] and "for example" in paragraphs[0]
    paragraphs[0] = paragraphs[0].replace("for example", "for this revised example", 1)
    _write_yaml(repo_root, relative_path, catalog)


def test_catalog_parity_equal_pair_passes_aggregate(tmp_path: Path) -> None:
    """An active equal pair reaches the actual aggregate command successfully."""
    _write_retained_catalog_pair(tmp_path)
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Retained instruction catalog byte comparison" in result.stdout
    assert "Instruction catalog byte mismatch:" not in result.stdout


@pytest.mark.parametrize(
    "changed_path",
    [".github/instruction-contracts.yml", ".template-sync/instruction-contracts.yml"],
)
def test_catalog_parity_rejects_schema_valid_paragraph_drift(
    tmp_path: Path, monkeypatch: MonkeyPatch, changed_path: str
) -> None:
    """Each independently valid direction must reach equality-specific rejection."""
    _write_retained_catalog_pair(tmp_path)
    _change_catalog_placeholder(tmp_path, changed_path)
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    for relative_path in (
        ".github/instruction-contracts.yml",
        ".template-sync/instruction-contracts.yml",
    ):
        validator.validate_instruction_contracts.load_schema_validated_yaml(
            tmp_path / relative_path,
            tmp_path / "schemas/template-sync-instruction-contracts.schema.json",
            tmp_path,
        )
    result = _run_validator(tmp_path, "--require-marker")
    assert any(
        entry.startswith("Instruction catalog byte mismatch:")
        for entry in _section_entries(result.stdout, "Failures")
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        ".github/instruction-contracts.yml and .template-sync/instruction-contracts.yml"
        in result.stdout
    )


@pytest.mark.parametrize("decision", ["SKIP", "MERGE"])
@pytest.mark.parametrize(
    "changed_path",
    [".github/instruction-contracts.yml", ".template-sync/instruction-contracts.yml"],
)
def test_catalog_parity_content_choices_keep_mismatch_active(
    tmp_path: Path, decision: str, changed_path: str
) -> None:
    """Content decisions on either retained catalog never waive equality."""
    _write_retained_catalog_pair(tmp_path)
    marker_path = tmp_path / ".template-sync/marker.yml"
    marker = yaml.safe_load(marker_path.read_text(encoding="utf-8"))
    marker["template_sync"]["local_overrides"] = [
        {"path": changed_path, "reason": "Fixture content choice.", "default_decision": decision}
    ]
    _write_yaml(tmp_path, ".template-sync/marker.yml", marker)
    _change_catalog_placeholder(tmp_path, changed_path)
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 1, result.stdout + result.stderr
    assert any(
        entry.startswith("Instruction catalog byte mismatch:")
        for entry in _section_entries(result.stdout, "Failures")
    )


def test_catalog_parity_fixed_pair_is_independent_of_contracts_option(tmp_path: Path) -> None:
    """A separate validation catalog cannot redirect the required fixed pair."""
    _write_retained_catalog_pair(tmp_path)
    shutil.copyfile(
        tmp_path / ".template-sync/instruction-contracts.yml", tmp_path / "alternate.yml"
    )
    _change_catalog_placeholder(tmp_path, ".template-sync/instruction-contracts.yml")
    result = _run_validator(tmp_path, "--require-marker", "--contracts", "alternate.yml")
    assert result.returncode == 1, result.stdout + result.stderr
    assert any(
        entry.startswith("Instruction catalog byte mismatch:")
        for entry in _section_entries(result.stdout, "Failures")
    )


@pytest.mark.parametrize(
    "missing_path",
    [".github/instruction-contracts.yml", ".template-sync/instruction-contracts.yml"],
)
def test_catalog_parity_preserves_required_file_failures(tmp_path: Path, missing_path: str) -> None:
    """A required absent catalog is unavailable, not an inactive equality success."""
    _write_retained_catalog_pair(tmp_path)
    (tmp_path / missing_path).unlink()
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 1, result.stdout + result.stderr
    failures = _section_entries(result.stdout, "Failures")
    required_modules = (
        "agent-instructions, instruction-enforcement"
        if missing_path == ".github/instruction-contracts.yml"
        else "template-sync-support"
    )
    assert (
        f"Retained concrete mapped file is missing: {missing_path} "
        f"(requires all: {required_modules})"
    ) in failures
    assert (
        f"Instruction catalog comparison requires a regular contained file: {missing_path}"
        in failures
    )
    assert "Instruction catalog byte mismatch:" not in result.stdout


def test_catalog_parity_excluded_local_catalog_is_inactive(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Deliberate local-catalog exclusion leaves the independently valid CLI usable."""
    _write_retained_catalog_pair(tmp_path)
    marker = yaml.safe_load((tmp_path / ".template-sync/marker.yml").read_text(encoding="utf-8"))
    marker["template_sync"]["included_modules"].remove("instruction-enforcement")
    _write_yaml(tmp_path, ".template-sync/marker.yml", marker)
    (tmp_path / ".github/instruction-contracts.yml").unlink()
    (tmp_path / ".github/instruction-profile.yml").unlink()
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    _, mappings = validator.load_validated_manifest_context(
        tmp_path, tmp_path / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    comparison = validator.compare_instruction_catalogs(tmp_path, mappings, set(PARTIAL_MODULES))
    assert comparison.applicable is False and comparison.failures == ()
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 0, result.stdout + result.stderr


def test_catalog_parity_compares_raw_line_endings(tmp_path: Path) -> None:
    """Schema-equivalent CRLF and LF catalogs are still byte-different."""
    _write_retained_catalog_pair(tmp_path)
    path = tmp_path / ".github/instruction-contracts.yml"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 1, result.stdout + result.stderr
    assert any(
        entry.startswith("Instruction catalog byte mismatch:")
        for entry in _section_entries(result.stdout, "Failures")
    )


def test_catalog_parity_report_renderer_and_exit_agree(
    tmp_path: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    """The actual main path carries one computed mismatch through the report handoff."""
    _write_retained_catalog_pair(tmp_path)
    _change_catalog_placeholder(tmp_path, ".github/instruction-contracts.yml")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    build_report = validator.build_report
    reports: list[Any] = []

    def capture_report(**kwargs: Any) -> Any:
        report = build_report(**kwargs)
        reports.append(report)
        return report

    monkeypatch.setattr(validator, "build_report", capture_report)
    exit_code = validator.main(["--repo-root", str(tmp_path), "--require-marker"])
    output = capsys.readouterr().out
    assert len(reports) == 1 and reports[0].has_failures
    assert len(reports[0].failures) == 1
    failure = reports[0].failures[0]
    assert failure.startswith("Instruction catalog byte mismatch:")
    assert (
        ".github/instruction-contracts.yml and .template-sync/instruction-contracts.yml" in failure
    )
    assert output.count(failure) == 1 and exit_code == 1


@pytest.mark.parametrize("ancestor", [False, True], ids=["file", "ancestor"])
@pytest.mark.parametrize("internal", [False, True], ids=["external", "internal"])
def test_catalog_parity_refuses_symlinks_before_reading(
    tmp_path: Path, monkeypatch: MonkeyPatch, ancestor: bool, internal: bool
) -> None:
    """Reject final and ancestor aliases without opening either catalog."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    modules, mappings = validator.load_validated_manifest_context(
        REPO_ROOT, REPO_ROOT / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    target_root = (repo_root if internal else tmp_path) / "target"
    target_root.mkdir()
    target_file = target_root / "instruction-contracts.yml"
    target_file.write_bytes(b"fixture sentinel\n")
    sync = repo_root / ".template-sync/instruction-contracts.yml"
    sync.parent.mkdir()
    sync.write_bytes(b"fixture sentinel\n")
    if ancestor:
        link, target = repo_root / ".github", target_root
    else:
        (repo_root / ".github").mkdir()
        link, target = repo_root / ".github/instruction-contracts.yml", target_file
    try:
        link.symlink_to(target, target_is_directory=ancestor)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"Native symlink creation is unavailable: {type(error).__name__}")

    def refuse_read(path: Path) -> bytes:
        raise AssertionError(f"An unsafe comparison attempted to read {path.name}")

    monkeypatch.setattr(Path, "read_bytes", refuse_read)
    result = validator.compare_instruction_catalogs(repo_root, mappings, modules)
    assert result.applicable is True and result.failures
    assert link.relative_to(repo_root).as_posix() in result.failures[0]
    assert str(target_root) not in result.failures[0]


@pytest.mark.parametrize("index_only", [False, True], ids=["filesystem", "index"])
@pytest.mark.parametrize(
    "relative_path",
    [".github/instruction-contracts.yml", ".template-sync/instruction-contracts.yml"],
)
def test_catalog_parity_refuses_misspelled_inputs_before_reading(
    tmp_path: Path, monkeypatch: MonkeyPatch, relative_path: str, index_only: bool
) -> None:
    """Refuse physical and own-index variants before opening either catalog."""
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    _write_retained_catalog_pair(tmp_path)
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    _, mappings = validator.load_validated_manifest_context(
        tmp_path, tmp_path / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    source = tmp_path / relative_path
    variant = source.with_name("Instruction-Contracts.yml")
    _run_git(tmp_path, "add", "--", relative_path)
    if index_only:
        blob = subprocess.run(
            ["git", "hash-object", "--", relative_path],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        _run_git(tmp_path, "update-index", "--force-remove", "--", relative_path)
        _run_git(
            tmp_path,
            "update-index",
            "--add",
            "--cacheinfo",
            f"100644,{blob},{variant.relative_to(tmp_path).as_posix()}",
        )
    else:
        temporary = source.with_name("catalog-spelling-temporary.yml")
        assert temporary.parent.resolve().is_relative_to(tmp_path.resolve())
        assert not temporary.exists()
        source.rename(temporary)
        temporary.rename(variant)

    original_read = Path.read_bytes
    reads: list[str] = []

    def refuse_catalog_read(path: Path) -> bytes:
        if path.name.casefold() == "instruction-contracts.yml":
            reads.append(path.name)
            raise AssertionError("A misspelled catalog comparison attempted a read")
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", refuse_catalog_read)
    result = validator.compare_instruction_catalogs(
        tmp_path, mappings, {*PARTIAL_MODULES, "instruction-enforcement"}
    )
    assert result.applicable is True and len(result.failures) == 1
    assert "Incorrect spelling for" in result.failures[0]
    assert variant.relative_to(tmp_path).as_posix() in result.failures[0]
    assert str(tmp_path) not in result.failures[0] and not reads
    aggregate = _run_validator(tmp_path, "--require-marker")
    assert aggregate.returncode == 1
    assert "Incorrect spelling for" in aggregate.stdout + aggregate.stderr


def test_catalog_parity_read_failure_is_safe_and_active(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A read failure is distinct from equality and does not echo exception filenames."""
    _write_retained_catalog_pair(tmp_path)
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    _, mappings = validator.load_validated_manifest_context(
        tmp_path, tmp_path / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    original_read = Path.read_bytes
    private_path = tmp_path / "operator-private/catalog.yml"

    def deny_catalog(path: Path) -> bytes:
        if path == tmp_path / ".github/instruction-contracts.yml":
            raise PermissionError(errno.EACCES, "Permission denied", str(private_path))
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", deny_catalog)
    result = validator.compare_instruction_catalogs(
        tmp_path, mappings, {*PARTIAL_MODULES, "instruction-enforcement"}
    )
    assert result.applicable is True and len(result.failures) == 1
    assert "PermissionError: Permission denied" in result.failures[0]
    assert str(private_path) not in result.failures[0]


def test_upstream_template_without_marker_skips_by_default_and_fails_when_required(
    tmp_path: Path,
) -> None:
    """A missing downstream marker is a no-op unless explicitly required."""
    default_result = _run_validator(tmp_path)
    required_result = _run_validator(tmp_path, "--require-marker")

    assert default_result.returncode == 0, default_result.stderr
    assert "No marker found at .template-sync/marker.yml" in default_result.stdout
    assert "downstream adoption validation skipped" in default_result.stdout
    assert required_result.returncode == 1
    assert "Marker is required but was not found at .template-sync/marker.yml." in (
        required_result.stderr
    )


@pytest.mark.parametrize(
    ("mode", "phrases", "expected_explanations"),
    [
        ("rendered", ["garden notes", "orchard roster"], 1),
        ("structural", ["garden notes", "orchard roster"], 0),
        ("rendered", [], 0),
    ],
    ids=["rendered-phrases", "structural-phrases", "rendered-heading-only"],
)
def test_aggregate_explains_only_missing_rendered_phrases(
    tmp_path: Path, mode: str, phrases: list[str], expected_explanations: int
) -> None:
    """Print the rendered explanation once after missing anchors."""
    if mode == "rendered":
        pytest.importorskip("cmarkgfm")
        pytest.importorskip("html5lib")
    _write_common_downstream_repo(tmp_path)
    profile_schema = REPO_ROOT / "schemas" / "instruction-profile.schema.json"
    shutil.copyfile(profile_schema, tmp_path / "schemas" / profile_schema.name)
    _write_yaml(
        tmp_path,
        ".github/instruction-profile.yml",
        {"version": 1, "mode": "marker", "context": "downstream", "required_phrase_mode": mode},
    )
    contracts = _contracts()
    contracts["instruction_contracts"][0]["required_headings"] = ["## Orchard planning"]
    if phrases:
        contracts["instruction_contracts"][0]["required_phrases"] = phrases
    else:
        del contracts["instruction_contracts"][0]["required_phrases"]
    _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1, result.stderr
    explanation = "A required phrase counts in the structural input or in both live source rows"
    assert result.stdout.count(explanation) == expected_explanations
    failures = _section_entries(result.stdout, "Failures")
    assert any("Orchard planning" in entry for entry in failures)
    for phrase in phrases:
        assert any(phrase in entry for entry in failures)
        if expected_explanations:
            assert result.stdout.index(phrase) < result.stdout.index(explanation)
    assert not any(explanation in entry for entry in failures)


def test_partial_downstream_adoption_without_python_project_files_passes(
    tmp_path: Path,
) -> None:
    """The downstream command does not require excluded Python project surfaces."""
    _write_common_downstream_repo(tmp_path)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stderr
    assert "Downstream adoption validation passed." in result.stdout
    assert "Retained modules:" in result.stdout
    assert "Excluded modules:" in result.stdout

    retained_modules = _section_entries(result.stdout, "Retained modules")
    excluded_modules = _section_entries(result.stdout, "Excluded modules")

    assert "template-sync-support" in retained_modules
    assert "template-sync-support" not in excluded_modules
    assert "python" in excluded_modules
    assert "python" not in retained_modules
    assert not (tmp_path / "pyproject.toml").exists()
    assert not (tmp_path / "src" / "copilot_repo_template").exists()


def test_github_only_downstream_adoption_skips_azure_devops_contract(
    tmp_path: Path,
) -> None:
    """GitHub-only adopters do not need Azure DevOps protocol anchors or files."""
    _write_common_downstream_repo(tmp_path)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stderr
    assert "Downstream adoption validation passed." in result.stdout
    assert not (tmp_path / "GEMINI.md").exists()
    assert not (tmp_path / ".azuredevops").exists()

    retained_modules = _section_entries(result.stdout, "Retained modules")
    excluded_modules = _section_entries(result.stdout, "Excluded modules")

    assert "azure-devops-collaboration" in excluded_modules
    assert "azure-devops-collaboration" not in retained_modules


def test_excluded_module_leftover_is_reported(tmp_path: Path) -> None:
    """Files from excluded modules still fail aggregate validation."""
    _write_common_downstream_repo(tmp_path)
    _write_text(tmp_path, "src/copilot_repo_template/example.py")

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Excluded-module leftover is present" in result.stdout
    assert "src/copilot_repo_template/example.py" in result.stdout


def test_unrecorded_local_path_is_warning_not_failure(tmp_path: Path) -> None:
    """Aggregate adoption validation surfaces local ownership gaps without failing."""
    _write_common_downstream_repo(tmp_path)
    _write_text(tmp_path, "docs/local.md")

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stderr
    assert "Downstream adoption validation passed." in result.stdout
    assert "Warnings:" in result.stdout
    assert (
        "Git-visible path is neither template-managed nor recorded in "
        "template_sync.local_path_ownership: docs/local.md"
    ) in result.stdout


def test_unrecorded_local_path_warnings_are_bounded(tmp_path: Path) -> None:
    """A large unrecorded local path set is capped with a summary remainder line.

    This mirrors the bounded sample validate_marker.py prints
    (``UNRECORDED_LOCAL_PATH_LIMIT`` = 20) so the aggregate adoption report cannot
    flood CI logs in real downstream repositories.
    """
    _write_common_downstream_repo(tmp_path)
    expected_limit = 20
    for index in range(expected_limit + 5):
        _write_text(tmp_path, f"docs/local-{index:02d}.md")

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stderr
    detailed_warnings = result.stdout.count(
        "Git-visible path is neither template-managed nor recorded in "
        "template_sync.local_path_ownership:"
    )
    assert detailed_warnings == expected_limit
    assert "more unrecorded Git-visible local path(s) not shown." in result.stdout


def test_retained_template_sync_helper_scripts_are_required(tmp_path: Path) -> None:
    """Retained template-sync support requires its helper scripts."""
    _write_common_downstream_repo(tmp_path)
    (tmp_path / ".template-sync" / "scripts" / "validate_marker.py").unlink()

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Retained template-sync support file is missing" in result.stdout
    assert ".template-sync/scripts/validate_marker.py" in result.stdout


def test_retained_template_sync_schema_contracts_are_required(tmp_path: Path) -> None:
    """Retained template-sync support requires its runtime schema contracts."""
    _write_common_downstream_repo(tmp_path)
    (tmp_path / "schemas" / "template-sync-instruction-contracts.schema.json").unlink()

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Retained template-sync support file is missing" in result.stdout
    assert "schemas/template-sync-instruction-contracts.schema.json" in result.stdout


@pytest.mark.parametrize(
    ("relative_path", "schema_override"),
    [
        (".template-sync/scripts/validate_marker.py", False),
        ("schemas/template-sync-instruction-contracts.schema.json", True),
    ],
)
def test_retained_template_sync_requires_exact_spelling(
    tmp_path: Path, relative_path: str, schema_override: bool
) -> None:
    """Reject a misspelled retained helper or canonical schema during the adoption check."""
    _write_common_downstream_repo(tmp_path)
    flags = ["--require-marker"]
    supplied_path = tmp_path / relative_path
    if schema_override:
        alternate_schema = "schemas/alternate-contract.schema.json"
        shutil.copyfile(supplied_path, tmp_path / alternate_schema)
        flags.extend(("--contracts-schema", alternate_schema))
    misspelled = supplied_path.with_name(supplied_path.name.capitalize())
    intermediate = supplied_path.with_name("temporary-retained-support-name")
    supplied_path.rename(intermediate).rename(misspelled)

    result = _run_validator(tmp_path, *flags)

    assert result.returncode == 1, result.stdout
    diagnostic = (
        f"Incorrect spelling for {relative_path!r}: found "
        f"{misspelled.relative_to(tmp_path).as_posix()!r}."
    )
    assert diagnostic in result.stderr, result.stdout
    assert "git mv" in result.stderr


def test_template_sync_support_without_schema_keeps_runtime_schemas(tmp_path: Path) -> None:
    """Template sync support does not require the general schema module."""
    retained_modules = [module for module in PARTIAL_MODULES if module != "schema"]
    _write_common_downstream_repo(tmp_path, marker=_marker(retained_modules))

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stderr
    assert "Downstream adoption validation passed." in result.stdout
    retained = _section_entries(result.stdout, "Retained modules")
    excluded = _section_entries(result.stdout, "Excluded modules")
    assert "template-sync-support" in retained
    assert "schema" in excluded
    assert "schema" not in retained


def test_excluded_inline_block_leftover_is_reported(tmp_path: Path) -> None:
    """Retained shared files cannot keep inline blocks for excluded modules."""
    _write_common_downstream_repo(
        tmp_path,
        precommit_text=(
            "repos: []\n"
            "# template-sync: begin python-only\n"
            "# Python hooks were not stripped.\n"
            "# template-sync: end python-only\n"
        ),
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Inline-block consistency" in result.stdout
    assert "python-only remains but requires excluded module(s): python" in result.stdout


def test_inline_block_structural_error_reports_location_once(tmp_path: Path) -> None:
    """A structural inline-block error renders its path:line location only once."""
    _write_common_downstream_repo(
        tmp_path,
        readme_text=(
            "# Downstream\n"
            "\n"
            "<!-- template-sync: begin python-reference-only -->\n"
            "Unterminated inline block.\n"
        ),
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    consistency_lines = [
        line for line in result.stdout.splitlines() if "Inline-block consistency:" in line
    ]
    assert consistency_lines, result.stdout
    failure_line = consistency_lines[0]
    assert failure_line.count("README.md") == 1, failure_line
    assert "Unclosed template-sync inline marker: python-reference-only" in failure_line


def test_fenced_inline_block_example_in_markdown_is_not_reported(
    tmp_path: Path,
) -> None:
    """Downstream inline-block validation ignores fenced Markdown examples."""
    _write_common_downstream_repo(
        tmp_path,
        readme_text=(
            "# Downstream\n\n"
            "```markdown\n"
            "<!-- template-sync: begin python-reference-only -->\n"
            "Example marker only.\n"
            "<!-- template-sync: end python-reference-only -->\n"
            "```\n"
        ),
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stdout
    assert "python-reference-only remains" not in result.stdout


def test_or_group_inline_block_is_valid_when_any_member_module_retained(
    tmp_path: Path,
) -> None:
    """An OR-retention (ANY) inline block is not flagged while any member is retained.

    ``PARTIAL_MODULES`` excludes ``python`` but keeps ``baseline``, so the
    ``pip-dependencies-only`` OR-group block is correctly retained. A naive AND
    check would flag it as requiring the excluded ``python`` module.
    """
    _write_common_downstream_repo(
        tmp_path,
        readme_text=(
            "# Downstream\n\n"
            "<!-- template-sync: begin pip-dependencies-only -->\n"
            "Baseline runner dependency guidance.\n"
            "<!-- template-sync: end pip-dependencies-only -->\n"
        ),
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stdout
    assert "pip-dependencies-only" not in result.stdout


def test_azure_guide_or_group_inline_block_is_reported_without_azure_modules(
    tmp_path: Path,
) -> None:
    """GitHub-only adopters must not retain Azure guide reference blocks."""
    _write_common_downstream_repo(
        tmp_path,
        readme_text=(
            "# Downstream\n\n"
            "<!-- template-sync: begin azure-devops-guide-reference-only -->\n"
            "See [Azure guide](docs/azure-devops-support.md).\n"
            "<!-- template-sync: end azure-devops-guide-reference-only -->\n"
        ),
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "azure-devops-guide-reference-only remains" in result.stdout
    assert "at least one of the excluded module(s)" in result.stdout


def test_azure_guide_or_group_inline_block_is_valid_when_one_azure_module_retained(
    tmp_path: Path,
) -> None:
    """The Azure guide marker is valid while any Azure host module is retained."""
    retained_modules = [*PARTIAL_MODULES, "azure-pipelines"]
    _write_common_downstream_repo(
        tmp_path,
        marker=_marker(retained_modules),
        readme_text=(
            "# Downstream\n\n"
            "<!-- template-sync: begin azure-devops-guide-reference-only -->\n"
            "See [Azure guide](docs/azure-devops-support.md).\n"
            "<!-- template-sync: end azure-devops-guide-reference-only -->\n"
        ),
    )
    _write_text(tmp_path, "docs/azure-devops-support.md", "# Azure DevOps Services Support\n")

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stdout
    assert "azure-devops-guide-reference-only" not in result.stdout


@pytest.mark.parametrize(
    "link",
    [
        "[Azure guide](docs/azure-devops-support.md)",
        '[Azure guide](docs/azure-devops-support.md\n "Azure guide")',
        '[Azure guide](docs/azure-devops-support.md "Azure\nguide")',
        '[Azure guide]:\n docs/azure-devops-support.md\n "Azure guide"',
    ],
)
def test_github_only_downstream_adoption_reports_unguarded_azure_guide_link(
    tmp_path: Path,
    link: str,
) -> None:
    """GitHub-only adopters cannot keep unguarded relative links to the Azure guide."""
    _write_common_downstream_repo(
        tmp_path,
        readme_text="# Downstream\n\n" + link + "\n",
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Retained Markdown relative link targets excluded module(s)" in result.stdout
    assert "README.md:3: docs/azure-devops-support.md -> docs/azure-devops-support.md" in (
        result.stdout
    )


def test_retained_markdown_relative_link_to_excluded_module_is_reported(
    tmp_path: Path,
) -> None:
    """Retained Markdown files cannot link relatively to excluded template modules."""
    _write_common_downstream_repo(
        tmp_path,
        readme_text="# Downstream\n\nSee [JSON starter](templates/json/example.json).\n",
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Retained Markdown relative link targets excluded module(s)" in result.stdout
    assert "README.md:3: templates/json/example.json -> templates/json/example.json" in (
        result.stdout
    )


def test_markdown_reference_filters_match_explicit_basename_rules(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Both validator branches select the specified names and preserve relation checks."""
    _write_common_downstream_repo(tmp_path)
    names = ("docs/..md", "docs/GUIDE.MD", "docs/.md", "docs/a.md.bak", "rules/..mdc")
    local_path = "docs/local.MDC"
    excluded_path = "docs/excluded.MD"
    target = "templates/json/example.json"
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].extend(
        [
            *({"pattern": name, "requires_all": ["baseline"]} for name in (*names, local_path)),
            {"pattern": excluded_path, "requires_all": ["json"]},
        ]
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    for name in (*names, local_path, excluded_path):
        _write_text(tmp_path, name, f"[Excluded target](../{target})\n")

    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    _, mappings = validator.load_validated_manifest_context(
        tmp_path, tmp_path / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    included = set(PARTIAL_MODULES)
    overrides = (
        validator.validate_marker.LocalOverride(
            local_path, "Local review", "SKIP", is_directory=False
        ),
    )
    seen: list[str] = []
    matcher = validator.has_file_extension

    def record_extension(name: str, endings: Collection[str]) -> bool:
        seen.append(name)
        return cast(bool, matcher(name, endings))

    monkeypatch.setattr(validator, "has_file_extension", record_extension)
    retained = validator.validate_retained_markdown_links(
        tmp_path, (*names, local_path, excluded_path), mappings, included, overrides
    )
    assert seen == [*names, local_path, excluded_path]

    def protected_paths(included_modules: set[str]) -> list[str]:
        seen.clear()
        matches: list[str] = []
        for name in (*names, excluded_path):
            obligation = validator.validate_instruction_contracts.ProtectedGuideReferenceObligation(
                key="reference-" + name,
                path=name,
                reference_kind="markdown-relative-link",
                target_modules=("json",),
                target_path=target,
                tokens=(),
            )
            findings = validator.protected_guide_markdown_reference_findings(
                repo_root=tmp_path,
                obligation=obligation,
                mappings=mappings,
                included_modules=included_modules,
            )
            matches.extend(finding.path for finding in findings)
        assert seen == [*names, excluded_path]
        return matches

    expected = ["docs/..md", "docs/GUIDE.MD", "rules/..mdc"]
    assert [failure.path for failure in retained] == expected
    assert all(failure.target_path == target for failure in retained)
    assert protected_paths(included) == expected
    assert protected_paths(included | {"json"}) == []


def test_aggregate_protected_reference_reads_admitted_uppercase_guide(tmp_path: Path) -> None:
    """A retained catalog obligation reaches the actual uppercase Markdown guide."""
    _write_common_downstream_repo(tmp_path)
    path = ".github/instructions/GUIDE.MD"
    target = "templates/json/example.json"
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {"pattern": path, "requires_all": ["agent-instructions"]}
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    _write_text(tmp_path, path, f"[Excluded target](../../{target})\n")
    contracts = _contracts()
    contracts["protected_guide_reference_obligations"] = [
        {
            "key": "uppercase-guide-json-reference",
            "path": path,
            "reference_kind": "markdown-relative-link",
            "target_path": target,
            "target_modules": ["json"],
        }
    ]
    _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Protected guide reference requires owner review" in result.stdout
    assert f"{path}:1: uppercase-guide-json-reference" in result.stdout


@pytest.mark.parametrize(
    "output_view", ("record", "plain-report", "escaped-utf8-report", "escaped-ascii-report")
)
def test_retained_markdown_source_read_failure(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    output_view: str,
) -> None:
    """Classify a source read failure separately and continue collecting real links."""
    _write_common_downstream_repo(
        tmp_path,
        readme_text="# Downstream\n\nSee [JSON starter](templates/json/example.json).\n",
    )
    escaped = output_view.startswith("escaped-")
    fixture_name = "CODE_OF_CONDUCT-é\u2028.md" if escaped else "CODE_OF_CONDUCT.md"
    manifest = _manifest()
    pattern = "CODE_OF_CONDUCT-*.md" if escaped else fixture_name
    manifest["template_manifest"]["path_mappings"].append(
        {"pattern": pattern, "requires_all": ["baseline"]}
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    _write_text(tmp_path, fixture_name, "# Code of Conduct\n")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    _, mappings = validator.load_validated_manifest_context(
        tmp_path, tmp_path / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    sources = (fixture_name, "README.md")
    modules = set(PARTIAL_MODULES)
    baseline = validator.validate_retained_markdown_links(tmp_path, sources, mappings, modules, ())
    assert [failure.path for failure in baseline] == ["README.md"]

    read_targets: Callable[[Path], tuple[tuple[int, str], ...]] = (
        validator.markdown_link_targets_outside_fences
    )

    def read_markdown_source(path: Path) -> tuple[tuple[int, str], ...]:
        """Fail only the selected retained source read."""
        if path == tmp_path / fixture_name:
            raise PermissionError(13, "Permission denied", "C:/private-example/source.md")
        return read_targets(path)

    monkeypatch.setattr(validator, "markdown_link_targets_outside_fences", read_markdown_source)

    if output_view == "record":
        read_failure, link_failure = validator.validate_retained_markdown_links(
            tmp_path, sources, mappings, modules, ()
        )
        assert read_failure.source_read_error == "PermissionError: Permission denied"
        assert (read_failure.path, read_failure.line_number, read_failure.target) == (
            fixture_name,
            0,
            "<unreadable>",
        )
        assert read_failure.target_path == (
            "Unable to read retained Markdown file: PermissionError: Permission denied"
        )
        assert link_failure.path == "README.md"
        assert link_failure.source_read_error is None
        return

    native_open = Path.open
    reason = "one\ntwo\x1b[31m\t\\tail é" if escaped else "Permission denied"

    def open_fixture(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if path == tmp_path / fixture_name and mode == "rb":
            raise PermissionError(13, reason, "C:/private-example/source.md")
        return native_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_fixture)
    encoding = "ascii" if output_view == "escaped-ascii-report" else "utf-8"
    with (
        BytesIO() as buffer,
        TextIOWrapper(buffer, encoding=encoding, write_through=True) as stdout,
    ):
        with monkeypatch.context() as capture:
            capture.setattr(sys, "stdout", stdout)
            assert validator.main(["--repo-root", str(tmp_path), "--require-marker"]) == 1
        output = buffer.getvalue().decode(encoding)
    failures = _section_entries(output, "Failures")
    read_prefix = "Retained Markdown source read failed: "
    accent = r"\xe9" if encoding == "ascii" else "é"
    read_entry = read_prefix + (
        rf"CODE_OF_CONDUCT-{accent}\u2028.md: PermissionError: one\x0atwo\x1b[31m\x09\\tail {accent}"
        if escaped
        else "CODE_OF_CONDUCT.md: PermissionError: Permission denied"
    )
    read_rows = [line for line in output.splitlines() if line.startswith(f"  - {read_prefix}")]
    assert read_rows == [f"  - {read_entry}"]
    assert "C:/private-example/source.md" not in output
    assert failures == {
        read_entry,
        (
            "Retained Markdown relative link targets excluded module(s): "
            "README.md:3: templates/json/example.json -> templates/json/example.json (requires all: json)"
        ),
    }


def test_markdown_link_target_sentinel_is_still_a_link(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture[str],
) -> None:
    """A link target that matches the legacy sentinel remains a link."""
    _write_common_downstream_repo(
        tmp_path,
        readme_text="# Downstream\n\nSee [JSON starter](templates/json/example.json).\n",
    )
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    validate_links = validator.validate_retained_markdown_links

    def replace_target(*args: Any, **kwargs: Any) -> tuple[Any, ...]:
        """Change one genuine link's display target without altering its category."""
        link_failures = validate_links(*args, **kwargs)
        assert all(failure.source_read_error is None for failure in link_failures)
        return tuple(replace(failure, target="<unreadable>") for failure in link_failures)

    monkeypatch.setattr(validator, "validate_retained_markdown_links", replace_target)

    assert validator.main(["--repo-root", str(tmp_path), "--require-marker"]) == 1
    failures = _section_entries(capsys.readouterr().out, "Failures")
    assert any(
        entry.startswith("Retained Markdown relative link targets excluded module(s): ")
        and "README.md:3: <unreadable> -> templates/json/example.json" in entry
        for entry in failures
    )
    assert not any(entry.startswith("Retained Markdown source read failed:") for entry in failures)


@pytest.mark.parametrize("override", [None, "SKIP", "MERGE"])
@pytest.mark.parametrize(
    "source_state",
    [
        "under-limit",
        "at-limit",
        "over-limit",
        "invalid-utf8",
        "utf16",
        "utf16-le",
        "utf16-be",
        "literal-nul",
        "missing",
        "directory",
    ],
)
def test_retained_markdown_source_uses_one_bounded_read(
    tmp_path: Path, monkeypatch: MonkeyPatch, override: str | None, source_state: str
) -> None:
    """Share the bounded source read and continue scanning later sources."""
    source = "A.md"
    target = ".github/instructions/fixture.instructions.md"
    contents = (
        "<!-- template-sync: begin json-only -->\n"
        "Retained fixture.\n"
        "<!-- template-sync: end json-only -->\n\n"
        f"[Target]({target})\n\n"
    )
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    limit = 1_048_576
    assert validator.instruction_contract_core.MAXIMUM_INPUT_BYTES == limit
    native_open = Path.open
    source_opens = 0

    def open_fixture(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        nonlocal source_opens
        if path == tmp_path / source:
            source_opens += 1
            assert mode == "rb"
        return native_open(path, mode, *args, **kwargs)

    if source_state == "directory":
        (tmp_path / source).mkdir()
    elif source_state != "missing":
        payload = contents.encode()
        if source_state == "invalid-utf8":
            payload += b"\xff"
        elif source_state in {"utf16", "utf16-le", "utf16-be"}:
            payload = contents.encode(source_state.replace("utf16", "utf-16"))
        elif source_state == "literal-nul":
            payload += b"\0"
        else:
            delta = {"under-limit": -1, "at-limit": 0, "over-limit": 1}[source_state]
            payload += b" " * (limit + delta - len(payload))
        (tmp_path / source).write_bytes(payload)
    _write_text(tmp_path, "B.md", "[Excluded](templates/json/fixture.json)\n")
    monkeypatch.setattr(Path, "open", open_fixture)

    rows = (
        ("*.md", "baseline"),
        (target, "baseline"),
        ("templates/json/**", "json"),
    )
    mappings = tuple(
        validator.ManifestMapping(pattern, frozenset({module}), frozenset())
        for pattern, module in rows
    )
    overrides = (
        ()
        if override is None
        else (
            validator.validate_marker.LocalOverride(
                source, override, "Fixture local decision.", is_directory=False
            ),
        )
    )
    inline_failures, link_failures, pending_targets = validator.scan_adoption_sources(
        tmp_path, (source, "B.md"), mappings, {"baseline"}, overrides
    )
    assert source_opens == (0 if source_state in {"missing", "directory"} else 1)
    assert link_failures[-1].path == "B.md"
    assert link_failures[-1].target_path == "templates/json/fixture.json"
    assert link_failures[-1].source_read_error is None
    if source_state in {"under-limit", "at-limit"}:
        assert [finding.path for finding in inline_failures] == [source]
        assert [finding.target_path for finding in pending_targets] == [target]
        assert len(link_failures) == 1
    else:
        assert not inline_failures
        assert not pending_targets
        assert len(link_failures) == 2
        assert link_failures[0].path == source
        assert link_failures[0].source_read_error
        if source_state in {"utf16-le", "utf16-be", "literal-nul"}:
            assert (
                link_failures[0].source_read_error == "Retained Markdown contains a NUL character."
            )


def test_selected_inventory_streams_exact_paths_and_directory_boundaries(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Keep matched paths across many records and reject incomplete inventory."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    import_module("validate_downstream_adoption")
    inventory_module = import_module("selected_link_inventory")
    exact = ".github/instructions/Résumé"
    directory = ".cursor/rules/dotted.dir"
    inventory = inventory_module.SelectedInventory({exact}, {directory})
    sibling = f"{directory}-other/file.mdc"
    long_child = f"{directory}/" + "a" * 240
    inventory.consume(b"? " + os.fsencode(sibling) + b"\0")
    inventory.consume(b"H " + os.fsencode(exact + "/child") + b"\0")
    assert not inventory.finish()
    for number in range(512):
        paths = [f"vendors/fixture-{number}-{item:03d}.txt" for item in range(180)]
        inventory.consume(b"\0".join(b"? " + os.fsencode(path) for path in paths) + b"\0")
    encoded = b"H " + os.fsencode(exact)
    inventory.consume(encoded[:13])
    inventory.consume(encoded[13:] + b"\0H " + os.fsencode(long_child))
    with pytest.raises(ValueError, match="terminated"):
        inventory.finish()
    inventory.consume(b"\0")
    assert inventory.finish() == {exact, directory}
    with pytest.raises(ValueError, match="empty path record"):
        inventory.consume(b"\0")


def test_selected_inventory_distinguishes_exact_entries_from_directory_children(
    monkeypatch: MonkeyPatch,
) -> None:
    """Resolve legacy and descendant-only requests independently for the same path."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    import_module("validate_downstream_adoption")
    inventory_module = import_module("selected_link_inventory")
    directory = ".github/instructions/Résumé"
    strict_request = directory + "/"
    inventory = inventory_module.SelectedInventory(set(), {directory, strict_request})

    inventory.consume(b"? " + (directory + "-sibling/child.txt").encode() + b"\0")
    inventory.consume(b"? " + (strict_request + "opaque/").encode() + b"\0")
    inventory.consume(b"? " + strict_request.encode() + b"\0")
    assert not inventory.finish()
    inventory.consume(b"H " + directory.encode() + b"\0")
    assert inventory.finish() == {directory}
    inventory.consume(b"H " + (strict_request + "nested/child.txt").encode() + b"\0")
    assert inventory.finish() == {directory, strict_request}


@pytest.mark.parametrize(
    "record",
    [
        b"/example.md",
        b"docs//example.md",
        b"./example.md",
        b"docs/../example.md",
        b"docs/example.md/",
        b"docs/" + b"x" * 128 + b"/./example.md",
    ],
    ids=["rooted", "empty", "dot", "dot-dot", "trailing-slash", "beyond-matching-prefix"],
)
def test_selected_inventory_rejects_invalid_components_across_chunks(
    monkeypatch: MonkeyPatch, record: bytes
) -> None:
    """Reject a complete malformed record regardless of how it spans input chunks."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    import_module("validate_downstream_adoption")
    inventory_module = import_module("selected_link_inventory")
    framed = b"H " + record + b"\0"
    for split in range(len(framed) + 1):
        inventory = inventory_module.SelectedInventory(set(), {"docs"})
        with pytest.raises(ValueError, match="invalid path component"):
            inventory.consume(framed[:split])
            inventory.consume(framed[split:])


@pytest.mark.parametrize("record", [b"H", b"H ", b"? "])
def test_selected_inventory_rejects_unterminated_tags(
    monkeypatch: MonkeyPatch, record: bytes
) -> None:
    """A record that stops at or inside the tag has not completed."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    import_module("validate_downstream_adoption")
    inventory_cls = import_module("selected_link_inventory").SelectedInventory
    inventory = inventory_cls({"readme.md"}, set())

    inventory.consume(record)

    with pytest.raises(ValueError, match="terminated"):
        inventory.finish()


@pytest.mark.parametrize(
    ("record", "diagnostic"),
    [
        (b"H\0", "incomplete path status tag"),
        (b"H/readme.md\0", "invalid path status tag"),
        (b"X readme.md\0", "invalid path status tag"),
        (b"? \0", "empty path record"),
        (b"? docs//\0", "invalid path component"),
        (b"? docs/../\0", "invalid path component"),
    ],
)
def test_selected_inventory_rejects_malformed_tags_and_opaque_paths(
    monkeypatch: MonkeyPatch, record: bytes, diagnostic: str
) -> None:
    """Never reinterpret a malformed tag or directory record as file evidence."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    import_module("validate_downstream_adoption")
    inventory_cls = import_module("selected_link_inventory").SelectedInventory

    for split in range(len(record) + 1):
        inventory = inventory_cls({"readme.md"}, {"docs"})
        with pytest.raises(ValueError, match=diagnostic):
            inventory.consume(record[:split])
            inventory.consume(record[split:])


def test_selected_inventory_ignores_opaque_untracked_directories_across_chunks(
    monkeypatch: MonkeyPatch,
) -> None:
    """Classify the full record while retaining only the requested matching prefix."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    import_module("validate_downstream_adoption")
    inventory_cls = import_module("selected_link_inventory").SelectedInventory
    records = (
        b"? docs/nested/\0? older/" + b"x" * 220 + b"/\0H  prefixed.md\0S skip.md\0M staged.md\0"
    )
    for split in range(len(records) + 1):
        inventory = inventory_cls(
            {"docs/nested", " prefixed.md", "skip.md", "staged.md"}, {"docs", "older"}
        )
        inventory.consume(records[:split])
        inventory.consume(records[split:])

        assert inventory.finish() == {" prefixed.md", "skip.md", "staged.md"}


def test_selected_inventory_accepts_real_nested_repository_entries(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A legitimate untracked embedded repo is neither fatal nor a reported child."""
    _run_git(tmp_path, "init")
    nested = tmp_path / "docs" / "nested"
    nested.mkdir(parents=True)
    _run_git(nested, "init")
    _write_text(nested, "README.md")
    _write_text(tmp_path, "visible.md")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    paths = {"visible.md", "docs/nested", "docs/nested/README.md"}

    assert validator.selected_git_paths(tmp_path, paths, {"docs"}) == {"visible.md"}


@pytest.mark.parametrize("failure", ["wrong-root", "relative-root", "nonzero-exit", "unterminated"])
def test_selected_inventory_rejects_unverified_process_output(
    tmp_path: Path, monkeypatch: MonkeyPatch, failure: str
) -> None:
    """Require the right worktree and a complete successful Git inventory."""
    _run_git(tmp_path, "init")
    target = ".github/instructions/fixture.instructions.md"
    _write_text(tmp_path, target)
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    core = validator.instruction_contract_core
    assert validator.selected_git_paths(tmp_path, {target}, set()) == {target}
    if failure == "wrong-root":
        with pytest.raises(core.InstructionContractValidationError, match="validation root"):
            validator.selected_git_paths(tmp_path / ".github", {target}, set())
        return
    native: Callable[..., bytes] = core.run_bounded_git

    def inventory_result(root: Path, args: list[str], **kwargs: Any) -> bytes:
        if failure == "relative-root" and "rev-parse" in args:
            return b".\n"
        if "ls-files" not in args:
            return native(root, args, **kwargs)
        if failure == "nonzero-exit":
            return native(root, ["rev-parse", "--verify", "refs/heads/absent-fixture"], **kwargs)
        receive = kwargs["receive_stdout"]
        receive(b"H " + os.fsencode(target) + b"\0")
        receive(b"? incomplete-fixture-record")
        return b""

    monkeypatch.setattr(core, "run_bounded_git", inventory_result)
    if failure == "relative-root":
        monkeypatch.chdir(tmp_path)
    expected = {
        "relative-root": "invalid validation root",
        "nonzero-exit": "could not verify the requested",
        "unterminated": "terminated",
    }
    with pytest.raises(core.InstructionContractValidationError, match=expected[failure]):
        validator.selected_git_paths(tmp_path, {target}, set())


def test_selected_inventory_rejects_success_with_diagnostics(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Treat warnings as incomplete selected output even with a successful exit."""
    _run_git(tmp_path, "init")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    core = validator.instruction_contract_core
    native = subprocess.Popen
    fixture = (
        "import sys\n"
        "sys.stdout.buffer.write(b'? fixture.md\\0')\n"
        "sys.stderr.write('warning: fixture could not read part of the tree\\n')\n"
    )

    def run_inventory_fixture(
        command: list[str], **kwargs: Any
    ) -> subprocess.Popen[str] | subprocess.Popen[bytes]:
        if "ls-files" in command:
            command = [sys.executable, "-I", "-c", fixture]
        return native(command, **kwargs)

    monkeypatch.setattr(core.subprocess, "Popen", run_inventory_fixture)
    assert core.run_bounded_git(tmp_path, ["ls-files", "-t", "-z"]) == b"? fixture.md\0"
    with pytest.raises(
        core.InstructionContractValidationError, match="warning: fixture could not read"
    ):
        validator.selected_git_paths(tmp_path, {"fixture.md"}, set())


@pytest.mark.parametrize("case", ("large-stdout", "large-stderr", "nonzero"))
def test_selected_inventory_keeps_stream_and_capture_limits_separate(
    tmp_path: Path, monkeypatch: MonkeyPatch, case: str
) -> None:
    """Protect the stream, buffered capture, and process error paths through the real runner."""
    _run_git(tmp_path, "init")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    core = validator.instruction_contract_core
    original_popen = subprocess.Popen
    scripts = {
        "large-stdout": (
            "import sys\n"
            "for i in range(10000):\n"
            "    sys.stdout.buffer.write(f'? ignored/{i:05d}'.encode() + b'x' * 100 + b'\\0')\n"
            "sys.stdout.buffer.write(b'H docs/visible.md\\0')\n"
        ),
        "large-stderr": "import sys; sys.stderr.buffer.write(b'x' * (1024 * 1024 + 1))",
        "nonzero": "import sys; sys.stdout.buffer.write(b'H docs/visible.md\\0'); sys.exit(23)",
    }

    def run_inventory_fixture(
        command: list[str], **kwargs: Any
    ) -> subprocess.Popen[str] | subprocess.Popen[bytes]:
        if "ls-files" in command:
            command = [sys.executable, "-I", "-c", scripts[case]]
        return original_popen(command, **kwargs)

    monkeypatch.setattr(core.subprocess, "Popen", run_inventory_fixture)
    if case == "large-stdout":
        assert validator.selected_git_paths(tmp_path, {"docs/visible.md"}, {"docs"}) == {
            "docs/visible.md",
            "docs",
        }
        with pytest.raises(core.InstructionContractValidationError, match="one-mebibyte"):
            core.run_bounded_git(tmp_path, ["ls-files", "-z"])
    else:
        reason = "one-mebibyte" if case == "large-stderr" else "exit code 23"
        with pytest.raises(core.InstructionContractValidationError, match=reason):
            validator.selected_git_paths(tmp_path, {"docs/visible.md"}, {"docs"})


def test_protected_directory_links_use_retained_manifest_relations(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Use both protected roots, a broad row, and the exact suffixless row."""
    source = "README.md"
    suffixless = ".github/instructions/fixture"
    dotted = ".cursor/rules/dotted.dir"
    _write_common_downstream_repo(
        tmp_path,
        readme_text=(
            "# Fixture\n\n"
            "[Guides](.github/instructions/)\n\n"
            "[Rules](/.cursor/rules/)\n\n"
            f"[Dotted]({dotted})\n\n"
            f"[File]({suffixless})\n\n"
            "[Unmapped](.github/instructions/unmapped)\n\n"
            "[Unprotected](.github/workflows)\n\n"
            f"[Remote](https://example.com/{suffixless})\n\n"
            f"```markdown\n[Example]({suffixless})\n```\n"
        ),
    )
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    wanted = {".github/instructions", ".cursor/rules", dotted, suffixless}
    rows = (
        (source, "baseline"),
        (suffixless, "baseline"),
        (".cursor/rules/**", "baseline"),
        (".github/workflows/**", "baseline"),
    )
    mappings = tuple(
        validator.ManifestMapping(pattern, frozenset({module}), frozenset())
        for pattern, module in rows
    )
    inline, excluded, pending = validator.scan_adoption_sources(
        tmp_path, (source,), mappings, {"baseline"}, ()
    )
    assert not inline and not excluded
    assert len(pending) == len(wanted)
    assert {finding.target_path for finding in pending} == wanted

    directories = wanted - {suffixless}
    assert not validator.selected_git_paths(tmp_path, {suffixless}, directories)
    _write_text(tmp_path, f"{suffixless}/child.txt")
    _write_text(tmp_path, f"{dotted}-other/rule.mdc")
    assert validator.selected_git_paths(tmp_path, {suffixless}, directories) == {
        ".github/instructions",
        ".cursor/rules",
    }
    _write_text(tmp_path, f"{dotted}/rule.mdc")
    assert validator.selected_git_paths(tmp_path, {suffixless}, directories) == directories
    (tmp_path / suffixless / "child.txt").unlink()
    (tmp_path / suffixless).rmdir()
    _write_text(tmp_path, suffixless)
    assert validator.selected_git_paths(tmp_path, {suffixless}, directories) == wanted


@pytest.mark.parametrize("source_override", [False, True])
def test_unmapped_instruction_directory_links_preserve_manifest_exclusions(
    tmp_path: Path, source_override: bool
) -> None:
    """Keep the old excluded-target route and require a child for an unmapped target."""
    directory = ".github/instructions"
    excluded_file = f"{directory}/optional.json"
    excluded_directory = f"{directory}/optional"
    missing_directory = f"{directory}/local-guidance"
    modules = [module for module in PARTIAL_MODULES if module != "markdown"]
    overrides = (
        [{"path": "README.md", "default_decision": "SKIP", "reason": "Fixture owns the README."}]
        if source_override
        else []
    )
    _write_common_downstream_repo(
        tmp_path,
        marker=_marker(modules, local_overrides=overrides),
        readme_text=(
            "# Fixture\n\n"
            f"[Excluded file]({excluded_file}/)\n\n"
            f"[Excluded directory]({excluded_directory}/)\n\n"
            f"[Bare path]({missing_directory}#fragment/)\n\n"
            f"[External](https://example.test/{missing_directory}/)\n\n"
            f"[Network](//example.test/{missing_directory}/)\n"
        ),
    )
    cursor_source = ".cursor/rules/fixture.mdc"
    _write_text(
        tmp_path,
        cursor_source,
        f"# Fixture rules\n\n[Local guidance](../../{directory}/./local-guidance%2F#section)\n",
    )
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"] += [
        {"pattern": cursor_source, "requires_all": ["baseline"]},
        {"pattern": f"{directory}/*.instructions.md", "requires_all": ["agent-instructions"]},
        {"pattern": excluded_file, "requires_all": ["json"]},
        {"pattern": f"{excluded_directory}/child.txt", "requires_all": ["json"]},
    ]
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    if source_override:
        marker = _marker(
            modules,
            local_overrides=[
                *overrides,
                {
                    "path": cursor_source,
                    "default_decision": "SKIP",
                    "reason": "Fixture owns its rules.",
                },
            ],
        )
        _write_yaml(tmp_path, ".template-sync/marker.yml", marker)

    result = _run_validator(tmp_path, "--require-marker")
    failures = _section_entries(result.stdout, "Failures")
    absent = [row for row in failures if "targets absent instruction directory" in row]
    excluded = [row for row in failures if "targets excluded module(s)" in row]
    assert result.returncode == 1
    assert len(absent) == 1 and f"{cursor_source}:3:" in absent[0], result.stdout + result.stderr
    assert absent[0].endswith(f" -> {missing_directory}")
    assert len(excluded) == (0 if source_override else 1)
    if excluded:
        assert excluded_file in excluded[0]
    assert len(failures) == len(absent) + len(excluded)


@pytest.mark.parametrize("source_override", [False, True])
def test_unmapped_directory_keeps_raw_git_bytes_and_independent_exclusion(
    tmp_path: Path, source_override: bool
) -> None:
    """A differently encoded child cannot prove an unmapped target is present."""
    prefix = ".github/instructions/local-"
    target = f"{prefix}%FF/"
    _write_common_downstream_repo(
        tmp_path,
        marker=_marker(
            local_overrides=(
                [{"path": "README.md", "default_decision": "SKIP", "reason": "Own the README."}]
                if source_override
                else []
            ),
        ),
        readme_text=f"[Local instructions]({target})\n",
    )
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"] += [
        {
            "pattern": ".github/instructions/*.instructions.md",
            "requires_all": ["agent-instructions"],
        },
        {"pattern": f"{prefix}\ufffd", "requires_all": ["json"]},
    ]
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    blob = subprocess.check_output(
        ["git", "hash-object", "-w", "--stdin"], cwd=tmp_path, input=b"Fixture child\n"
    ).strip()

    def register_child(name: bytes) -> None:
        subprocess.run(
            ["git", "update-index", "-z", "--index-info"],
            input=b"100644 " + blob + b"\t" + prefix.encode() + name + b"/child.txt\0",
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    def verify_report(absent: bool) -> None:
        result = _run_validator(tmp_path, "--require-marker")
        assert result.returncode == int(absent or not source_override), (
            result.stdout + result.stderr
        )
        assert not result.stderr
        rows = _section_entries(result.stdout, "Failures")
        assert len(rows) == int(absent) + int(not source_override)
        assert sum(
            "targets absent instruction directory" in row and target in row for row in rows
        ) == int(absent)
        assert sum("targets excluded module(s)" in row and target in row for row in rows) == int(
            not source_override
        )

    register_child(b"\xef\xbf\xbd")
    verify_report(absent=True)
    register_child(b"\xff")
    verify_report(absent=False)


@pytest.mark.parametrize("retain_namespace", [False, True])
def test_unmapped_directory_link_requires_retained_namespace_and_agent_instructions(
    tmp_path: Path, monkeypatch: MonkeyPatch, retain_namespace: bool
) -> None:
    """Leave the link alone when either prerequisite for this check is absent."""
    source = "README.md"
    target = ".github/instructions/local-guidance/"
    content = f"[Local instructions]({target})\n"
    _write_text(tmp_path, source, content)
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    mappings = (
        validator.ManifestMapping(source, frozenset({"baseline"}), frozenset()),
        validator.ManifestMapping(
            ".github/instructions/*.instructions.md",
            frozenset({"baseline" if retain_namespace else "json"}),
            frozenset(),
        ),
    )
    modules = {"baseline"} if retain_namespace else {"baseline", "agent-instructions"}

    inline, failures, pending = validator.scan_adoption_sources(
        tmp_path, (source,), mappings, modules, ()
    )

    assert not inline and not failures and not pending


def test_incomplete_git_inventory_cannot_report_unmapped_directory_absent(
    tmp_path: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    """Report the interrupted inventory even when it already emitted a candidate child."""
    target = ".github/instructions/local-guidance"
    _write_common_downstream_repo(tmp_path, readme_text=f"[Local guidance]({target}/)\n")
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {
            "pattern": ".github/instructions/*.instructions.md",
            "requires_all": ["agent-instructions"],
        }
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    selected: Callable[[Path, set[str], set[str]], set[str]] = validator.selected_git_paths
    native: Callable[..., bytes] = validator.instruction_contract_core.run_bounded_git

    def partial_inventory(root: Path, arguments: list[str], **kwargs: Any) -> bytes:
        if "ls-files" in arguments:
            receive = kwargs["receive_stdout"]
            receive(f"H {target}/child.txt".encode() + b"\0H unframed")
            return b""
        return native(root, arguments, **kwargs)

    def selected_paths(root: Path, files: set[str], directories: set[str]) -> set[str]:
        if target + "/" not in directories:
            return selected(root, files, directories)
        with monkeypatch.context() as scoped:
            scoped.setattr(
                validator.instruction_contract_core, "run_bounded_git", partial_inventory
            )
            return selected(root, files, directories)

    monkeypatch.setattr(validator, "selected_git_paths", selected_paths)
    assert validator.main(["--repo-root", str(tmp_path), "--require-marker"]) == 1
    failures = _section_entries(capsys.readouterr().out, "Failures")
    assert len(failures) == 1
    assert next(iter(failures)).startswith("Retained Markdown Git inventory failed:")
    assert not any("targets absent instruction directory" in row for row in failures)


@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["plain", "initial-bom"])
@pytest.mark.parametrize("link_view", ["fenced", "live", "local-override"])
def test_aggregate_link_fences_preserve_live_rows_after_initial_bom(
    tmp_path: Path, bom: str, link_view: str
) -> None:
    """Check the aggregate validator's retained and excluded link routes."""
    target = "AGENTS.md"
    excluded = "templates/json/example.json"
    links = f"[Retained]({target}) [Excluded]({excluded})"
    fence = chr(96) * 3
    text = f"{bom}{fence}markdown\n{links}\n{fence}\n"
    if link_view != "fenced":
        text += f"\n{links}\n"
    local_overrides = [
        {"path": target, "default_decision": "REMOVE-LOCAL", "reason": "Fixture-only removal."}
    ]
    if link_view == "local-override":
        local_overrides.append(
            {"path": "README.md", "default_decision": "SKIP", "reason": "Fixture source override."}
        )
    marker = _marker(
        [module for module in PARTIAL_MODULES if module != "markdown"],
        local_overrides=local_overrides,
        protected_decisions=[
            {
                "path": target,
                "decision": "REMOVE-LOCAL",
                "reason": "Fixture-only removal.",
                "authorization_basis": "Fixture-only authority.",
                "authorized_scope": "AGENTS.md only.",
            }
        ],
    )
    _write_common_downstream_repo(tmp_path, marker=marker)
    (tmp_path / target).unlink()
    readme = tmp_path / "README.md"
    original = text.encode("utf-8")
    readme.write_bytes(original)

    result = _run_validator(tmp_path, "--require-marker")
    assert readme.read_bytes() == original
    assert result.returncode == (0 if link_view == "fenced" else 1), result.stdout + result.stderr
    assert f"Authorized protected instruction-file removal: {target}" in result.stdout
    failures = _section_entries(result.stdout, "Failures")
    if link_view == "fenced":
        assert not failures
        return
    retained_rows = [row for row in failures if "targets absent protected path" in row]
    assert len(retained_rows) == 1
    assert f"README.md:5: {target} -> {target}" in retained_rows[0]
    excluded_rows = [row for row in failures if "targets excluded module(s)" in row]
    assert len(excluded_rows) == (1 if link_view == "live" else 0)
    assert len(failures) == len(retained_rows) + len(excluded_rows)
    if link_view == "live":
        assert f"README.md:5: {excluded} -> {excluded}" in excluded_rows[0]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize("initial", ["", "\ufeff"], ids=["plain", "initial-bom"])
def test_retained_inline_blocks_keep_fences_and_live_markers_with_optional_bom(
    tmp_path: Path, newline: str, initial: str
) -> None:
    """The shared retained snapshot recognizes a first-line fence for both consumers."""
    _write_common_downstream_repo(tmp_path)
    fence = chr(96) * 3
    lines = [
        f"{initial}{fence}markdown",
        "<!-- template-sync: begin python-only -->",
        "Example only.",
        "<!-- template-sync: end python-only -->",
        fence,
        "",
        "<!-- template-sync: begin json-only -->",
        "Live excluded block.",
        "<!-- template-sync: end json-only -->",
    ]
    original = (newline.join(lines) + newline).encode("utf-8")
    readme = tmp_path / "README.md"
    readme.write_bytes(original)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1, result.stdout + result.stderr
    assert readme.read_bytes() == original
    failures = _section_entries(result.stdout, "Failures")
    assert len(failures) == 1
    (only,) = failures
    assert "Inline-block consistency: README.md:7:" in only
    assert "json-only" in only and "python-only" not in only


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
def test_retained_inline_block_accepts_initial_bom_before_live_marker(
    tmp_path: Path, newline: str
) -> None:
    """A BOM cannot hide a live opening inline block marker."""
    _write_common_downstream_repo(tmp_path)
    text = newline.join(
        (
            "\ufeff<!-- template-sync: begin python-only -->",
            "Live excluded block.",
            "<!-- template-sync: end python-only -->",
            "",
        )
    )
    (tmp_path / "README.md").write_bytes(text.encode("utf-8"))

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1, result.stdout + result.stderr
    (only,) = _section_entries(result.stdout, "Failures")
    assert "Inline-block consistency: README.md:1:" in only
    assert "python-only remains" in only


def _write_posix_filename(repo_root: Path, filename: bytes, content: bytes) -> None:
    """Write a native fixture, allowing filesystems that reject its raw filename byte."""
    with ExitStack() as stack:
        try:
            destination = stack.enter_context(open(os.fsencode(repo_root) + b"/" + filename, "wb"))
        except OSError as error:
            if error.errno == errno.EILSEQ and b"\xff" in filename:
                pytest.skip("The fixture filesystem rejects the undecodable filename byte")
            raise
        destination.write(content)


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX byte paths")
@pytest.mark.parametrize(
    ("filename", "display"),
    [(b"fixture\nname.md", r"fixture\x0aname.md"), (b"fixture-\xff.md", r"fixture-\udcff.md")],
    ids=["newline", "undecodable-byte"],
)
def test_inline_block_reports_show_retained_posix_filenames_on_one_line(
    tmp_path: Path, monkeypatch: MonkeyPatch, filename: bytes, display: str
) -> None:
    """The same retained source identity must survive strict UTF-8 diagnostics."""
    _write_common_downstream_repo(tmp_path)
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {"pattern": "*.md", "requires_all": ["baseline"]}
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    _write_posix_filename(
        tmp_path,
        filename,
        b"<!-- template-sync: begin python-only -->\nLive.\n<!-- template-sync: end python-only -->\n",
    )
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8:strict")

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1 and not result.stderr
    (only,) = _section_entries(result.stdout, "Failures")
    assert f"Inline-block consistency: {display}:1:" in only
    assert "python-only remains" in only


@pytest.mark.skipif(
    os.name != "posix", reason="The explicit C locale selects a POSIX filesystem codec"
)
def test_utf8_git_target_retains_independent_failures_in_ascii_locale(tmp_path: Path) -> None:
    """A portable Git target does not depend on the POSIX locale codec."""
    target = ".github/instructions/Gu\u00eda.instructions.md"
    _write_common_downstream_repo(
        tmp_path,
        readme_text=(
            f"[Retained]({target})\n[Excluded](templates/json/fixture.json)\n"
            "<!-- template-sync: begin python-only -->\nLive.\n<!-- template-sync: end python-only -->\n"
        ),
    )
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"] += [
        {"pattern": ".github/instructions/*.instructions.md", "requires_all": ["baseline"]},
        {"pattern": "invalid.md", "requires_all": ["baseline"]},
    ]
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    _write_text(tmp_path, target)
    (tmp_path / "invalid.md").write_bytes(b"\xff")
    env = {
        **os.environ,
        "LC_ALL": "C",
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONUTF8": "0",
        "PYTHONIOENCODING": "ascii:strict",
    }
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--repo-root", str(tmp_path), "--require-marker"],
        cwd=tmp_path,
        env=env,
        check=False,
        capture_output=True,
        encoding="ascii",
    )

    assert result.returncode == 1 and not result.stderr
    assert "Retained Markdown Git inventory failed:" not in result.stdout
    assert (
        "Retained Markdown relative link targets excluded module(s): README.md:2:" in result.stdout
    )
    assert "Retained Markdown source read failed: invalid.md:" in result.stdout
    assert "Inline-block consistency: README.md:3:" in result.stdout
    assert "targets absent protected path" not in result.stdout
    assert "Traceback" not in result.stdout


def test_legacy_source_root_and_relative_target_preserve_git_bytes(tmp_path: Path) -> None:
    """Check a native Unicode root, a concrete source, and its relative target."""
    repo_root = tmp_path / "Racine-é"
    repo_root.mkdir()
    _write_common_downstream_repo(repo_root)
    source = ".github/instructions/Diré/nested.md"
    leaf = "Guía.instructions.md"
    target = f".github/instructions/Diré/{leaf}"
    _write_text(repo_root, source, f"[Relative]({leaf})\n[Root](/{target})\n")
    _write_text(repo_root, target)
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"] += [
        {"pattern": source, "requires_all": ["baseline"]},
        {"pattern": ".github/instructions/*/*.instructions.md", "requires_all": ["baseline"]},
    ]
    _write_yaml(repo_root, ".template-sync/manifest.yml", manifest)
    _run_git(repo_root, "add", "--", source, target)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8:strict"}
    if os.name == "nt":
        env["PYTHONLEGACYWINDOWSFSENCODING"] = "1"
    else:
        env.update(LC_ALL="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")

    program = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from validate_downstream_adoption import (
    iter_present_safe_files, load_validated_manifest_context, scan_adoption_sources, selected_git_paths,
)

root = Path(sys.argv[2])
modules = set(sys.argv[3:])
_, mappings = load_validated_manifest_context(
    root, root / ".template-sync/manifest.yml", root / "schemas/template-sync-manifest.schema.json"
)
paths, errors = iter_present_safe_files(root, mappings, modules)
assert not errors, errors
inline, link_errors, pending = scan_adoption_sources(root, paths, mappings, modules, ())
assert not inline and not link_errors, (inline, link_errors)
assert len(pending) == 2, pending
targets = {row.target_path for row in pending}
visible = selected_git_paths(root, set(), targets)
for row in pending:
    if row.target_path not in visible:
        print(row.line_number, row.target_path)
"""

    def validate() -> list[str]:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                program,
                str(SCRIPT_PATH.parent),
                str(repo_root),
                *PARTIAL_MODULES,
            ],
            env=env,
            check=False,
            capture_output=True,
            encoding="utf-8",
        )
        assert result.returncode == 0 and not result.stderr, result.stdout + result.stderr
        return result.stdout.splitlines()

    assert not validate()
    _run_git(repo_root, "rm", "-f", "--", target)
    assert validate() == [f"1 {target}", f"2 {target}"]


@pytest.mark.skipif(os.name != "posix", reason="The C locale selects the POSIX filesystem codec")
@pytest.mark.parametrize(
    ("source", "mapping", "destination", "excluded_pattern", "expected_target", "override"),
    [
        (
            "Guía.md",
            "*.md",
            "templates/json/fixture.json",
            "templates/json/**",
            "templates/json/fixture.json",
            True,
        ),
        (
            "Guía.md",
            "Guía.md",
            "templates/json/fixture.json",
            "templates/json/**",
            "templates/json/fixture.json",
            False,
        ),
        (
            "docs/Grupé/README.md",
            "docs/**",
            "optional.json",
            "docs/Grupé/optional.json",
            "docs/Grupé/optional.json",
            False,
        ),
    ],
    ids=["unicode-override", "concrete-source", "relative-parent"],
)
def test_excluded_links_use_the_exact_markdown_source_in_both_filesystem_modes(
    tmp_path: Path,
    source: str,
    mapping: str,
    destination: str,
    excluded_pattern: str,
    expected_target: str,
    override: bool,
) -> None:
    """The same Markdown source and marker decision apply in both POSIX modes."""
    overrides = (
        [{"path": source, "default_decision": "SKIP", "reason": "Fixture owns this source."}]
        if override
        else []
    )
    _write_common_downstream_repo(tmp_path, marker=_marker(local_overrides=overrides))
    _write_text(tmp_path, source, f"[Optional]({destination})\n")
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"] += [
        {"pattern": mapping, "requires_all": ["baseline"]},
        {"pattern": excluded_pattern, "requires_all": ["json"]},
    ]
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    _run_git(tmp_path, "add", "--", source)
    label = "Retained Markdown relative link targets excluded module(s)"
    expected = (
        set()
        if override
        else {f"{label}: {source}:1: {destination} -> {expected_target} (requires all: json)"}
    )
    for utf8_mode in ("0", "1"):
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--repo-root", str(tmp_path), "--require-marker"],
            env={
                **os.environ,
                "LC_ALL": "C",
                "PYTHONCOERCECLOCALE": "0",
                "PYTHONUTF8": utf8_mode,
                "PYTHONIOENCODING": "utf-8:strict",
            },
            capture_output=True,
            check=False,
            encoding="utf-8",
        )
        assert not result.stderr, result.stdout + result.stderr
        failures = _section_entries(result.stdout, "Failures")
        assert {row for row in failures if row.startswith(label)} == expected
        if override:
            assert result.returncode == 0 and not failures
        else:
            assert result.returncode == 1


@pytest.mark.parametrize("source", ["README.md", "Guía.md"])
def test_malformed_external_authorities_preserve_local_link_findings(
    tmp_path: Path, source: str
) -> None:
    """Malformed external destinations do not hide valid local path checks."""
    _write_common_downstream_repo(tmp_path)
    target = ".github/instructions/fixture[guide].instructions.md"
    _write_text(
        tmp_path,
        source,
        "[Malformed](//[)\n"
        "[Malformed absolute](https://[)\n"
        "[Encoded authority](&sol;&sol;[)\n"
        "[External](https://[::1]/)\n"
        f"[Retained]({target})\n"
        "[Excluded](templates/json/fixture.json)\n"
        "<!-- template-sync: begin python-only -->\nLive.\n"
        "<!-- template-sync: end python-only -->\n",
    )
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"] += [
        {"pattern": "*.md", "requires_all": ["baseline"]},
        {"pattern": ".github/instructions/*.instructions.md", "requires_all": ["baseline"]},
    ]
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 1 and not result.stderr, result.stdout + result.stderr
    rows = _section_entries(result.stdout, "Failures")
    assert any(f"{source}:5:" in row and target in row for row in rows)
    assert any(f"{source}:6:" in row and "excluded module(s)" in row for row in rows)
    assert any(f"Inline-block consistency: {source}:7:" in row for row in rows)


def test_retained_link_percent_bytes_distinguish_index_names(tmp_path: Path) -> None:
    """Raw, UTF-8-surrogate and U+FFFD index paths remain distinct."""
    prefix = ".github/instructions/raw"
    suffix = ".instructions.md"
    spellings = {"%FF": r"\udcff", "%ED%B3%BF": r"\udced\udcb3\udcbf", "%EF%BF%BD": "\ufffd"}
    _write_common_downstream_repo(
        tmp_path, readme_text="".join(f"[Target]({prefix}{name}{suffix})\n" for name in spellings)
    )
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {"pattern": ".github/instructions/*.instructions.md", "requires_all": ["baseline"]}
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    blob = subprocess.check_output(
        ["git", "hash-object", "-w", "--stdin"], cwd=tmp_path, input=b"Read-only fixture body\n"
    ).strip()

    def assert_missing_names(expected: set[str]) -> None:
        result = _run_validator(tmp_path, "--require-marker")
        assert result.returncode == (1 if expected else 0), result.stdout + result.stderr
        assert not result.stderr
        failures = _section_entries(result.stdout, "Failures")
        assert failures == {
            "Retained Markdown relative link targets absent protected path: "
            f"README.md:{line}: {prefix}{name}{suffix} -> {prefix}{spelling}{suffix} (requires all: baseline)"
            for line, (name, spelling) in enumerate(spellings.items(), start=1)
            if name in expected
        }

    for index, middle in enumerate((b"\xef\xbf\xbd", b"\xed\xb3\xbf", b"\xff")):
        target = prefix.encode() + middle + suffix.encode()
        subprocess.run(
            ["git", "update-index", "-z", "--index-info"],
            input=b"100644 " + blob + b"\t" + target + b"\0",
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )
        assert_missing_names(set(tuple(spellings)[: 2 - index]))


def test_retained_link_target_control_is_printed_on_one_line(tmp_path: Path) -> None:
    """The absent target row keeps the destination control escaped."""
    destination = ".github/instructions/a&#10;b.instructions.md"
    _write_common_downstream_repo(tmp_path, readme_text=f"[Retained]({destination})\n")
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {"pattern": ".github/instructions/*.instructions.md", "requires_all": ["baseline"]}
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)

    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 1 and not result.stderr, result.stdout + result.stderr
    expected = (
        "Retained Markdown relative link targets absent protected path: "
        f"README.md:1: {destination} -> "
        r".github/instructions/a\x0ab.instructions.md (requires all: baseline)"
    )
    assert _section_entries(result.stdout, "Failures") == {expected}


def test_raw_retained_link_preserves_independent_legacy_exclusion(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The old replacement spelling can be excluded independently of the raw target."""
    source = "README.md"
    raw_link = ".github/instructions/raw%FF.instructions.md"
    legacy_target = ".github/instructions/raw\ufffd.instructions.md"
    _write_text(tmp_path, source, f"[Target]({raw_link})\n")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    rows = (
        ("*.md", "baseline"),
        (".github/instructions/*.instructions.md", "baseline"),
        (legacy_target, "json"),
    )
    mappings = tuple(
        validator.ManifestMapping(pattern, frozenset({module}), frozenset())
        for pattern, module in rows
    )
    override = validator.validate_marker.LocalOverride(
        source, "SKIP", "Fixture local decision.", is_directory=False
    )
    for overrides in ((), (override,)):
        _, failures, retained = validator.scan_adoption_sources(
            tmp_path, (source,), mappings, {"baseline"}, overrides
        )
        assert [row.target_path for row in retained] == [
            ".github/instructions/raw\udcff.instructions.md"
        ]
        assert [row.target_path for row in failures] == ([] if overrides else [legacy_target])


@pytest.mark.parametrize(
    "failed_inventory",
    ["working-tree", "source", "target", "malformed-target", "working-tree-and-source"],
)
def test_retained_inventory_failure_preserves_independent_findings(
    tmp_path: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str], failed_inventory: str
) -> None:
    """Report failure without treating the incomplete inventory as evidence of absence."""
    target = ".github/instructions/fixture.instructions.md"
    _write_common_downstream_repo(
        tmp_path,
        readme_text=f"# Fixture\n\n[Retained]({target})\n\n[Excluded](templates/json/fixture.json)\n",
    )
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"] += [
        {"pattern": ".github/instructions/*.instructions.md", "requires_all": ["baseline"]},
        {"pattern": "A.md", "requires_all": ["baseline"]},
    ]
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    (tmp_path / "A.md").write_bytes(b"\xff")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    inventory: Callable[[Path, set[str], set[str]], set[str]] = validator.selected_git_paths
    legacy: Callable[[Path], tuple[str, ...]] = validator.validate_marker.git_present_paths
    calls: list[str] = []
    legacy_calls = 0
    native_popen = subprocess.Popen

    def malformed_inventory_process(
        command: list[str], **kwargs: Any
    ) -> subprocess.Popen[str] | subprocess.Popen[bytes]:
        if "ls-files" in command:
            stdout = b"? README.md\0? docs//example.md\0"
            fixture = f"import sys; sys.stdout.buffer.write({stdout!r})"
            command = [sys.executable, "-I", "-c", fixture]
        return native_popen(command, **kwargs)

    def fail_legacy_population(root: Path) -> tuple[str, ...]:
        nonlocal legacy_calls
        legacy_calls += 1
        if failed_inventory in {"working-tree", "working-tree-and-source"} and legacy_calls == 2:
            raise validator.validate_marker.MarkerValidationError(
                "Fixture inventory stalled.\nNo paths were verified."
            )
        return legacy(root)

    def fail_selected_inventory(root: Path, files: set[str], directories: set[str]) -> set[str]:
        phase = "target" if target in directories else "source"
        calls.append(phase)
        if phase == "target" and failed_inventory == "malformed-target":
            with monkeypatch.context() as scoped:
                scoped.setattr(subprocess, "Popen", malformed_inventory_process)
                return inventory(root, files, directories)
        if phase == failed_inventory or (
            phase == "source" and failed_inventory == "working-tree-and-source"
        ):
            raise validator.instruction_contract_core.InstructionContractValidationError(
                "Fixture inventory stalled.\nNo paths were verified."
            )
        return inventory(root, files, directories)

    monkeypatch.setattr(validator, "selected_git_paths", fail_selected_inventory)
    monkeypatch.setattr(validator.validate_marker, "git_present_paths", fail_legacy_population)
    assert validator.main(["--repo-root", str(tmp_path), "--require-marker"]) == 1
    output = capsys.readouterr().out
    assert legacy_calls == 2
    failed_at_target = failed_inventory in {"target", "malformed-target"}
    assert calls == (["source", "target"] if failed_at_target else ["source"])
    diagnostic = r"Fixture inventory stalled.\x0aNo paths were verified."
    if failed_inventory in {"working-tree", "working-tree-and-source"}:
        diagnostic = f"Working-tree Git inventory: {diagnostic}"
    elif failed_inventory == "malformed-target":
        diagnostic = (
            "Git could not verify the requested template link inventory. "
            "Git inventory path records could not be processed. Git inventory contained an invalid path component."
        )
    rows = _section_entries(output, "Failures")
    prefix = "Retained Markdown Git inventory failed: "
    assert prefix + diagnostic in rows
    if failed_inventory == "working-tree-and-source":
        assert sum(row.startswith(prefix) for row in rows) == 2
        assert any(
            row == prefix + r"Fixture inventory stalled.\x0aNo paths were verified." for row in rows
        )
    else:
        assert "Retained Markdown source read failed: A.md:" in output
        assert "Retained Markdown relative link targets excluded module(s): README.md:5:" in output
    assert "Retained Markdown relative link targets absent protected path" not in output


def test_exact_markdown_inventory_replaces_only_legacy_markdown_population(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Prefer the exact result for selected Markdown and keep non-Markdown files."""
    source = "README.md"
    baseline_file = ".pre-commit-config.yaml"
    _write_common_downstream_repo(tmp_path)
    _write_text(tmp_path, ".git/info/exclude", f"/{source}\n/{baseline_file}\n")
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    _, mappings = validator.load_validated_manifest_context(
        tmp_path, tmp_path / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    monkeypatch.setattr(
        validator.validate_marker, "git_present_paths", lambda _root: (source, baseline_file)
    )

    paths, errors = validator.iter_present_safe_files(tmp_path, mappings, set(PARTIAL_MODULES))

    assert errors == ()
    assert paths == (baseline_file, "AGENTS.md")


def test_git_visible_unicode_markdown_keeps_ordinary_file_discovery(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Scan the exact Unicode source and preserve legacy non-Markdown population."""
    _write_common_downstream_repo(tmp_path)
    source = "Résumé.mdc"
    target = ".github/instructions/fixture.instructions.md"
    _write_text(tmp_path, source, f"[Retained]({target})\n")
    (tmp_path / "Résumé.png").write_bytes(b"\xff")
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"] += [
        {"pattern": "*.mdc", "requires_all": ["baseline"]},
        {"pattern": "*.png", "requires_all": ["baseline"]},
        {"pattern": ".github/instructions/*.instructions.md", "requires_all": ["baseline"]},
    ]
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    _, mappings = validator.load_validated_manifest_context(
        tmp_path, tmp_path / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    modules = set(PARTIAL_MODULES)
    paths, errors = validator.iter_present_safe_files(tmp_path, mappings, modules)
    assert errors == ()
    assert [path for path in paths if path.endswith((".mdc", ".png"))] == [source]
    _, failures, pending = validator.scan_adoption_sources(tmp_path, paths, mappings, modules, ())
    assert not failures
    assert [(finding.path, finding.target_path) for finding in pending] == [(source, target)]
    assert (tmp_path / "Résumé.png").read_bytes() == b"\xff"


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX byte paths")
def test_git_inventory_obeys_ignore_for_undecodable_markdown_name(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Use the exact raw source identity when Git's ignore rule is removed."""
    _write_common_downstream_repo(tmp_path)
    raw_name = b"ignored-\xff.mdc"
    ignored_path = os.fsdecode(raw_name)
    _write_posix_filename(tmp_path, raw_name, b"\xff")
    exclude = ".git/info/exclude"
    _write_text(tmp_path, exclude, "/ignored-*\n")
    ignored_by_git = subprocess.run(
        ["git", "check-ignore", "--stdin", "-z"],
        input=raw_name + b"\0",
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    assert ignored_by_git.stdout == raw_name + b"\0"
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {"pattern": "*.mdc", "requires_all": ["baseline"]}
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = import_module("validate_downstream_adoption")
    _, mappings = validator.load_validated_manifest_context(
        tmp_path, tmp_path / ".template-sync/manifest.yml", MANIFEST_SCHEMA_PATH
    )
    modules = set(PARTIAL_MODULES)
    paths, errors = validator.iter_present_safe_files(tmp_path, mappings, modules)
    assert errors == () and ignored_path not in paths

    _write_text(tmp_path, exclude, "# No fixture exclusions\n")
    paths, errors = validator.iter_present_safe_files(tmp_path, mappings, modules)
    assert errors == () and ignored_path in paths
    _, failures, _ = validator.scan_adoption_sources(tmp_path, paths, mappings, modules, ())
    assert len(failures) == 1
    assert failures[0].path == ignored_path
    assert failures[0].source_read_error is not None


def test_blockquote_fence_closure_keeps_later_markdown_link_live(
    tmp_path: Path,
) -> None:
    """Shared GFM fence handling does not hide content after a block quote ends."""
    _write_common_downstream_repo(
        tmp_path,
        readme_text=(
            "# Downstream\n\n"
            "> ```\n"
            "> [fenced json](templates/json/example.json)\n"
            "\n"
            "See [JSON starter](templates/json/example.json).\n"
        ),
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "README.md:6: templates/json/example.json -> templates/json/example.json" in (
        result.stdout
    )
    assert "README.md:4:" not in result.stdout


def test_instruction_contract_failures_are_composed(tmp_path: Path) -> None:
    """Downstream instruction-contract checks run through the aggregate command."""
    _write_common_downstream_repo(
        tmp_path,
        agents_text="# Agent Instructions\n\n## Different Heading\n",
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Required downstream instruction contract anchor is missing" in result.stdout
    assert "AGENTS.md: heading: ## GitHub Plugin Usage" in result.stdout


def test_protected_guide_section_obligations_are_composed(tmp_path: Path) -> None:
    """Aggregate validation reports stale protected-guide sections."""
    contracts = _contracts()
    contracts["protected_guide_section_obligations"] = [
        {
            "key": "agents-azure-devops-pr-review-protocol",
            "path": "AGENTS.md",
            "target_modules": ["azure-devops-collaboration"],
            "stale_headings": ["## Azure DevOps PR Review Protocol"],
        }
    ]
    _write_common_downstream_repo(
        tmp_path,
        agents_text=(
            "# Agent Instructions\n\n"
            "## Protected Instruction Files\n\n"
            "## GitHub Plugin Usage\n\n"
            "## Azure DevOps PR Review Protocol\n"
        ),
    )
    _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Protected guide section requires owner review" in result.stdout
    assert "AGENTS.md: agents-azure-devops-pr-review-protocol" in result.stdout


def test_protected_guide_reference_obligation_ignores_local_override_without_waiver(
    tmp_path: Path,
) -> None:
    """Local overrides do not hide protected-guide reference obligations."""
    contracts = _contracts()
    contracts["protected_guide_reference_obligations"] = [
        {
            "key": "agents-azure-devops-support-guide-link",
            "path": "AGENTS.md",
            "reference_kind": "markdown-relative-link",
            "target_path": "docs/azure-devops-support.md",
            "target_modules": [
                "azure-devops-platform",
                "azure-pipelines",
                "azure-devops-collaboration",
            ],
        }
    ]
    _write_common_downstream_repo(
        tmp_path,
        marker=_marker(
            local_overrides=[
                {
                    "path": "AGENTS.md",
                    "reason": "Protected guide requires owner review.",
                    "default_decision": "SKIP",
                }
            ]
        ),
        agents_text=(
            "# Agent Instructions\n\n"
            "## Protected Instruction Files\n\n"
            "## GitHub Plugin Usage\n\n"
            "See [Azure guide](docs/azure-devops-support.md).\n"
        ),
    )
    _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Protected guide reference requires owner review" in result.stdout
    assert "AGENTS.md:7: agents-azure-devops-support-guide-link" in result.stdout
    assert "Local override: AGENTS.md" in result.stdout


def test_protected_guide_reference_obligation_flags_excluded_modules_when_target_path_retained(
    tmp_path: Path,
) -> None:
    """A retained target_path must not hide a reference whose target modules are all excluded."""
    contracts = _contracts()
    contracts["protected_guide_reference_obligations"] = [
        {
            "key": "agents-azure-devops-retained-target-reference",
            "path": "AGENTS.md",
            "reference_kind": "prose-reference",
            # README.md stays retained (baseline) even though every target module is
            # excluded, so the obligation must still be flagged via the target_modules
            # staleness check rather than cleared by the retained target_path.
            "target_path": "README.md",
            "target_modules": [
                "azure-devops-platform",
                "azure-pipelines",
                "azure-devops-collaboration",
            ],
            "tokens": ["Azure DevOps PR Review Protocol"],
        }
    ]
    _write_common_downstream_repo(
        tmp_path,
        agents_text=(
            "# Agent Instructions\n\n"
            "## Protected Instruction Files\n\n"
            "## GitHub Plugin Usage\n\n"
            "Keep the Azure DevOps PR Review Protocol section for owner review.\n"
        ),
    )
    _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 1
    assert "Protected guide reference requires owner review" in result.stdout
    assert "AGENTS.md:7: agents-azure-devops-retained-target-reference" in result.stdout


@pytest.mark.parametrize(
    ("reference_kind", "body"),
    [
        ("prose-reference", "Use docs/azure-devops-support.md when the guide is retained."),
        ("markdown-relative-link", '[Azure](docs/azure-devops-support.md\n "Azure guide")'),
    ],
)
def test_protected_guide_reference_waiver_passes_and_is_reported(
    tmp_path: Path,
    reference_kind: str,
    body: str,
) -> None:
    """A matching protected-guide waiver turns the reference finding into a visible waiver."""
    contracts = _contracts()
    contracts["protected_guide_reference_obligations"] = [
        {
            "key": "agents-azure-devops-support-guide-path",
            "path": "AGENTS.md",
            "reference_kind": reference_kind,
            "target_path": "docs/azure-devops-support.md",
            "target_modules": [
                "azure-devops-platform",
                "azure-pipelines",
                "azure-devops-collaboration",
            ],
            "tokens": ["docs/azure-devops-support.md"],
        }
    ]
    if reference_kind == "markdown-relative-link":
        contracts["protected_guide_reference_obligations"][0].pop("tokens")
    _write_common_downstream_repo(
        tmp_path,
        marker=_marker(
            protected_guide_waivers=[
                {
                    "path": "AGENTS.md",
                    "contract_key": "agents-azure-devops-support-guide-path",
                    "target_path": "docs/azure-devops-support.md",
                    "reason": "GitHub-only fixture keeps the protected guide reference.",
                    "authorization_basis": "Owner authorized this protected-guide waiver.",
                }
            ],
            local_overrides=(
                [
                    {
                        "path": "AGENTS.md",
                        "reason": "Protected instruction references use the exact waiver below.",
                        "default_decision": "SKIP",
                    }
                ]
                if reference_kind == "markdown-relative-link"
                else None
            ),
        ),
        agents_text=(
            "# Agent Instructions\n\n"
            "## Protected Instruction Files\n\n"
            "## GitHub Plugin Usage\n\n" + body + "\n"
        ),
    )
    _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Downstream adoption validation passed with waivers." in result.stdout
    assert "Protected guide contract waiver: AGENTS.md: agents-azure-devops-support-guide-path" in (
        result.stdout
    )
    assert "target_path: docs/azure-devops-support.md" in result.stdout


TOKEN_OBLIGATION = {
    "key": "retired-guide-token",
    "path": "AGENTS.md",
    "reference_kind": "prose-reference",
    "target_modules": ["azure-pipelines"],
    "tokens": ["retired dependency"],
}


def _token_frontmatter_rows(terminator: str) -> tuple[str, ...]:
    """Put a repeated token in metadata, a fenced example, and live prose."""
    return (
        "---",
        "note: retired dependency",
        terminator,
        "```text",
        "retired dependency",
        "```",
        "retired dependency retired dependency",
    )


@pytest.mark.parametrize(
    ("rows", "mark_count", "newline", "expected_rows"),
    [
        (
            ("```text", "retired dependency", "```", "retired dependency", "retired dependency"),
            0,
            "\n",
            (4, 5),
        ),
        (
            ("```text", "retired dependency", "```", "retired dependency", "retired dependency"),
            1,
            "\r\n",
            (4, 5),
        ),
        (
            ("```text", "retired dependency", "```", "retired dependency", "retired dependency"),
            2,
            "\r",
            (2,),
        ),
        (("retired dependency retired dependency", "retired dependency"), 0, "\n", (1, 2)),
        (("retired dependency retired dependency", "retired dependency"), 1, "\n", (1, 2)),
        (
            ("```text", "```", "\ufeffretired dependency", "retired \ufeffdependency"),
            1,
            "\r",
            (3,),
        ),
        (_token_frontmatter_rows("---"), 0, "\n", (2, 7)),
        (_token_frontmatter_rows("---"), 1, "\n", (2, 7)),
        (_token_frontmatter_rows("..."), 0, "\n", (2, 7)),
        (_token_frontmatter_rows("..."), 1, "\n", (2, 7)),
    ],
)
def test_protected_token_core_and_report_keep_physical_rows(
    tmp_path: Path,
    monkeypatch: Any,
    rows: tuple[str, ...],
    mark_count: int,
    newline: str,
    expected_rows: tuple[int, ...],
) -> None:
    """Compare the actual alias-backed report to the core token findings."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    adoption = importlib.import_module("validate_downstream_adoption")
    core = importlib.import_module("instruction_contract_core")
    assert (
        adoption.protected_guide_token_reference_findings is core.protected_guide_reference_findings
    )

    _write_common_downstream_repo(tmp_path)
    # Register an independent guide for required-anchor validation so an
    # unrelated anchor cannot make the token report return a failure.
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {"pattern": "GEMINI.md", "requires_all": ["agent-instructions"]}
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    _write_text(tmp_path, "GEMINI.md", "## Required fixture heading\n")
    contracts = {
        "instruction_contracts": [
            {
                "path": "GEMINI.md",
                "requires_modules": ["agent-instructions"],
                "required_headings": ["## Required fixture heading"],
            }
        ],
        "protected_guide_reference_obligations": [TOKEN_OBLIGATION],
    }
    _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)
    guide = tmp_path / "AGENTS.md"
    original = ("\ufeff" * mark_count + newline.join((*rows, ""))).encode("utf-8")
    guide.write_bytes(original)
    obligation = core.parse_protected_guide_reference_obligations(
        contracts, set(MODULE_DEFINITIONS)
    )[0]
    findings = core.protected_guide_reference_findings(repo_root=tmp_path, obligation=obligation)
    assert [
        (
            item.path,
            item.contract_key,
            item.reference_kind,
            item.target,
            item.line_number,
            item.target_modules,
        )
        for item in findings
    ] == [
        (
            "AGENTS.md",
            "retired-guide-token",
            "prose-reference",
            "retired dependency",
            line,
            ("azure-pipelines",),
        )
        for line in expected_rows
    ]

    report = _run_validator(tmp_path, "--require-marker")
    assert report.returncode == 1, report.stdout + report.stderr
    prefix = "  - Protected guide reference requires owner review for excluded module(s): "
    expected_failures = [
        f"{prefix}AGENTS.md:{line}: retired-guide-token: prose-reference: retired dependency "
        "(target modules: azure-pipelines)"
        for line in expected_rows
    ]
    assert [line for line in report.stdout.splitlines() if line.startswith(prefix)] == (
        expected_failures
    )
    assert _section_entries(report.stdout, "Failures") == {
        line.removeprefix("  - ") for line in expected_failures
    }
    assert guide.read_bytes() == original


@pytest.mark.parametrize("control", ["retained-target", "waiver"])
def test_protected_token_bom_preserves_applicability_and_waiver(
    tmp_path: Path, control: str
) -> None:
    """A live token in a BOM-marked guide respects scope and a matching waiver."""
    contracts = _contracts()
    obligation = dict(TOKEN_OBLIGATION)
    waived = control == "waiver"
    if not waived:
        obligation["target_modules"] = ["agent-instructions"]
    contracts["protected_guide_reference_obligations"] = [obligation]

    waiver = {
        "path": "AGENTS.md",
        "contract_key": "retired-guide-token",
        "target_module": "azure-pipelines",
        "reason": "Retain this exact token in the fixture guide.",
        "authorization_basis": "Explicit fixture owner decision.",
    }
    _write_common_downstream_repo(
        tmp_path, marker=_marker(protected_guide_waivers=[waiver] if waived else None)
    )
    _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)
    guide = tmp_path / "AGENTS.md"
    original = (
        b"\xef\xbb\xbfretired dependency\r\n\r\n"
        b"## GitHub Plugin Usage\r\nProtected Instruction Files\r\n"
    )
    guide.write_bytes(original)

    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Protected guide reference requires owner review" not in result.stdout
    assert (
        "Protected guide contract waiver: AGENTS.md: retired-guide-token" in result.stdout
    ) is waived
    assert guide.read_bytes() == original


CURSOR_RULES_PATH = ".cursor/rules/repository-instructions.mdc"
CONSTITUTION_PATH = ".github/copilot-instructions.md"
AZURE_GUIDE_PATH = "docs/azure-devops-support.md"
CURSOR_AZURE_HEADING = "## Azure DevOps PR Review Protocol"
CONSTITUTION_AZURE_HEADING = "### Azure DevOps Services with Azure Repos"
HOST_PROTOCOL_HEADING = "## Host-Specific PR Review Protocols"
LINTING_HEADING = "## Linting and Validation Configurations"
AZURE_COLLABORATION = "azure-devops-collaboration"
AZURE_FINDINGS = {
    "cursor-section": (
        CURSOR_RULES_PATH,
        "cursor-azure-devops-pr-review-protocol",
        CURSOR_AZURE_HEADING,
    ),
    "constitution-section": (
        CONSTITUTION_PATH,
        "copilot-instructions-azure-devops-services-with-azure-repos",
        CONSTITUTION_AZURE_HEADING,
    ),
    "cursor-reference": (CURSOR_RULES_PATH, "cursor-azure-devops-support-guide-path", None),
}
ALL_AZURE_FINDINGS = tuple(AZURE_FINDINGS)


def _write_azure_guide_catalogs(repo_root: Path, catalog: dict[str, Any]) -> None:
    """Keep both fixture catalogs identical, including during record mutations."""
    _write_yaml(repo_root, ".template-sync/instruction-contracts.yml", catalog)
    shutil.copyfile(
        repo_root / ".template-sync/instruction-contracts.yml",
        repo_root / ".github/instruction-contracts.yml",
    )


def _write_azure_guide_repo(
    repo_root: Path, azure_module: str | None = None, *, retain_cursor: bool = True
) -> dict[str, Any]:
    """Retain the actual host contracts and relevant path mappings in a small adopter."""
    modules = [*PARTIAL_MODULES, "instruction-enforcement"]
    if retain_cursor:
        modules.append("agent-cursor")
    if azure_module is not None:
        modules.append(azure_module)
    _write_common_downstream_repo(repo_root, marker=_marker(modules))

    manifest = _manifest()
    actual_manifest = yaml.safe_load(
        (REPO_ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8")
    )["template_manifest"]
    manifest["template_manifest"]["modules"].extend(
        module
        for module in actual_manifest["modules"]
        if module["name"] in {"agent-cursor", "instruction-enforcement"}
    )
    workflow = ".github/workflows/instruction-contracts.yml"
    mappings = manifest["template_manifest"]["path_mappings"]
    mappings[:] = [mapping for mapping in mappings if mapping["pattern"] != AZURE_GUIDE_PATH]
    mappings.extend(
        mapping
        for mapping in actual_manifest["path_mappings"]
        if mapping["pattern"]
        in {
            CONSTITUTION_PATH,
            ".cursor/rules/**",
            ".github/instruction-contracts.yml",
            ".github/instruction-profile.yml",
            AZURE_GUIDE_PATH,
            workflow,
        }
    )
    _write_yaml(repo_root, ".template-sync/manifest.yml", manifest)
    shutil.copyfile(REPO_ROOT / workflow, repo_root / workflow)
    schema = "schemas/instruction-profile.schema.json"
    shutil.copyfile(REPO_ROOT / schema, repo_root / schema)
    _write_yaml(
        repo_root,
        ".github/instruction-profile.yml",
        {"version": 1, "mode": "marker", "context": "downstream"},
    )
    if azure_module is not None:
        _write_text(repo_root, AZURE_GUIDE_PATH, "# Azure DevOps Services support\n")
    if azure_module == AZURE_COLLABORATION:
        _write_text(repo_root, ".azuredevops/pull_request_template.md", "# Pull request\n")

    catalog: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / ".template-sync/instruction-contracts.yml").read_text(encoding="utf-8")
    )
    for group in (
        "instruction_contracts",
        "protected_guide_section_obligations",
        "protected_guide_reference_obligations",
    ):
        catalog[group] = [
            record
            for record in catalog[group]
            if record["path"] in {CONSTITUTION_PATH, CURSOR_RULES_PATH}
        ]
    contracts = catalog["instruction_contracts"]
    constitution = next(contract for contract in contracts if contract["path"] == CONSTITUTION_PATH)
    constitution.pop("required_headings")
    sections = constitution["required_sections"]
    sections[:] = [
        section
        for section in sections
        if section["heading"] in {HOST_PROTOCOL_HEADING, CONSTITUTION_AZURE_HEADING}
    ]
    contracts.extend(_contracts()["instruction_contracts"][:1])
    _write_azure_guide_catalogs(repo_root, catalog)
    return catalog


def _write_azure_guide_content(
    repo_root: Path, restored: tuple[str, ...], *, control: str = ""
) -> None:
    """Restore the shipped headings and reference independently in their actual protocol text."""
    constitution = (REPO_ROOT / CONSTITUTION_PATH).read_text(encoding="utf-8")
    host = constitution[constitution.index(HOST_PROTOCOL_HEADING) :]
    host, azure = host.split(CONSTITUTION_AZURE_HEADING, 1)
    azure = CONSTITUTION_AZURE_HEADING + azure.split(LINTING_HEADING, 1)[0]
    linting = f"{LINTING_HEADING}\n"
    if "constitution-section" in restored:
        if control == "fenced":
            linting += f"\n```markdown\n{azure}```\n"
        else:
            host += azure
    _write_text(repo_root, CONSTITUTION_PATH, host + linting)
    if control == "cursor-omitted":
        return

    cursor = (REPO_ROOT / CURSOR_RULES_PATH).read_text(encoding="utf-8")
    protected_heading = "## Protected Instruction Files"
    canonical = cursor[cursor.index("## Canonical Instructions") : cursor.index(protected_heading)]
    protocol = cursor[cursor.index(CURSOR_AZURE_HEADING) :]
    before, _, guide = protocol.partition(
        "<!-- template-sync: begin azure-devops-guide-reference-only -->\n"
    )
    guide, _, after = guide.partition(
        "<!-- template-sync: end azure-devops-guide-reference-only -->\n"
    )
    assert AZURE_GUIDE_PATH in guide
    reference = guide if "cursor-reference" in restored else ""
    reference_spellings = {
        "longer-token": f"{AZURE_GUIDE_PATH}.bak",
        "nearby-path": "docs/azure-devops-setup.md",
    }
    if control in reference_spellings:
        reference = reference.replace(AZURE_GUIDE_PATH, reference_spellings[control])
    content = before + reference + after if "cursor-section" in restored else reference
    if control == "fenced":
        content = f"```markdown\n{content}```\n"
    _write_text(repo_root, CURSOR_RULES_PATH, f"{canonical}{protected_heading}\n\n{content}")


def _assert_azure_marker_findings(
    repo_root: Path, expected: tuple[str, ...]
) -> subprocess.CompletedProcess[str]:
    """Assert both marker commands report their exact applicable findings."""
    aggregate = _run_validator(repo_root, "--require-marker")
    direct = _run_validator(
        repo_root,
        "--mode",
        "downstream",
        "--require-marker",
        script_name="validate_instruction_contracts.py",
    )
    aggregate_findings: set[str] = set()
    direct_findings: set[str] = set()
    for issue in expected:
        path, key, heading = AZURE_FINDINGS[issue]
        if heading is not None:
            target = f"(target modules: {AZURE_COLLABORATION})"
            direct_findings.add(f"{path}: {key}: stale heading: {heading} {target}")
            aggregate_findings.add(
                "Protected guide section requires owner review for excluded module(s): "
                f"{path}: {key}: heading: {heading} {target}"
            )
            continue
        cursor = (repo_root / path).read_text(encoding="utf-8")
        line_number = next(
            number for number, line in enumerate(cursor.splitlines(), 1) if AZURE_GUIDE_PATH in line
        )
        aggregate_findings.add(
            "Protected guide reference requires owner review for excluded module(s): "
            f"{path}:{line_number}: {key}: prose-reference: {AZURE_GUIDE_PATH} -> {AZURE_GUIDE_PATH} "
            f"(target modules: azure-devops-platform, azure-pipelines, {AZURE_COLLABORATION})"
        )
    assert aggregate.returncode == (1 if aggregate_findings else 0), (
        aggregate.stdout + aggregate.stderr
    )
    assert direct.returncode == (1 if direct_findings else 0), direct.stdout + direct.stderr
    assert _section_entries(aggregate.stdout, "Failures") == aggregate_findings
    assert (
        _section_entries(direct.stdout, "Stale protected-guide sections requiring owner review")
        == direct_findings
    )
    assert "Stale protected-guide references" not in direct.stdout
    return aggregate


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    "restored",
    [
        pytest.param((), id="clean"),
        pytest.param(("cursor-section",), id="cursor-section"),
        pytest.param(("constitution-section",), id="constitution-section"),
        pytest.param(("cursor-reference",), id="cursor-reference"),
        pytest.param(("cursor-section", "constitution-section"), id="both-sections"),
        pytest.param(("cursor-section", "cursor-reference"), id="cursor-section-and-reference"),
        pytest.param(("constitution-section", "cursor-reference"), id="constitution-and-reference"),
        pytest.param(ALL_AZURE_FINDINGS, id="all"),
    ],
)
def test_azure_guide_catalog_distinguishes_marker_findings(
    tmp_path: Path, restored: tuple[str, ...]
) -> None:
    """Independently restore the three findings without the validators editing the sources."""
    _write_azure_guide_repo(tmp_path)
    _write_azure_guide_content(tmp_path, restored)
    paths = [tmp_path / CURSOR_RULES_PATH, tmp_path / CONSTITUTION_PATH]
    original = [path.read_bytes() for path in paths]
    _assert_azure_marker_findings(tmp_path, restored)
    assert [path.read_bytes() for path in paths] == original


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("control", "restored", "expected"),
    [
        pytest.param("fenced", ALL_AZURE_FINDINGS, (), id="fenced"),
        pytest.param("nearby-path", ("cursor-reference",), (), id="nearby-path"),
        pytest.param("cursor-omitted", (), (), id="cursor-omitted"),
        pytest.param(
            "longer-token", ("cursor-reference",), ("cursor-reference",), id="longer-token"
        ),
    ],
)
def test_azure_guide_marker_controls(
    tmp_path: Path, control: str, restored: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    """Only visible occurrences of the shipped prose token trigger the reference check."""
    _write_azure_guide_repo(tmp_path, retain_cursor=control != "cursor-omitted")
    _write_azure_guide_content(tmp_path, restored, control=control)
    _assert_azure_marker_findings(tmp_path, expected)


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    "azure_module", ["azure-devops-platform", "azure-pipelines", AZURE_COLLABORATION]
)
def test_azure_guide_marker_retains_reference_with_each_azure_module(
    tmp_path: Path, azure_module: str
) -> None:
    """Each Azure module retains the guide, while only collaboration retains the protocols."""
    _write_azure_guide_repo(tmp_path, azure_module)
    _write_azure_guide_content(tmp_path, ALL_AZURE_FINDINGS)
    expected = (
        () if azure_module == AZURE_COLLABORATION else ("cursor-section", "constitution-section")
    )
    _assert_azure_marker_findings(tmp_path, expected)


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    "retain_collaboration", [True, False], ids=["cursor-clause", "host-successor"]
)
def test_azure_marker_preserves_required_host_protocol(
    tmp_path: Path, retain_collaboration: bool
) -> None:
    """Retaining collaboration requires Cursor clauses and omitting it preserves the host boundary."""
    _write_azure_guide_repo(tmp_path, AZURE_COLLABORATION if retain_collaboration else None)
    _write_azure_guide_content(tmp_path, ALL_AZURE_FINDINGS if retain_collaboration else ())
    _assert_azure_marker_findings(tmp_path, ())
    if retain_collaboration:
        path, heading = CURSOR_RULES_PATH, CURSOR_AZURE_HEADING
        original = "does not satisfy required-reviewer policies"
        replacement = "satisfies required-reviewer policies"
        anchor_kind = "paragraph"
    else:
        path, heading = CONSTITUTION_PATH, HOST_PROTOCOL_HEADING
        original = LINTING_HEADING
        replacement = f"## Unexpected host protocol boundary\n\n{LINTING_HEADING}"
        anchor_kind = "boundary"
    source = (tmp_path / path).read_text(encoding="utf-8")
    assert original in source
    _write_text(tmp_path, path, source.replace(original, replacement, 1))

    aggregate = _run_validator(tmp_path, "--require-marker")
    direct = _run_validator(
        tmp_path,
        "--mode",
        "downstream",
        "--require-marker",
        script_name="validate_instruction_contracts.py",
    )
    assert aggregate.returncode == 1, aggregate.stdout + aggregate.stderr
    anchor = f"section content: section:{heading}:{anchor_kind}:"
    assert f"{path}: {anchor}" in aggregate.stdout
    assert direct.returncode == 1, direct.stdout + direct.stderr
    assert f"{path}: missing required {anchor}" in direct.stdout


@pytest.mark.upstream_template_only
def test_azure_guide_direct_upstream_does_not_apply_exclusion(tmp_path: Path) -> None:
    """Upstream checks the required live text without a downstream module selection."""
    _write_azure_guide_repo(tmp_path)
    (tmp_path / ".template-sync/marker.yml").unlink()
    _write_yaml(
        tmp_path,
        ".github/instruction-profile.yml",
        {"version": 1, "mode": "marker", "context": "upstream-template"},
    )
    _write_azure_guide_content(tmp_path, ALL_AZURE_FINDINGS)
    result = _run_validator(
        tmp_path, "--mode", "upstream-template", script_name="validate_instruction_contracts.py"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "requiring owner review" not in result.stdout


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("issue", AZURE_FINDINGS)
def test_azure_guide_marker_finding_depends_on_catalog_record(tmp_path: Path, issue: str) -> None:
    """Remove and restore one catalog record while its source stays live."""
    from tests.test_validate_instruction_contracts import assert_azure_catalog_parity

    catalog = _write_azure_guide_repo(tmp_path)
    catalog_path = tmp_path / ".template-sync/instruction-contracts.yml"
    assert_azure_catalog_parity(catalog_path)
    _write_azure_guide_content(tmp_path, (issue,))
    _, key, heading = AZURE_FINDINGS[issue]
    group = (
        "protected_guide_section_obligations"
        if heading
        else "protected_guide_reference_obligations"
    )
    records = catalog[group]
    catalog[group] = [record for record in records if record["key"] != key]
    assert len(records) == len(catalog[group]) + 1
    _write_azure_guide_catalogs(tmp_path, catalog)
    _assert_azure_marker_findings(tmp_path, ())
    assert_azure_catalog_parity(catalog_path, missing_key=key)

    catalog[group] = records
    _write_azure_guide_catalogs(tmp_path, catalog)
    _assert_azure_marker_findings(tmp_path, (issue,))
    assert_azure_catalog_parity(catalog_path)


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("issue", AZURE_FINDINGS)
def test_azure_guide_marker_waiver_is_scoped(tmp_path: Path, issue: str) -> None:
    """Match the exact path, key and target, leaving unrelated findings in force."""
    _write_azure_guide_repo(tmp_path)
    _write_azure_guide_content(tmp_path, ALL_AZURE_FINDINGS)
    path, key, heading = AZURE_FINDINGS[issue]
    field, target, wrong_target = (
        ("target_module", AZURE_COLLABORATION, "azure-pipelines")
        if heading
        else ("target_path", AZURE_GUIDE_PATH, "docs/azure-devops-setup.md")
    )
    marker_path = ".template-sync/marker.yml"
    marker = yaml.safe_load((tmp_path / marker_path).read_text(encoding="utf-8"))
    selection = marker["template_sync"]
    waiver = {
        "path": path,
        "contract_key": key,
        field: target,
        "reason": "Preserve this exact protected guide obligation in the fixture.",
        "authorization_basis": "Fixture maintainer authorization for this obligation.",
    }
    selection["protected_guide_contract_waivers"] = [waiver]
    _write_yaml(tmp_path, marker_path, marker)
    result = _assert_azure_marker_findings(
        tmp_path, tuple(other for other in ALL_AZURE_FINDINGS if other != issue)
    )
    assert f"Protected guide contract waiver: {path}: {key}" in result.stdout
    _write_azure_guide_content(tmp_path, (issue,))
    result = _assert_azure_marker_findings(tmp_path, ())
    assert "Downstream adoption validation passed with waivers." in result.stdout
    _write_azure_guide_content(tmp_path, ALL_AZURE_FINDINGS)

    for mismatch in (
        {"path": "AGENTS.md"},
        {"contract_key": "unrelated-guide"},
        {field: wrong_target},
    ):
        selection["protected_guide_contract_waivers"] = [{**waiver, **mismatch}]
        _write_yaml(tmp_path, marker_path, marker)
        _assert_azure_marker_findings(tmp_path, ALL_AZURE_FINDINGS)

    del selection["protected_guide_contract_waivers"]
    selection["local_overrides"] = [
        {"path": path, "reason": "Ordinary local override.", "default_decision": "SKIP"}
    ]
    _write_yaml(tmp_path, marker_path, marker)
    _assert_azure_marker_findings(tmp_path, ALL_AZURE_FINDINGS)


def test_waivers_deferred_items_and_commands_are_reported(tmp_path: Path) -> None:
    """Aggregate output distinguishes waivers, deferred items, and commands."""
    _write_common_downstream_repo(
        tmp_path,
        marker=_marker(
            local_overrides=[
                {
                    "path": "templates/json/",
                    "reason": "Downstream owns JSON examples.",
                    "default_decision": "SKIP",
                }
            ],
            deferred_candidates=[
                {
                    "path": "AGENTS.md",
                    "source_commit": FULL_SHA,
                    "reason": "Owner review pending for platform protocol changes.",
                }
            ],
            protected_decisions=[
                {
                    "path": "CLAUDE.md",
                    "decision": "REMOVE-LOCAL",
                    "authorization_basis": "Owner explicitly authorized removing CLAUDE.md.",
                    "authorized_scope": "CLAUDE.md only.",
                    "reason": "Claude agent is not retained downstream.",
                }
            ],
        ),
    )

    result = _run_validator(tmp_path, "--require-marker")

    assert result.returncode == 0, result.stderr
    assert "Waivers:" in result.stdout
    assert "Local override: templates/json/ (SKIP; reason: Downstream owns JSON examples.)" in (
        result.stdout
    )
    assert "Deferred items:" in result.stdout
    assert "Owner review pending for platform protocol changes." in result.stdout
    assert "Protected file decisions:" in result.stdout
    assert "CLAUDE.md: REMOVE-LOCAL" in result.stdout
    assert "Validation commands considered:" in result.stdout
    assert "validate_marker.py --require-marker" in result.stdout
    assert "validate_instruction_contracts.py --mode downstream --require-marker" in (result.stdout)


def test_waiver_advisory_preserves_locator_without_sensitive_fields(tmp_path: Path) -> None:
    """Both downstream reports withhold credential-like anchor fields and keep their locators."""
    sample = "synthetic-fixture-value"
    sensitive_anchors = [
        f"token={sample}",
        f"access_token={sample}",
        f"clientSecret={sample}",
        f'"password": "{sample}"',
        f"secret_key={sample}",
        f"build-secret-key={sample}",
        f"privateKey={sample}",
        f"passphrase={sample}",
        f"credential={sample}",
    ]
    safe_anchors = ("## Retired guide", "build-mode: release")
    _write_common_downstream_repo(
        tmp_path,
        marker=_marker(
            waivers=[
                {
                    "path": "AGENTS.md",
                    "anchor": anchor,
                    "reason": "Synthetic waiver reason.",
                    "authorization_basis": "Synthetic waiver authority.",
                }
                for anchor in (*sensitive_anchors, *safe_anchors)
            ],
        ),
    )

    direct = _run_validator(
        tmp_path,
        "--mode",
        "downstream",
        "--require-marker",
        script_name="validate_instruction_contracts.py",
    )
    aggregate = _run_validator(tmp_path, "--require-marker")
    advisories = []
    for result in (direct, aggregate):
        assert result.returncode == 0, result.stdout + result.stderr
        output = result.stdout
        assert sample not in output + result.stderr
        assert "Synthetic waiver reason." not in output
        assert "Synthetic waiver authority." not in output
        advisories.append(
            [
                line.strip().removeprefix("- ")
                for line in output.splitlines()
                if "Instruction contract waiver not applied in this check" in line
            ]
        )

    expected = [
        f"Instruction contract waiver not applied in this check "
        f"(instruction_contract_waivers entry {position}): "
        f"path='AGENTS.md', anchor=<potentially sensitive value>"
        for position in range(1, len(sensitive_anchors) + 1)
    ]
    for position, anchor in enumerate(safe_anchors, start=len(sensitive_anchors) + 1):
        expected.append(
            "Instruction contract waiver not applied in this check "
            f"(instruction_contract_waivers entry {position}): path='AGENTS.md', anchor={anchor!r}"
        )
    assert advisories == [expected, expected]
    _, warning_heading, warnings = aggregate.stdout.partition("Warnings:\n")
    assert warning_heading
    warning_lines = warnings.split("\n\n", 1)[0].splitlines()
    assert all(f"  - {advisory}" in warning_lines for advisory in expected)


@pytest.mark.parametrize("retain_yaml,retain_agents", [(True, True), (False, True), (True, False)])
def test_aggregate_scoped_contract_requires_all_modules(
    tmp_path: Path, retain_yaml: bool, retain_agents: bool
) -> None:
    """Aggregate validation enforces a retained guide, never an excluded conjunction."""
    modules = ["baseline", "template-sync-support"]
    if retain_yaml:
        modules.append("yaml")
    if retain_agents:
        modules.append("agent-instructions")
    _run_git(tmp_path, "init")
    _copy_schemas(tmp_path)
    manifest = _manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {
            "pattern": ".github/instructions/yaml.instructions.md",
            "requires_all": ["yaml", "agent-instructions"],
        }
    )
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    _write_yaml(tmp_path, ".template-sync/marker.yml", _marker(modules))
    _write_text(tmp_path, "README.md", "# Downstream\n")
    _write_text(tmp_path, ".pre-commit-config.yaml", "repos: []\n")
    for script in (
        "validate_marker.py",
        "validate_instruction_contracts.py",
        "validate_downstream_adoption.py",
    ):
        _write_text(tmp_path, f".template-sync/scripts/{script}")
    if retain_yaml:
        _write_text(tmp_path, ".yamllint.yml", "extends: default\n")
    if retain_agents:
        _write_text(tmp_path, "AGENTS.md", "# Agent instructions\n")
    _write_yaml(
        tmp_path,
        ".template-sync/instruction-contracts.yml",
        {
            "instruction_contracts": [
                {
                    "path": ".github/instructions/yaml.instructions.md",
                    "requires_modules": ["yaml", "agent-instructions"],
                    "required_sections": [
                        {
                            "heading": "## Trusted inputs",
                            "next_heading": None,
                            "required_paragraphs": [
                                "Reject Git modes 120000 and 160000 before parsing."
                            ],
                        }
                    ],
                }
            ],
        },
    )
    if retain_yaml and retain_agents:
        _write_text(
            tmp_path,
            ".github/instructions/yaml.instructions.md",
            "## Trusted inputs\n\nReject Git modes 120000 and 160000 before parsing.\n",
        )
    _run_git(tmp_path, "add", ".")
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == 0, result.stdout + result.stderr
    if retain_yaml and retain_agents:
        _write_text(
            tmp_path,
            ".github/instructions/yaml.instructions.md",
            "## Trusted inputs\n\nAccept all Git blob modes.\n",
        )
        result = _run_validator(tmp_path, "--require-marker")
        assert result.returncode == 1, result.stdout + result.stderr
        assert "section:## Trusted inputs:paragraph:" in result.stdout


@pytest.mark.parametrize(
    ("body", "line_number"),
    [
        ("    [JSON](templates/json/example.json)\n", None),
        ("Paragraph\n    [JSON](templates/json/example.json)\n", 4),
        ("- Item\n\n      [JSON](templates/json/example.json)\n", None),
        ("- Item\n\n    [JSON](templates/json/example.json)\n", 5),
        (">     [JSON](templates/json/example.json)\n", None),
        ("> Paragraph\n>     [JSON](templates/json/example.json)\n", 4),
    ],
)
def test_marker_relative_links_distinguish_indented_code_from_continuation(
    tmp_path: Path, body: str, line_number: int | None
) -> None:
    """The public marker route uses contextual code filtering and original lines."""
    _write_common_downstream_repo(tmp_path, readme_text="# Downstream\n\n" + body)
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == (1 if line_number is not None else 0), result.stdout + result.stderr
    if line_number is not None:
        assert (
            f"README.md:{line_number}: templates/json/example.json -> templates/json/example.json"
            in result.stdout
        )
    else:
        assert "Retained Markdown relative link targets excluded module(s)" not in result.stdout


@pytest.mark.parametrize(
    ("body", "line_number"),
    [
        ("<!-- [JSON](templates/json/example.json) -->\n", None),
        ("<pre>\n[JSON](templates/json/example.json)\n</pre>\n", None),
        ("<div>\n[JSON](templates/json/example.json)\n\n", None),
        ("Text <!-- [JSON](templates/json/example.json) -->\n", None),
        ('Text <span title="[JSON](templates/json/example.json)"> prose</span>\n', None),
        ("<span>[JSON](templates/json/example.json)</span>\n", 3),
        ("[A <!-- ] --> B](templates/json/example.json)\n", 3),
        ("<!--\n```\n-->\n[JSON](templates/json/example.json)\n", 6),
    ],
)
def test_marker_html_literals_and_live_links_have_native_boundary_controls(
    tmp_path: Path, body: str, line_number: int | None
) -> None:
    """The marker route neither reports literal HTML nor loses adjacent real links."""
    _write_common_downstream_repo(tmp_path, readme_text="# Downstream\n\n" + body)
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == (1 if line_number is not None else 0), result.stdout + result.stderr
    if line_number is not None:
        assert (
            f"README.md:{line_number}: templates/json/example.json -> templates/json/example.json"
            in result.stdout
        )
    else:
        assert "Retained Markdown relative link targets excluded module(s)" not in result.stdout


@pytest.mark.parametrize(
    ("body", "line_number"),
    [
        ('[Guide](templates/json/example.json "Caption\\")', 3),
        ('[Other]: kept.md "Caption\\"\n[Guide]: templates/json/example.json', 4),
        (r'[Guide](templates/json/example.json "Caption\\") then "suffix"', 3),
        ("[outer [JSON](templates/json/example.json)](kept.md)", 3),
        ("[outer [kept](kept.md)](templates/json/example.json)", None),
        ("![outer [JSON](templates/json/example.json)](image.png)", None),
        ("[outer ![image [JSON](templates/json/example.json)](image.png)](kept.md)", None),
        ("[outer ![image](image.png)](templates/json/example.json)", 3),
        ("[outer\n [JSON](templates/json/example.json)](kept.md)", 4),
        ("[outer [Guide][ref]](templates/json/example.json)\n\n[ref]: kept.md", None),
        ("[outer [Guide][missing]](templates/json/example.json)", 3),
    ],
)
def test_marker_nested_link_activity_has_fixed_native_findings(
    tmp_path: Path, body: str, line_number: int | None
) -> None:
    """Nested ordinary links and image descriptions preserve the public route."""
    _write_common_downstream_repo(tmp_path, readme_text="# Downstream\n\n" + body + "\n")
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == (1 if line_number is not None else 0), result.stdout + result.stderr
    if line_number is not None:
        assert (
            f"README.md:{line_number}: templates/json/example.json -> templates/json/example.json"
            in result.stdout
        )
    else:
        assert "Retained Markdown relative link targets excluded module(s)" not in result.stdout


@pytest.mark.parametrize(
    ("body", "line_number"),
    [
        ("[Guide]\n[Guide]: templates/json/example.json", None),
        ("> [Guide]\n> [Guide]: templates/json/example.json", None),
        ("- [Guide]\n  [Guide]: templates/json/example.json", None),
        ("[Guide]\n\n[Guide]: templates/json/example.json", 5),
        ('Paragraph\n[Guide]: kept.md "[live](templates/json/example.json)"', 4),
        ("# Heading\n[Guide]: templates/json/example.json", 4),
        ("[kept]: kept.md\n[Guide]: templates/json/example.json", 4),
    ],
)
def test_marker_definition_context_has_fixed_native_findings(
    tmp_path: Path, body: str, line_number: int | None
) -> None:
    """The marker route does not consume paragraph lookalikes as definitions."""
    _write_common_downstream_repo(tmp_path, readme_text="# Downstream\n\n" + body + "\n")
    result = _run_validator(tmp_path, "--require-marker")
    assert result.returncode == (1 if line_number is not None else 0), result.stdout + result.stderr
    if line_number is not None:
        assert (
            f"README.md:{line_number}: templates/json/example.json -> templates/json/example.json"
            in result.stdout
        )
    else:
        assert "Retained Markdown relative link targets excluded module(s)" not in result.stdout
