"""Provide shared repository fixtures for instruction-contract tests."""

from __future__ import annotations

import ast
import importlib
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "validate_instruction_contracts.py"
CORE_PATH = REPO_ROOT / ".github" / "scripts" / "instruction_contract_core.py"
CONTRACTS_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-instruction-contracts.schema.json"
MARKER_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-marker.schema.json"
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-manifest.schema.json"
SOURCE_REPO = "https://github.com/franklesniak/copilot-repo-template.git"
FULL_SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def rendered_source_core(monkeypatch: Any) -> Any:
    """Load the same source reader used by the instruction validation entry points."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    return importlib.import_module("instruction_contract_core")


def _write_text(repo_root: Path, relative_path: str, text: str) -> None:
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
    """Copy the real validator schemas into a fixture repository."""
    schemas_dir = repo_root / "schemas"
    schemas_dir.mkdir(parents=True, exist_ok=True)
    for source_path in (
        CONTRACTS_SCHEMA_PATH,
        MARKER_SCHEMA_PATH,
        MANIFEST_SCHEMA_PATH,
    ):
        shutil.copyfile(source_path, schemas_dir / source_path.name)


def _manifest() -> dict[str, Any]:
    """Build a small schema-valid manifest fixture."""
    return {
        "template_manifest": {
            "version": 2,
            "modules": [
                {"name": "agent-copilot", "description": "Explicit retained agent."},
                {"name": "agent-codex", "description": "Explicit retained agent."},
                {"name": "agent-claude", "description": "Explicit retained agent."},
                {"name": "agent-cursor", "description": "Explicit retained agent."},
                {"name": "agent-gemini", "description": "Explicit retained agent."},
                {"name": "agent-hermes", "description": "Explicit retained agent."},
                {
                    "name": "agent-instructions",
                    "description": "Agent instruction files.",
                },
                {
                    "name": "template-sync-support",
                    "description": "Template sync support files.",
                },
                {
                    "name": "azure-devops-collaboration",
                    "description": "Azure DevOps collaboration files.",
                },
                {
                    "name": "schema",
                    "description": "Schema files.",
                },
            ],
            "path_mappings": [
                {
                    "pattern": "CLAUDE.md",
                    "requires_all": ["agent-instructions"],
                },
                {
                    "pattern": ".template-sync/instruction-contracts.yml",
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
                "downstream_retention": "Downstream repositories keep marker data for syncs.",
            },
        }
    }


def _contracts(
    *,
    required_headings: list[str] | None = None,
    required_phrases: list[str] | None = None,
) -> dict[str, Any]:
    """Build a small instruction-contract fixture."""
    contract: dict[str, Any] = {
        "path": "CLAUDE.md",
        "requires_modules": ["agent-instructions"],
    }
    if required_headings is not None:
        contract["required_headings"] = required_headings
    if required_phrases is not None:
        contract["required_phrases"] = required_phrases
    return {"instruction_contracts": [contract]}


def _marker(
    included_modules: list[str],
    *,
    protected_decisions: list[dict[str, str]] | None = None,
    waivers: list[dict[str, str]] | None = None,
    protected_guide_waivers: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build a small schema-valid marker fixture."""
    # Legacy all-agent fixtures now state that selection explicitly.
    if "agent-instructions" in included_modules:
        included_modules = list(
            dict.fromkeys(
                [
                    *included_modules,
                    "agent-copilot",
                    "agent-codex",
                    "agent-claude",
                    "agent-cursor",
                    "agent-gemini",
                    "agent-hermes",
                ]
            )
        )
    template_sync: dict[str, Any] = {
        "source_repo": SOURCE_REPO,
        "last_reviewed_template_commit": FULL_SHA,
        "included_modules": included_modules,
    }
    if protected_decisions is not None:
        template_sync["protected_file_decisions"] = protected_decisions
    if waivers is not None:
        template_sync["instruction_contract_waivers"] = waivers
    if protected_guide_waivers is not None:
        template_sync["protected_guide_contract_waivers"] = protected_guide_waivers
    return {"template_sync": template_sync}


def _write_common_contract_repo(repo_root: Path, contracts: dict[str, Any]) -> None:
    """Write schemas, manifest, and instruction contracts to a fixture repository."""
    _copy_schemas(repo_root)
    _write_yaml(repo_root, ".template-sync/manifest.yml", _manifest())
    _write_yaml(repo_root, ".template-sync/instruction-contracts.yml", contracts)


def _run_validator(
    repo_root: Path, *extra_args: str, script: Path = SCRIPT_PATH
) -> subprocess.CompletedProcess[str]:
    """Run the instruction-contract validator against a fixture repository."""
    return subprocess.run(
        [
            sys.executable,
            str(script),
            "--repo-root",
            str(repo_root),
            *extra_args,
        ],
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def anchor_validator(monkeypatch: Any) -> Any:
    """Load the same validator core used by the public entry points."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    return importlib.import_module("instruction_contract_core")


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


def _scoped_policy() -> dict[str, Any]:
    """Provide an independent security/failure-truth oracle for parser tests."""
    return {
        "heading": "## Review decisions",
        "next_heading": None,
        "required_paragraphs": [
            "Agents MUST reject stale results.",
            "Retry delivery after 120 seconds, at most twice.",
        ],
        "required_tables": [
            {
                "headers": ["State", "Action", "Gate"],
                "rows": [
                    [
                        "Failed",
                        "Retry only failed service, at most three attempts",
                        "Not clean",
                    ],
                    [
                        "Stale",
                        "Count toward ten complete pending observations",
                        "Unknown",
                    ],
                    ["One clean service", "Continue the other service", "Incomplete"],
                    ["Both clean", "Reconcile all findings and CI", "Review complete"],
                ],
            }
        ],
    }


def _render_section(section: dict[str, Any]) -> str:
    """Render fixture input independently of the production Markdown parser."""
    paragraphs = list(section.get("required_paragraphs", []))
    tables: list[str] = []
    for table in section.get("required_tables", []):
        lines = ["| " + " | ".join(table["headers"]) + " |"]
        lines.append("| " + " | ".join("---" for _ in table["headers"]) + " |")
        lines.extend("| " + " | ".join(row) + " |" for row in table["rows"])
        tables.append("\n".join(lines))
    order = section.get(
        "required_block_order",
        ["paragraph"] * len(paragraphs) + ["table"] * len(tables),
    )
    blocks = [section["heading"]]
    for kind in order:
        blocks.append(paragraphs.pop(0) if kind == "paragraph" else tables.pop(0))
    columns = section.get("required_table_columns", [])
    if columns:
        header = "| " + " | ".join(columns) + " |"
        separator = "| " + " | ".join("---" for _ in columns) + " |"
        data = "| " + " | ".join(f"Value {offset + 1}" for offset in range(len(columns))) + " |"
        blocks.append(f"{header}\n{separator}\n{data}")
    if section.get("next_heading") is not None:
        blocks.append(section["next_heading"])
    return "\n\n".join(blocks) + "\n"


def _write_scoped_repo(tmp_path: Path, section: dict[str, Any], text: str) -> None:
    """Use a portable retained-agent fixture, never optional upstream files."""
    contracts = _contracts()
    contracts["instruction_contracts"][0]["required_sections"] = [section]
    _write_common_contract_repo(tmp_path, contracts)
    _write_text(tmp_path, "CLAUDE.md", text)
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(sorted({"agent-instructions", *section.get("requires_modules", [])})),
    )


def _waive_reported_inventory(tmp_path: Path, kind: str) -> str:
    """Authorize one observed native failure without mirroring the digest algorithm."""
    result = _run_validator(tmp_path, "--mode", "downstream", "--require-marker")
    assert result.returncode == 1, result.stdout + result.stderr
    match = re.search(r"section:## Review decisions:" + kind + r":[0-9a-f]{64}", result.stdout)
    assert match is not None, result.stdout
    anchor = match.group()
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        _marker(
            ["agent-instructions"],
            waivers=[
                {
                    "path": "CLAUDE.md",
                    "anchor": anchor,
                    "reason": "One specific local deviation is accepted.",
                    "authorization_basis": "Owner authorized only the currently observed fixture deviation.",
                }
            ],
        ),
    )
    accepted = _run_validator(tmp_path, "--mode", "downstream", "--require-marker")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert "passed with waivers" in accepted.stdout
    return anchor


def _copy_mutation_surface(destination: Path) -> None:
    """Compose adapter and shared engine only for existing independent mutants.

    Mutations still act on the actual production engine text. The standalone
    suite separately exercises the uncomposed deployment and import boundary.
    """
    for directory in (SCRIPT_PATH.parent, CORE_PATH.parent):
        for source in directory.glob("*.py"):
            shutil.copyfile(source, destination / source.name)
    adapter = SCRIPT_PATH.read_text(encoding="utf-8")
    lines = adapter.splitlines(keepends=True)
    for node in reversed(ast.parse(adapter).body):
        if isinstance(node, ast.ImportFrom) and node.module in {
            "instruction_contract_core",
            "__future__",
        }:
            del lines[node.lineno - 1 : node.end_lineno]
    composed = CORE_PATH.read_text(encoding="utf-8") + "\n" + "".join(lines)
    (destination / SCRIPT_PATH.name).write_text(composed, encoding="utf-8")
