"""Independent downstream deployment and failure controls for instruction profiles."""

from __future__ import annotations

import errno
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

pytestmark = pytest.mark.upstream_template_only

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = (
    ".github/scripts/instruction_contract_core.py",
    ".github/scripts/instruction_contract_support.py",
    ".github/scripts/validate_instruction_profile.py",
    "schemas/instruction-profile.schema.json",
    "schemas/instruction-contracts.schema.json",
)


def write(root: Path, path: str, value: str) -> None:
    """Write one bounded fixture input."""
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(value, encoding="utf-8", newline="\n")


def profile(root: Path, modules: list[str] | None = None) -> dict[str, Any]:
    """Create a standalone deployment containing no sync files or Python project."""
    for path in RUNTIME:
        write(root, path, (ROOT / path).read_text(encoding="utf-8"))
    document: dict[str, Any] = {
        "version": 1,
        "mode": "standalone",
        "modules": modules or ["agent-instructions", "instruction-enforcement", "baseline"],
        "exceptions": [],
    }
    write(root, ".github/instruction-profile.yml", yaml.safe_dump(document))
    write(
        root,
        ".github/instruction-contracts.yml",
        yaml.safe_dump(
            {
                "instruction_contracts": [
                    {
                        "path": "AGENTS.md",
                        "requires_modules": ["agent-instructions"],
                        "required_phrases": [
                            "Agents MUST validate.",
                            "Agents MUST preserve authority.",
                        ],
                    }
                ],
            }
        ),
    )
    write(root, "AGENTS.md", "Agents MUST validate.\nAgents MUST preserve authority.\n")
    return document


def test_profile_listing_failure_stops_before_read_or_mode(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """The real profile entry point preserves a safe listing failure before its early mode."""
    profile(tmp_path)
    monkeypatch.syspath_prepend(str(ROOT / ".github/scripts"))
    validator = importlib.import_module("validate_instruction_profile")
    options = ["--repo-root", str(tmp_path), "--print-required-phrase-mode"]
    assert validator.main(options) == 0
    assert capsys.readouterr().out == "structural\n"
    selected = tmp_path / ".github/instruction-profile.yml"
    marker = tmp_path / ".template-sync/marker.yml"
    iterdir, open_file, exists = Path.iterdir, Path.open, Path.exists
    fault = PermissionError(errno.EACCES, "denied", str(tmp_path / "private-canary"))

    def fail_listing(path: Path) -> Any:
        if path == tmp_path / ".github":
            raise fault
        return iterdir(path)

    def no_input_use(method: Any) -> Any:
        def checked(path: Path, *args: Any, **kwargs: Any) -> Any:
            assert path not in {selected, marker}, "Failed lookup reached profile read or mode"
            return method(path, *args, **kwargs)

        return checked

    monkeypatch.setattr(Path, "iterdir", fail_listing)
    monkeypatch.setattr(Path, "open", no_input_use(open_file))
    monkeypatch.setattr(Path, "exists", no_input_use(exists))
    assert validator.main(options) == 1
    output = capsys.readouterr()
    assert not output.out
    assert output.err == "ERROR: Cannot list input directory .github: PermissionError: denied.\n"
    assert str(tmp_path) not in output.err and "private-canary" not in output.err


def test_retained_support_listing_failure_stops_before_file_presence(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The retained-support receiver wraps the original error before inspecting required files."""
    monkeypatch.syspath_prepend(str(ROOT / ".template-sync/scripts"))
    validator = importlib.import_module("validate_downstream_adoption")
    core = importlib.import_module("instruction_contract_core")
    required = (
        *validator.REQUIRED_TEMPLATE_SYNC_SUPPORT_FILES,
        *validator.REQUIRED_TEMPLATE_SYNC_SCHEMA_FILES,
    )
    for relative in required:
        write(tmp_path, relative, "fixture\n")
    modules = {"template-sync-support"}
    assert validator.retained_support_file_failures(tmp_path, modules) == ()
    selected = {tmp_path / relative for relative in required}
    iterdir, is_file, open_file = Path.iterdir, Path.is_file, Path.open
    fault = OSError(errno.EIO, None, str(tmp_path / "private-canary"))

    def fail_listing(path: Path) -> Any:
        if path == tmp_path:
            raise fault
        return iterdir(path)

    def no_input_use(method: Any) -> Any:
        def checked(path: Path, *args: Any, **kwargs: Any) -> Any:
            assert path not in selected, "Failed lookup reached retained input presence or read"
            return method(path, *args, **kwargs)

        return checked

    monkeypatch.setattr(Path, "iterdir", fail_listing)
    monkeypatch.setattr(Path, "is_file", no_input_use(is_file))
    monkeypatch.setattr(Path, "open", no_input_use(open_file))
    with pytest.raises(validator.DownstreamAdoptionValidationError) as raised:
        validator.retained_support_file_failures(tmp_path, modules)
    assert str(raised.value) == "Cannot list input directory .: OSError: I/O error."
    assert isinstance(raised.value.__cause__, core.InstructionContractValidationError)
    assert raised.value.__cause__.__cause__ is fault
    assert str(tmp_path) not in str(raised.value) and "private-canary" not in str(raised.value)


def run(root: Path, *options: str) -> subprocess.CompletedProcess[str]:
    """Execute the deployed CLI so missing imports and native failures are visible."""
    return subprocess.run(
        [sys.executable, str(root / RUNTIME[2]), "--repo-root", str(root), *options],
        check=False,
        capture_output=True,
        text=True,
    )


CURSOR_RULES = ".cursor/rules/repository-instructions.mdc"
CONSTITUTION = ".github/copilot-instructions.md"
AZURE_PROTOCOL = "## Azure DevOps PR Review Protocol"
AZURE_SUBSECTION = "### Azure DevOps Services with Azure Repos"
AZURE_SUPPORT_GUIDE = "docs/azure-devops-support.md"
GITHUB_REVIEW_CLAUSE = (
    "The GitHub plugin protocol and GitHub Copilot review workflows remain the primary/default "
    "protocol for GitHub-hosted repositories."
)
CURSOR_AZURE_CLAUSE = "Use this protocol only for Azure DevOps Services pull requests"
AZURE_PROFILE_FINDINGS = {
    "cursor-section": (
        CURSOR_RULES,
        "cursor-azure-devops-pr-review-protocol",
        f"stale:cursor-azure-devops-pr-review-protocol:heading:{AZURE_PROTOCOL}",
    ),
    "constitution-section": (
        CONSTITUTION,
        "copilot-instructions-azure-devops-services-with-azure-repos",
        f"stale:copilot-instructions-azure-devops-services-with-azure-repos:heading:{AZURE_SUBSECTION}",
    ),
    "cursor-reference": (
        CURSOR_RULES,
        "cursor-azure-devops-support-guide-path",
        f"reference:cursor-azure-devops-support-guide-path:prose-reference:{AZURE_SUPPORT_GUIDE}",
    ),
}


def _install_azure_profile_fixture(
    root: Path, *, mode: str, extra_modules: tuple[str, ...] = (), cursor: bool = True
) -> tuple[dict[str, Any], dict[str, str]]:
    """Install the shipped catalog, applicable guides and the selected CLI runtime."""
    with pytest.MonkeyPatch.context() as imports:
        imports.syspath_prepend(str(ROOT / ".template-sync/scripts"))
        from template_sync_materialization_helpers import remove_inline_blocks_for_modules

    modules = {
        "agent-instructions",
        "instruction-enforcement",
        "baseline",
        "agent-codex",
        *extra_modules,
    }
    if cursor:
        modules.add("agent-cursor")
    catalog_path = ".github/instruction-contracts.yml"
    if mode == "marker":
        modules.add("template-sync-support")
        catalog_path = ".template-sync/instruction-contracts.yml"

    catalog_text = (ROOT / catalog_path).read_text(encoding="utf-8")
    write(root, catalog_path, catalog_text)
    for relative in RUNTIME:
        write(root, relative, (ROOT / relative).read_text(encoding="utf-8"))

    sources = {}
    for contract in yaml.safe_load(catalog_text)["instruction_contracts"]:
        if not modules.issuperset(contract["requires_modules"]):
            continue
        relative = contract["path"]
        sources[relative] = remove_inline_blocks_for_modules(
            (ROOT / relative).read_text(encoding="utf-8"), modules, relative_path=relative
        )
        write(root, relative, sources[relative])

    document: dict[str, Any] = {"version": 1, "mode": mode}
    if mode == "marker":
        document["context"] = "downstream"
        for relative in (
            ".template-sync/scripts/validate_instruction_contracts.py",
            ".template-sync/scripts/validate_marker.py",
            ".template-sync/scripts/template_sync_materialization_helpers.py",
            ".template-sync/manifest.yml",
            "schemas/template-sync-manifest.schema.json",
            "schemas/template-sync-marker.schema.json",
            "schemas/template-sync-instruction-contracts.schema.json",
        ):
            write(root, relative, (ROOT / relative).read_text(encoding="utf-8"))
        write(
            root,
            ".template-sync/marker.yml",
            yaml.safe_dump(
                {
                    "template_sync": {
                        "source_repo": "https://github.com/franklesniak/copilot-repo-template",
                        "included_modules": sorted(modules),
                    }
                }
            ),
        )
        assert not (root / ".github/instruction-contracts.yml").exists()
    else:
        document.update(modules=sorted(modules), exceptions=[])
        assert not (root / ".template-sync").exists()
    write(root, ".github/instruction-profile.yml", yaml.safe_dump(document))

    if "azure-devops-collaboration" not in modules:
        for relative, heading, successor in (
            ("AGENTS.md", AZURE_PROTOCOL, "## PR Review Workflow (Codex-adapted)"),
            (CONSTITUTION, AZURE_SUBSECTION, "## Linting and Validation Configurations"),
            (CURSOR_RULES, AZURE_PROTOCOL, "---"),
        ):
            if relative in sources:
                source = sources[relative]
                start = source.index(f"\n{heading}\n")
                end = source.index(f"\n{successor}\n", start + 1)
                write(root, relative, source[:start] + source[end:])
    return document, sources


def _restore_azure_profile_finding(root: Path, sources: dict[str, str], finding: str) -> str:
    """Restore one shipped Azure section or the independently pruned prose reference."""
    relative, _, _ = AZURE_PROFILE_FINDINGS[finding]
    content = sources[relative]
    if finding == "cursor-reference":
        shipped = (ROOT / relative).read_text(encoding="utf-8")
        (reference_line,) = [line for line in shipped.splitlines() if AZURE_SUPPORT_GUIDE in line]
        content = (root / relative).read_text(encoding="utf-8") + f"\n{reference_line}\n"
    write(root, relative, content)
    return content


def _assert_azure_profile_findings(
    result: subprocess.CompletedProcess[str], expected: set[str]
) -> None:
    """Require exact source and diagnostic identity with no unrelated native failures."""
    assert result.returncode == int(bool(expected)), result.stdout + result.stderr
    assert not result.stderr
    assert "Missing required anchors:" not in result.stdout
    assert "Required instruction files absent" not in result.stdout
    assert ("Stale protected-guide sections requiring owner review:" in result.stdout) == bool(
        expected & {"cursor-section", "constitution-section"}
    )
    assert ("Stale protected-guide references requiring owner review:" in result.stdout) == (
        "cursor-reference" in expected
    )
    for finding, (relative, key, anchor) in AZURE_PROFILE_FINDINGS.items():
        if finding == "cursor-reference":
            diagnostic = (
                rf"  - {re.escape(relative)}:[0-9]+: {key}: "
                rf"prose-reference: {re.escape(AZURE_SUPPORT_GUIDE)} \("
            )
        else:
            heading = anchor.split(":heading:", 1)[1]
            diagnostic = rf"  - {re.escape(relative)}: {key}: stale heading: {heading} \("
        assert bool(re.search(diagnostic, result.stdout)) == (finding in expected)


@pytest.mark.parametrize("finding", tuple(AZURE_PROFILE_FINDINGS))
def test_standalone_scopes_shipped_azure_exceptions(tmp_path: Path, finding: str) -> None:
    """Bind each shipped Azure finding to its path, typed anchor and normalized content."""
    from tests.test_validate_instruction_contracts import assert_azure_catalog_parity

    document, sources = _install_azure_profile_fixture(tmp_path, mode="standalone")
    _assert_azure_profile_findings(run(tmp_path), set())
    content = _restore_azure_profile_finding(tmp_path, sources, finding)
    _assert_azure_profile_findings(run(tmp_path), {finding})
    relative, key, anchor = AZURE_PROFILE_FINDINGS[finding]

    catalog_path = ".github/instruction-contracts.yml"
    original_catalog = (tmp_path / catalog_path).read_text(encoding="utf-8")
    assert_azure_catalog_parity(tmp_path / catalog_path)
    catalog = yaml.safe_load(original_catalog)
    collection = (
        "protected_guide_reference_obligations"
        if finding == "cursor-reference"
        else "protected_guide_section_obligations"
    )
    (record,) = [item for item in catalog[collection] if item["key"] == key]
    catalog[collection].remove(record)
    write(tmp_path, catalog_path, yaml.safe_dump(catalog))
    _assert_azure_profile_findings(run(tmp_path), set())
    assert_azure_catalog_parity(tmp_path / catalog_path, missing_key=key)
    assert (tmp_path / relative).read_text(encoding="utf-8") == content
    write(tmp_path, catalog_path, original_catalog)
    _assert_azure_profile_findings(run(tmp_path), {finding})
    assert_azure_catalog_parity(tmp_path / catalog_path)

    declaration = {
        "path": relative,
        "anchor": anchor,
        "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "reason": "Fixture retains reviewed Azure guidance.",
        "authorization_basis": "Test owner authorizes this exact finding.",
    }
    profile_path = ".github/instruction-profile.yml"
    document["exceptions"] = [declaration]
    write(tmp_path, profile_path, yaml.safe_dump(document))
    original_bytes = content.replace("\n", "\r\n").encode("utf-8")
    (tmp_path / relative).write_bytes(original_bytes)
    accepted = run(tmp_path)
    _assert_azure_profile_findings(accepted, set())
    assert f"Applied local exception: {relative}: {anchor}" in accepted.stdout
    assert (tmp_path / relative).read_bytes() == original_bytes

    mutations = [
        {"path": "AGENTS.md"},
        {"anchor": anchor.replace(key, "different-azure-key")},
        {"content_sha256": "0" * 64},
    ]
    if finding == "cursor-reference":
        mutations.extend(
            (
                {"anchor": anchor.replace(":prose-reference:", ":markdown-relative-link:")},
                {"anchor": anchor.replace(AZURE_SUPPORT_GUIDE, "docs/different-guide.md")},
            )
        )
    for update in mutations:
        document["exceptions"] = [{**declaration, **update}]
        write(tmp_path, profile_path, yaml.safe_dump(document))
        rejected = run(tmp_path)
        assert rejected.returncode == 1, rejected.stdout + rejected.stderr
        assert "Exception does not match a current failure and exact content" in rejected.stderr
        assert "Applied local exception:" not in rejected.stdout

    document["exceptions"] = [declaration]
    write(tmp_path, profile_path, yaml.safe_dump(document))
    write(tmp_path, relative, content + "\nReviewed text has changed.\n")
    rejected = run(tmp_path)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "Exception does not match a current failure and exact content" in rejected.stderr
    assert "Applied local exception:" not in rejected.stdout
    document["exceptions"] = []
    write(tmp_path, profile_path, yaml.safe_dump(document))
    _assert_azure_profile_findings(run(tmp_path), {finding})
    assert not (tmp_path / ".template-sync").exists()


@pytest.mark.parametrize("finding", tuple(AZURE_PROFILE_FINDINGS))
def test_standalone_azure_exception_preserves_independent_missing_clause(
    tmp_path: Path, finding: str
) -> None:
    """An exact Azure exception leaves a missing clause in the same file visible."""
    document, sources = _install_azure_profile_fixture(tmp_path, mode="standalone")
    content = _restore_azure_profile_finding(tmp_path, sources, finding)
    relative, _, anchor = AZURE_PROFILE_FINDINGS[finding]
    if finding == "constitution-section":
        heading = "## Host-Specific PR Review Protocols"
        clause = GITHUB_REVIEW_CLAUSE
    else:
        heading = "## Canonical Instructions"
        clause = "This file intentionally keeps only a minimal inline summary"
    assert content.count(clause) == 1
    content = content.replace(clause, "The reviewed text has changed.")
    write(tmp_path, relative, content)
    document["exceptions"] = [
        {
            "path": relative,
            "anchor": anchor,
            "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "reason": "Fixture retains reviewed Azure guidance.",
            "authorization_basis": "Test owner authorizes this exact finding.",
        }
    ]
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    result = run(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"Applied local exception: {relative}: {anchor}" in result.stdout
    assert "Stale protected-guide sections requiring owner review:" not in result.stdout
    assert "Stale protected-guide references requiring owner review:" not in result.stdout
    assert (
        f"{relative}: missing required section content: section:{heading}:paragraph:"
        in result.stdout
    )


@pytest.mark.parametrize(
    "module", ["azure-devops-platform", "azure-pipelines", "azure-devops-collaboration"]
)
def test_standalone_cursor_reference_accepts_each_azure_module(tmp_path: Path, module: str) -> None:
    """The exact guide path is allowed by each supported Azure module on its own."""
    _, sources = _install_azure_profile_fixture(
        tmp_path, mode="standalone", extra_modules=(module,)
    )
    retained = (tmp_path / CURSOR_RULES).read_text(encoding="utf-8")
    if module != "azure-devops-collaboration":
        retained = _restore_azure_profile_finding(tmp_path, sources, "cursor-reference")
    assert AZURE_SUPPORT_GUIDE in retained
    _assert_azure_profile_findings(run(tmp_path), set())
    if module == "azure-devops-collaboration":
        assert retained.count(CURSOR_AZURE_CLAUSE) == 1
        write(tmp_path, CURSOR_RULES, retained.replace(CURSOR_AZURE_CLAUSE, "Changed scope"))
        result = run(tmp_path)
        assert result.returncode == 1, result.stdout + result.stderr
        assert (
            f"{CURSOR_RULES}: missing required section content: "
            f"section:{AZURE_PROTOCOL}:paragraph:"
        ) in result.stdout
        write(tmp_path, CURSOR_RULES, retained)
        catalog_path = ".github/instruction-contracts.yml"
        original = (tmp_path / catalog_path).read_text(encoding="utf-8")
        catalog = yaml.safe_load(original)
        (contract,) = [
            row for row in catalog["instruction_contracts"] if row["path"] == CONSTITUTION
        ]
        (parent,) = [
            section
            for section in contract["required_sections"]
            if section["heading"] == "## Host-Specific PR Review Protocols"
        ]
        assert parent["next_heading"] == AZURE_SUBSECTION
        parent["next_heading"] = None
        write(tmp_path, catalog_path, yaml.safe_dump(catalog))
        result = run(tmp_path)
        assert result.returncode == 1, result.stdout + result.stderr
        assert (
            f"{CONSTITUTION}: missing required section content: section:{parent['heading']}:boundary:"
            in result.stdout
        )
        write(tmp_path, catalog_path, original)
        _assert_azure_profile_findings(run(tmp_path), set())


def _assert_constitution_host_successor(root: Path, expected_successor: str) -> None:
    """Require the next live heading at the constitution's host protocol boundary."""
    source = (root / CONSTITUTION).read_text(encoding="utf-8")
    assert source.count(f"\n{expected_successor}\n") == 1
    text = source.replace(
        f"\n{expected_successor}\n", f"\n## Added host boundary\n\n{expected_successor}\n"
    )
    write(root, CONSTITUTION, text)
    result = run(root)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        f"{CONSTITUTION}: missing required section content: "
        "section:## Host-Specific PR Review Protocols:boundary:"
    ) in result.stdout


@pytest.mark.parametrize("mode", ["marker", "standalone"])
def test_profile_skips_azure_cursor_checks_with_agent_omitted(tmp_path: Path, mode: str) -> None:
    """Omitting Cursor and its file needs no exception or missing-file decision."""
    _install_azure_profile_fixture(tmp_path, mode=mode, cursor=False)
    assert not (tmp_path / CURSOR_RULES).exists()
    _assert_azure_profile_findings(run(tmp_path), set())


@pytest.mark.parametrize("mode", ["marker", "standalone"])
def test_profile_azure_section_and_reference_findings_are_independent(
    tmp_path: Path, mode: str
) -> None:
    """Live headings are independent and only standalone checks the Cursor prose."""
    _, sources = _install_azure_profile_fixture(tmp_path, mode=mode)
    clean = {
        relative: (tmp_path / relative).read_text(encoding="utf-8")
        for relative in (CURSOR_RULES, CONSTITUTION)
    }
    _assert_azure_profile_findings(run(tmp_path), set())
    write(tmp_path, CURSOR_RULES, clean[CURSOR_RULES] + f"\n```text\n{AZURE_PROTOCOL}\n```\n")
    _assert_azure_profile_findings(run(tmp_path), set())
    write(tmp_path, CURSOR_RULES, clean[CURSOR_RULES])
    reference_content = _restore_azure_profile_finding(tmp_path, sources, "cursor-reference")
    write(
        tmp_path,
        CURSOR_RULES,
        reference_content.replace(AZURE_SUPPORT_GUIDE, "docs/azure-devops-support-extra.md"),
    )
    _assert_azure_profile_findings(run(tmp_path), set())
    reference_findings = {"cursor-reference"} if mode == "standalone" else set()
    write(
        tmp_path,
        CURSOR_RULES,
        reference_content.replace(AZURE_SUPPORT_GUIDE, f"{AZURE_SUPPORT_GUIDE}.bak"),
    )
    _assert_azure_profile_findings(run(tmp_path), reference_findings)
    write(tmp_path, CURSOR_RULES, reference_content)
    _assert_azure_profile_findings(run(tmp_path), reference_findings)
    _restore_azure_profile_finding(tmp_path, sources, "cursor-section")
    _assert_azure_profile_findings(run(tmp_path), {"cursor-section"})
    _restore_azure_profile_finding(tmp_path, sources, "cursor-reference")
    _assert_azure_profile_findings(run(tmp_path), {"cursor-section", *reference_findings})
    constitution_content = _restore_azure_profile_finding(tmp_path, sources, "constitution-section")
    _assert_azure_profile_findings(
        run(tmp_path), {"cursor-section", "constitution-section", *reference_findings}
    )
    write(tmp_path, CURSOR_RULES, sources[CURSOR_RULES])
    _assert_azure_profile_findings(run(tmp_path), {"cursor-section", "constitution-section"})
    write(tmp_path, CONSTITUTION, clean[CONSTITUTION])
    _assert_azure_profile_findings(run(tmp_path), {"cursor-section"})
    write(tmp_path, CONSTITUTION, constitution_content)
    write(tmp_path, CURSOR_RULES, clean[CURSOR_RULES])
    _assert_azure_profile_findings(run(tmp_path), {"constitution-section"})
    write(tmp_path, CONSTITUTION, clean[CONSTITUTION])
    _assert_azure_profile_findings(run(tmp_path), set())
    _assert_constitution_host_successor(tmp_path, "## Linting and Validation Configurations")


def test_marker_profile_applies_only_the_exact_azure_section_waiver(tmp_path: Path) -> None:
    """Match the downstream adapter, preserving the other live section during a waiver."""
    _, sources = _install_azure_profile_fixture(tmp_path, mode="marker")
    cursor_content = _restore_azure_profile_finding(tmp_path, sources, "cursor-section")
    constitution_content = _restore_azure_profile_finding(tmp_path, sources, "constitution-section")
    marker_path = ".template-sync/marker.yml"
    marker = yaml.safe_load((tmp_path / marker_path).read_text(encoding="utf-8"))
    fields = marker["template_sync"]
    _, key, _ = AZURE_PROFILE_FINDINGS["cursor-section"]
    waiver = {
        "path": CURSOR_RULES,
        "contract_key": key,
        "target_module": "azure-devops-collaboration",
        "reason": "Fixture retains the Cursor Azure review protocol.",
        "authorization_basis": "Test owner authorizes this exact section.",
    }
    fields["protected_guide_contract_waivers"] = [waiver]
    write(tmp_path, marker_path, yaml.safe_dump(marker))
    result = run(tmp_path)
    _assert_azure_profile_findings(result, {"constitution-section"})
    assert "Protected guide contract waivers applied:" in result.stdout
    assert f"  - {CURSOR_RULES}: {key}\n" in result.stdout

    direct = subprocess.run(
        [
            sys.executable,
            str(tmp_path / ".template-sync/scripts/validate_instruction_contracts.py"),
            "--repo-root",
            str(tmp_path),
            "--mode",
            "downstream",
            "--require-marker",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert (direct.returncode, direct.stdout, direct.stderr) == (
        result.returncode,
        result.stdout,
        result.stderr,
    )

    for overrides in (
        [],
        [{"path": "AGENTS.md"}],
        [{"contract_key": AZURE_PROFILE_FINDINGS["constitution-section"][1]}],
        [{"target_module": "azure-devops-platform"}],
    ):
        fields["protected_guide_contract_waivers"] = [{**waiver, **update} for update in overrides]
        write(tmp_path, marker_path, yaml.safe_dump(marker))
        rejected = run(tmp_path)
        _assert_azure_profile_findings(rejected, {"constitution-section", "cursor-section"})
        assert "Protected guide contract waivers applied:" not in rejected.stdout

    fields["local_overrides"] = [
        {"path": CURSOR_RULES, "default_decision": "SKIP", "reason": "Fixture local file"}
    ]
    del fields["protected_guide_contract_waivers"]
    write(tmp_path, marker_path, yaml.safe_dump(marker))
    _assert_azure_profile_findings(run(tmp_path), {"constitution-section", "cursor-section"})
    assert (tmp_path / CURSOR_RULES).read_text(encoding="utf-8") == cursor_content
    assert (tmp_path / CONSTITUTION).read_text(encoding="utf-8") == constitution_content


@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["plain", "bom"])
@pytest.mark.parametrize("outside_metadata", [False, True])
def test_standalone_checks_required_content_after_alternate_metadata(
    tmp_path: Path, outside_metadata: bool, bom: str
) -> None:
    """Apply the alternate delimiter with the installed standalone entry point."""
    profile(tmp_path)
    assert not (tmp_path / ".template-sync").exists()
    path = ".github/decision-making-stakeholders.md"
    heading = "## Garden roles"
    phrase = "Gardeners review the seasonal notes."
    section_heading = "## Final confirmation"
    paragraph = "Publish the seasonal notes once."
    successor = "## Winter notes"
    checks = {
        "path": path,
        "requires_modules": ["agent-instructions"],
        "required_headings": [heading],
        "required_phrases": [phrase],
        "required_sections": [
            {
                "heading": section_heading,
                "next_heading": successor,
                "required_paragraphs": [paragraph],
            }
        ],
    }
    write(
        tmp_path,
        ".github/instruction-contracts.yml",
        yaml.safe_dump({"instruction_contracts": [checks]}),
    )
    policy = f"{heading}\n\n{phrase}\n\n{section_heading}\n\n{paragraph}\n\n{successor}\n"
    source = (
        "---\ntitle: Notes\n...\n\n" + policy if outside_metadata else "---\n" + policy + "...\n"
    )
    write(tmp_path, path, bom + source)
    result = run(tmp_path)
    assert "Mode: standalone" in result.stdout
    assert result.returncode == int(not outside_metadata), result.stdout + result.stderr
    for finding in (
        f"{path}: missing required heading: {heading}",
        f"{path}: missing required phrase: {phrase}",
        f"{path}: missing required section content:",
    ):
        assert (finding in result.stdout) is not outside_metadata


@pytest.mark.parametrize(
    ("spelling", "expected"),
    [
        (".github/Instruction-profile.yml", ".github/instruction-profile.yml"),
        ("schemas/Instruction-profile.schema.json", "schemas/instruction-profile.schema.json"),
        (".template-sync/Marker.yml", ".template-sync/marker.yml"),
        (".github/Instruction-contracts.yml", ".github/instruction-contracts.yml"),
        ("schemas/Instruction-contracts.schema.json", "schemas/instruction-contracts.schema.json"),
    ],
)
def test_standalone_rejects_fixed_input_spelling(
    tmp_path: Path, spelling: str, expected: str
) -> None:
    """Read the exact untracked files, but reject an alternate input before using it."""
    profile(tmp_path)
    control = run(tmp_path)
    assert control.returncode == 0, control.stderr
    path = tmp_path / expected
    if path.exists():
        staging = path.with_name("temporary-exact-spelling")
        path.rename(staging).rename(tmp_path / spelling)
    else:
        write(tmp_path, spelling, "{}\n")
    result = run(tmp_path)
    assert result.returncode == 1 and not result.stdout
    assert f"Incorrect spelling for {expected!r}: found {spelling!r}" in result.stderr
    assert "git mv" in result.stderr


@pytest.mark.parametrize(
    "expected",
    [
        ".github/instruction-profile.yml",
        ".template-sync/instruction-contracts.yml",
        "schemas/template-sync-instruction-contracts.schema.json",
        ".template-sync/marker.yml",
        "schemas/template-sync-marker.schema.json",
        ".template-sync/manifest.yml",
        "schemas/template-sync-manifest.schema.json",
    ],
)
def test_marker_validators_reject_all_fixed_inputs_before_optional_skip(
    tmp_path: Path, expected: str
) -> None:
    """A malformed alternate spelling fails before either entry point can skip or load it."""
    relative = Path(expected)
    spelling = relative.with_name(relative.name.upper()).as_posix()
    write(tmp_path, spelling, "[\n")
    for script, options in (
        ("validate_instruction_contracts.py", ("--mode", "downstream")),
        ("validate_downstream_adoption.py", ()),
    ):
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / ".template-sync/scripts" / script),
                "--repo-root",
                str(tmp_path),
                *options,
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1 and not result.stdout
        assert f"Incorrect spelling for {expected!r}: found {spelling!r}" in result.stderr


def test_marker_dispatch_rejects_misspelled_adapter_before_launch(tmp_path: Path) -> None:
    """Marker mode distinguishes a wrong spelling from a missing delegated command."""
    profile(tmp_path)
    write(
        tmp_path,
        ".github/instruction-profile.yml",
        "version: 1\nmode: marker\ncontext: downstream\n",
    )
    write(
        tmp_path,
        ".template-sync/scripts/Validate_instruction_contracts.py",
        "raise SystemExit(42)\n",
    )
    result = run(tmp_path)
    assert result.returncode == 1 and not result.stdout
    assert (
        "Incorrect spelling for '.template-sync/scripts/validate_instruction_contracts.py'"
        in result.stderr
    )


def test_retained_support_with_misspelled_profile_fails_before_skip(tmp_path: Path) -> None:
    """Retained profile support must distinguish a typo from profile absence."""
    write(tmp_path, ".github/scripts/validate_instruction_profile.py", "")
    write(tmp_path, ".github/Instruction-profile.yml", "[\n")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / ".template-sync/scripts/validate_instruction_contracts.py"),
            "--repo-root",
            str(tmp_path),
            "--mode",
            "downstream",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1 and not result.stdout
    assert "Incorrect spelling for '.github/instruction-profile.yml'" in result.stderr


@pytest.mark.parametrize("state", ["absent", "helper-only", "wrong-helper", "profile-and-helper"])
def test_retained_profile_tool_guard_is_independent(
    tmp_path: Path, monkeypatch: Any, state: str
) -> None:
    """The helper spelling guard preserves both legacy absence and required profile errors."""
    monkeypatch.syspath_prepend(str(ROOT / ".template-sync/scripts"))
    adapter = importlib.import_module("validate_instruction_contracts")
    helper = ".github/scripts/validate_instruction_profile.py"
    if state == "profile-and-helper":
        profile(tmp_path)
        write(
            tmp_path,
            ".github/instruction-profile.yml",
            "version: 1\nmode: marker\ncontext: downstream\n",
        )
    if state != "absent":
        selected = (
            helper.replace("validate_", "Validate_", 1) if state == "wrong-helper" else helper
        )
        write(tmp_path, selected, "")
    if state == "wrong-helper":
        original_is_file = Path.is_file

        def no_helper_use(path: Path, *args: Any, **kwargs: Any) -> bool:
            assert path != tmp_path / helper, "The helper was used before its spelling was checked."
            return original_is_file(path, *args, **kwargs)

        monkeypatch.setattr(Path, "is_file", no_helper_use)
        with pytest.raises(
            adapter.InstructionContractValidationError,
            match="Incorrect spelling.*validate_instruction_profile",
        ):
            adapter.load_marker_instruction_profile(tmp_path)
    elif state == "helper-only":
        with pytest.raises(
            adapter.InstructionContractValidationError,
            match="retained instruction profile is required",
        ):
            adapter.load_marker_instruction_profile(tmp_path)
    else:
        observed = adapter.load_marker_instruction_profile(tmp_path)
        assert (observed is None) is (state == "absent")
        if observed is not None:
            assert observed["mode"] == "marker" and observed["context"] == "downstream"


@pytest.mark.parametrize("marker", ["absent", "marker.yml", "Marker.yml"])
def test_direct_upstream_profile_marker_guard(
    tmp_path: Path, monkeypatch: Any, marker: str
) -> None:
    """The profile reader itself distinguishes absence, exact conflict and wrong spelling."""
    profile(tmp_path)
    write(
        tmp_path,
        ".github/instruction-profile.yml",
        "version: 1\nmode: marker\ncontext: upstream-template\n",
    )
    if marker != "absent":
        write(tmp_path, ".template-sync/" + marker, "[\n")
    monkeypatch.syspath_prepend(str(ROOT / ".github/scripts"))
    core = importlib.import_module("instruction_contract_core")
    if marker == "absent":
        assert core.load_instruction_profile(tmp_path)["context"] == "upstream-template"
    else:
        expected = (
            "Conflicting modes: the upstream-template profile"
            if marker == "marker.yml"
            else "Incorrect spelling.*marker.yml"
        )
        with pytest.raises(core.InstructionContractValidationError, match=expected):
            core.load_instruction_profile(tmp_path)


def test_print_profile_mode_reports_actionable_missing_git(tmp_path: Path) -> None:
    """A required own-index lookup names Git and its remedy before the early print route."""
    profile(tmp_path)
    (tmp_path / ".git").mkdir()
    environment = dict(os.environ, PATH="")
    result = subprocess.run(
        [
            sys.executable,
            str(tmp_path / RUNTIME[2]),
            "--repo-root",
            str(tmp_path),
            "--print-required-phrase-mode",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    assert result.returncode == 1 and not result.stdout
    assert result.stderr == (
        "ERROR: Git is required to inspect the selected repository's index. "
        "Install Git and ensure it is on PATH.\n"
    )


def test_standalone_combines_raw_and_loaded_claude_import_lines(tmp_path: Path) -> None:
    """Run the deployed core with a frontmatter fence and an original-source import."""
    profile(tmp_path)
    write(
        tmp_path,
        ".github/instruction-contracts.yml",
        yaml.safe_dump(
            {
                "instruction_contracts": [
                    {
                        "path": "CLAUDE.md",
                        "requires_modules": ["agent-instructions"],
                        "required_headings": ["# Fixture"],
                    }
                ]
            }
        ),
    )
    write(
        tmp_path,
        "CLAUDE.md",
        "---\nkey: yaml\n@legacy.md#fragment\nexample: |\n  ```\n---\n@loaded.md\n\n# Fixture\n",
    )
    result = run(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Mode: standalone" in result.stdout
    assert "Missing required anchors:" not in result.stdout
    assert result.stdout.split("Active Claude imports:\n", 1)[1].splitlines() == [
        "  - CLAUDE.md:3: @legacy.md#fragment",
        "  - CLAUDE.md:7: @loaded.md",
    ]


def deploy_without_sync(tmp_path: Path, excluded: set[str]) -> None:
    """Build a real selected tree, then physically remove its sync support files."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    import materialize_downstream_adoption as adoption
    from instruction_profile_migration import render_instruction_profile
    from template_sync_materialization_helpers import (
        iter_safe_repository_files,
        parse_manifest_mappings,
        selected_relation_for_path,
    )

    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    modules, mappings = parse_manifest_mappings(manifest)
    selected = set(modules) - excluded
    summary = adoption.Summary(
        retained_modules=sorted(selected),
        excluded_modules=["template-sync-support", "python"],
        default_adoption_mode="minimal-preservation",
    )
    adoption.write_staged_candidate(
        template_root=ROOT,
        staging_root=tmp_path,
        mappings=mappings,
        included_modules=selected,
        summary=summary,
    )
    render_instruction_profile(
        staging_root=tmp_path,
        target_root=tmp_path / "empty-target",
        marker_document={"template_sync": {"included_modules": sorted(selected)}},
    )
    # Independently copy and then physically remove all concrete support-owned
    # files, so success cannot be explained by a retained hidden dependency.
    support_paths: list[str] = []
    for relative in iter_safe_repository_files(ROOT)[0]:
        relation = selected_relation_for_path(relative, mappings)
        if (
            relation is not None
            and not relation.is_retained_by(selected)
            and relation.is_retained_by(selected | {"template-sync-support"})
        ):
            destination = tmp_path / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)
            support_paths.append(relative)
    assert "schemas/template-sync-marker.schema.json" in support_paths
    assert {
        "tests/instruction_contract_test_support.py",
        "tests/test_instruction_input_spellings.py",
        "tests/test_validate_instruction_contracts.py",
        "tests/test_validate_instruction_contracts_claude.py",
        "tests/test_validate_instruction_contracts_rendered.py",
    }.issubset(support_paths)
    for relative in support_paths:
        (tmp_path / relative).unlink()
    shutil.rmtree(tmp_path / ".template-sync")
    assert not (tmp_path / ".template-sync").exists()
    assert not any((tmp_path / relative).exists() for relative in support_paths)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            relation = selected_relation_for_path(path.relative_to(tmp_path).as_posix(), mappings)
            assert relation is None or relation.is_retained_by(selected)


@pytest.mark.parametrize(
    "excluded",
    [
        {"template-sync-support", "python"},
        {"template-sync-support", "python", "baseline", "azure-pipelines"},
        {"template-sync-support", "python", "baseline", "github-actions"},
        {"template-sync-support", "python", "powershell"},
        {"template-sync-support", "python", "terraform"},
        {
            "template-sync-support",
            "python",
            "powershell",
            "terraform",
            "agent-claude",
            "agent-cursor",
            "agent-gemini",
            "agent-hermes",
            "agent-copilot",
        },
    ],
)
def test_standalone_runs_after_sync_owned_files_are_physically_deleted(
    tmp_path: Path, excluded: set[str]
) -> None:
    """A real selected tree survives deletion of every support-owned path."""
    deploy_without_sync(tmp_path, excluded)
    result = run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (tmp_path / "pyproject.toml").exists()
    assert "Mode: standalone" in result.stdout
    if excluded == {"template-sync-support", "python"}:
        canonical = tmp_path / ".github/copilot-instructions.md"
        policy = canonical.read_text(encoding="utf-8")
        limit = "Keep one batch of at most three required owner responses."
        assert policy.count(limit) == 1
        canonical.write_text(
            policy.replace(limit, "Use a separate unlimited batch for each agent."),
            encoding="utf-8",
        )
        weakened = run(tmp_path)
        assert weakened.returncode == 1, weakened.stdout + weakened.stderr
        assert (
            "section:### Owner decisions and authorization requests:paragraph:" in weakened.stdout
        )
        canonical.write_text(policy, encoding="utf-8")
    agents_path = tmp_path / "AGENTS.md"
    if agents_path.exists():
        intact = agents_path.read_text(encoding="utf-8")
        anchor = "## PR Review Workflow (Codex-adapted)"
        assert intact.count(anchor) == 1
        agents_path.write_text(intact.replace(anchor, "## Removed protocol"), encoding="utf-8")
        weakened = run(tmp_path)
        assert weakened.returncode == 1, weakened.stdout + weakened.stderr
        assert anchor in weakened.stdout


@pytest.mark.parametrize(
    "bad",
    [
        "missing",
        "malformed",
        "no-modules",
        "unknown-module",
        "conflicting-modules",
        "conflicting-marker",
        "no-runner",
    ],
)
def test_invalid_applicability_is_native_failure(tmp_path: Path, bad: str) -> None:
    """No missing applicability input silently chooses all or no obligations."""
    document = profile(tmp_path)
    path = tmp_path / ".github/instruction-profile.yml"
    if bad == "missing":
        path.unlink()
    elif bad == "malformed":
        path.write_text("[", encoding="utf-8")
    else:
        if bad == "no-modules":
            del document["modules"]
        elif bad == "unknown-module":
            document["modules"].append("unknown")
        elif bad == "conflicting-modules":
            document["modules"].append("template-sync-support")
        elif bad == "conflicting-marker":
            write(tmp_path, ".template-sync/marker.yml", "invalid but conflicting\n")
        elif bad == "no-runner":
            document["modules"].remove("baseline")
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
    result = run(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    if bad == "conflicting-marker":
        assert (
            "Conflicting modes: remove the reviewed marker during standalone migration."
            in result.stderr
        )
        assert "Incorrect spelling" not in result.stderr


@pytest.mark.parametrize(
    "thematic_break",
    [pytest.param("", id="plain"), pytest.param("---\n", id="thematic-break")],
)
@pytest.mark.parametrize("phrase_break", [" ", "\n "], ids=["single-line", "soft-wrap"])
def test_roster_shape_in_standalone_without_sync_support(
    tmp_path: Path, thematic_break: str, phrase_break: str
) -> None:
    """The installed profile validates grouped local rows using the standalone schema."""
    profile(tmp_path)
    roster_path = ".github/decision-making-stakeholders.md"
    write(
        tmp_path,
        ".github/instruction-contracts.yml",
        yaml.safe_dump(
            {
                "instruction_contracts": [
                    {
                        "path": roster_path,
                        "requires_modules": ["agent-instructions"],
                        "required_headings": ["## Scope"],
                        "required_phrases": ["Read every configured perspective."],
                        "required_sections": [
                            {
                                "heading": "## Stakeholders",
                                "next_heading": "## Checks and research sources",
                                "required_table_columns": ["ID", "Stakeholder", "What they need"],
                            }
                        ],
                    }
                ]
            }
        ),
    )
    source = (
        "## Scope\n\n"
        f"Read every configured{phrase_break}perspective.\n\n"
        "## Stakeholders\n\n"
        "### On call\n\n"
        "| ID | Stakeholder | What they need | Local notes |\n"
        "| --- | --- | --- | --- |\n"
        "| R1 | Opérateur | Latest supported release | |\n"
        f"{thematic_break}\n"
        "### Contributors\n\n"
        "Stakeholder | What they need | ID\n"
        ":--- | ---: | :---:\n"
        "Maintainer | Predictable `x\\|y` output | R2\n\n"
        "## Checks and research sources\n"
    )
    write(tmp_path, roster_path, source)
    assert not (tmp_path / ".template-sync").exists()
    clean = run(tmp_path)
    assert clean.returncode == 0, clean.stdout + clean.stderr

    write(tmp_path, roster_path, source.replace("| R2", "| R1"))
    invalid = run(tmp_path)
    assert invalid.returncode == 1, invalid.stdout + invalid.stderr
    assert "section:## Stakeholders:table-columns:" in invalid.stdout

    hidden = source.replace(
        f"## Scope\n\nRead every configured{phrase_break}perspective.",
        "<!--\n## Scope\n\nRead every configured perspective.\n-->",
    )
    write(tmp_path, roster_path, hidden)
    invalid = run(tmp_path)
    assert invalid.returncode == 1, invalid.stdout + invalid.stderr
    assert "## Scope" in invalid.stdout
    assert "Read every configured perspective." in invalid.stdout

    if phrase_break != " ":
        separate_blocks = source.replace(
            f"Read every configured{phrase_break}perspective.",
            "Read every configured\n## perspective.",
        )
        write(tmp_path, roster_path, separate_blocks)
        invalid = run(tmp_path)
        assert invalid.returncode == 1, invalid.stdout + invalid.stderr
        assert "Read every configured perspective." in invalid.stdout


POLICY_TABLE = "| State | Action |\n| --- | --- |\n| Ready | Save |"


def _standalone_policy_table_profile(
    root: Path, *, following_paragraph: str | None, following_section: bool
) -> dict[str, Any]:
    """Deploy the standalone validator with a required table and adjacent policy clauses."""
    document = profile(root)
    rules: dict[str, Any] = {
        "heading": "## Rules",
        "next_heading": "## Review" if following_section else None,
        "required_tables": [{"headers": ["State", "Action"], "rows": [["Ready", "Save"]]}],
    }
    if following_paragraph is not None:
        rules["required_paragraphs"] = [following_paragraph]
        rules["required_block_order"] = ["table", "paragraph"]
    sections = [rules]
    if following_section:
        sections.append(
            {
                "heading": "## Review",
                "next_heading": None,
                "required_paragraphs": ["Review the copy."],
            }
        )
    catalog = {
        "instruction_contracts": [
            {
                "path": "AGENTS.md",
                "requires_modules": ["agent-instructions"],
                "required_sections": sections,
            }
        ]
    }
    write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
    return document


@pytest.mark.parametrize(
    ("suffix", "following_paragraph", "following_section"),
    [
        pytest.param("\n\nKeep a copy.\n", "Keep a copy.", False, id="blank"),
        pytest.param("", None, False, id="end-of-section"),
        pytest.param("\n## Review\n\nReview the copy.\n", None, True, id="heading"),
    ],
)
def test_standalone_policy_table_boundary_accepts_explicit_endings(
    tmp_path: Path, suffix: str, following_paragraph: str | None, following_section: bool
) -> None:
    """The installed validator accepts a blank, EOF, or a following heading."""
    _standalone_policy_table_profile(
        tmp_path, following_paragraph=following_paragraph, following_section=following_section
    )
    write(tmp_path, "AGENTS.md", f"## Rules\n\n{POLICY_TABLE}{suffix}")
    result = run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Mode: standalone" in result.stdout
    assert "Missing required anchors:" not in result.stdout


def test_standalone_policy_table_boundary_exception_keeps_block_order(tmp_path: Path) -> None:
    document = _standalone_policy_table_profile(
        tmp_path, following_paragraph="Keep a copy.", following_section=False
    )
    source = f"## Rules\n\nKeep a copy.\n\n{POLICY_TABLE}\nExtra.\n"
    write(tmp_path, "AGENTS.md", source)
    rejected = run(tmp_path)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    prefix = "  - AGENTS.md: missing required section content: section:## Rules:"
    table = re.search(rf"^{re.escape(prefix)}tables:[0-9a-f]{{64}}$", rejected.stdout, re.MULTILINE)
    order = re.search(rf"^{re.escape(prefix)}blocks:[0-9a-f]{{64}}$", rejected.stdout, re.MULTILINE)
    assert table is not None and order is not None, rejected.stdout
    table_anchor = table.group().removeprefix("  - AGENTS.md: missing required section content: ")
    document["exceptions"] = [
        {
            "path": "AGENTS.md",
            "anchor": table_anchor,
            "content_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "reason": "Owner accepts this one table ending in the fixture.",
            "authorization_basis": "Exact unchanged table failure identity.",
        }
    ]
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    waived = run(tmp_path)
    assert waived.returncode == 1, waived.stdout + waived.stderr
    lines = waived.stdout.splitlines()
    assert f"Applied local exception: AGENTS.md: {table_anchor}" in lines
    assert table.group() not in lines
    assert order.group() in lines


@pytest.mark.parametrize("paragraph", ["Keep a copy.", "- Keep a copy."], ids=["prose", "list"])
def test_standalone_policy_table_boundary_exception_is_exact(
    tmp_path: Path, paragraph: str
) -> None:
    """A table exception leaves the adjacent clause and separate section failures."""
    document = _standalone_policy_table_profile(
        tmp_path, following_paragraph=paragraph, following_section=True
    )
    source = f"## Rules\n\n{POLICY_TABLE}\n{paragraph}\n\n## Review\n"
    write(tmp_path, "AGENTS.md", source)
    rejected = run(tmp_path)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    missing_prefix = "  - AGENTS.md: missing required section content: "
    table = re.search(
        rf"^{re.escape(missing_prefix)}(section:## Rules:tables:[0-9a-f]{{64}})$",
        rejected.stdout,
        re.MULTILINE,
    )
    assert table is not None, rejected.stdout
    table_anchor = table.group(1)
    adjacent_digest = hashlib.sha256(paragraph.encode("utf-8")).hexdigest()
    adjacent_failure = f"{missing_prefix}section:## Rules:paragraph:{adjacent_digest}"
    review_digest = hashlib.sha256(b"Review the copy.").hexdigest()
    independent_failure = f"{missing_prefix}section:## Review:paragraph:{review_digest}"
    rejected_lines = rejected.stdout.splitlines()
    assert adjacent_failure in rejected_lines, rejected.stdout
    assert independent_failure in rejected_lines, rejected.stdout

    declaration = {
        "path": "AGENTS.md",
        "anchor": table_anchor,
        "content_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "reason": "Owner accepts this table ending in the fixture.",
        "authorization_basis": "Fixture owner declaration for this table failure.",
    }
    document["exceptions"] = [declaration]
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    waived = run(tmp_path)
    assert waived.returncode == 1, waived.stdout + waived.stderr
    report_lines = waived.stdout.splitlines()
    assert f"Applied local exception: AGENTS.md: {table_anchor}" in report_lines
    assert f"{missing_prefix}{table_anchor}" not in report_lines
    assert adjacent_failure in report_lines, waived.stdout
    assert independent_failure in report_lines, waived.stdout

    different_digest = hashlib.sha256(b"Different fixture content.").hexdigest()
    for different_declaration in (
        {**declaration, "anchor": f"section:## Rules:tables:{different_digest}"},
        {**declaration, "content_sha256": different_digest},
    ):
        document["exceptions"] = [different_declaration]
        write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
        mismatch = run(tmp_path)
        assert mismatch.returncode == 1, mismatch.stdout + mismatch.stderr
        assert "Exception does not match a current failure and exact content" in mismatch.stderr
        assert "Applied local exception:" not in mismatch.stdout


def test_required_phrase_mode_report_uses_only_the_canonical_profile(tmp_path: Path) -> None:
    """Dependency provisioning can read the mode before installing optional packages."""
    profile(tmp_path)
    write(tmp_path, ".github/instruction-contracts.yml", "[\n")
    result = run(tmp_path, "--print-required-phrase-mode")
    assert (result.returncode, result.stdout, result.stderr) == (0, "structural\n", "")
    override = run(tmp_path, "--required-phrase-mode=rendered")
    assert override.returncode == 2
    (tmp_path / ".github/instruction-profile.yml").unlink()
    missing = run(tmp_path, "--print-required-phrase-mode")
    assert missing.returncode == 1 and not missing.stdout
    assert ".github/instruction-profile.yml" in missing.stderr


@pytest.mark.parametrize("marker", [False, True], ids=["standalone", "marker"])
@pytest.mark.parametrize(
    "value",
    [None, True, 42, ["rendered"], {"mode": "rendered"}, "", " rendered ", "Rendered", "unknown"],
)
def test_required_phrase_mode_rejects_invalid_profile_values(
    tmp_path: Path, marker: bool, value: object
) -> None:
    """Reject an invalid mode before optional package or contract selection."""
    document = profile(tmp_path)
    if marker:
        document = {"version": 1, "mode": "marker", "context": "upstream-template"}
    document["required_phrase_mode"] = value
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))

    result = run(tmp_path, "--print-required-phrase-mode")

    assert result.returncode == 1 and not result.stdout
    assert "required_phrase_mode" in result.stderr


def test_required_phrase_mode_ignores_environment_and_rejects_catalog_selection(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Only the checked profile selects a mode."""
    profile(tmp_path)
    monkeypatch.setenv("REQUIRED_PHRASE_MODE", "rendered")
    monkeypatch.setenv("INSTRUCTION_REQUIRED_PHRASE_MODE", "rendered")
    result = run(tmp_path, "--print-required-phrase-mode")
    assert (result.returncode, result.stdout, result.stderr) == (0, "structural\n", "")

    catalog = tmp_path / ".github/instruction-contracts.yml"
    with catalog.open("a", encoding="utf-8", newline="\n") as document:
        document.write("required_phrase_mode: rendered\n")
    result = run(tmp_path)
    assert result.returncode == 1 and not result.stdout
    assert "required_phrase_mode" in result.stderr


def test_upstream_profile_rejects_competing_marker_in_active_routes(tmp_path: Path) -> None:
    """The common dispatcher, mode probe and marker hooks reject the same conflict."""
    profile(tmp_path)
    write(
        tmp_path,
        ".github/instruction-profile.yml",
        "version: 1\nmode: marker\ncontext: upstream-template\n",
    )
    write(tmp_path, ".template-sync/marker.yml", "{}\n")
    adapter = ROOT / ".template-sync/scripts/validate_instruction_contracts.py"
    command = [sys.executable, str(adapter), "--repo-root", str(tmp_path)]
    for result in (
        run(tmp_path),
        run(tmp_path, "--print-required-phrase-mode"),
        subprocess.run(
            [*command, "--mode", "upstream-template", "--skip-if-marker-present"],
            check=False,
            capture_output=True,
            text=True,
        ),
        subprocess.run(
            [*command, "--mode", "downstream"],
            check=False,
            capture_output=True,
            text=True,
        ),
    ):
        assert result.returncode == 1 and not result.stdout
        assert "upstream-template profile cannot coexist with a downstream marker" in result.stderr


def test_marker_context_requires_missing_marker(tmp_path: Path) -> None:
    """An explicit downstream context never falls back to upstream-template."""
    profile(tmp_path)
    for source in (ROOT / ".template-sync/scripts").glob("*.py"):
        write(tmp_path, ".template-sync/scripts/" + source.name, source.read_text(encoding="utf-8"))
    write(
        tmp_path,
        ".github/instruction-profile.yml",
        "version: 1\nmode: marker\ncontext: downstream\n",
    )
    result = run(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Marker is required" in result.stderr


def marker_profile_fixture(root: Path) -> dict[str, Any]:
    """Install the shared downstream adapter with one selected contract."""
    profile(root)
    retained = (
        ".template-sync/scripts/validate_instruction_contracts.py",
        ".template-sync/scripts/validate_marker.py",
        ".template-sync/scripts/template_sync_materialization_helpers.py",
        ".template-sync/manifest.yml",
        "schemas/template-sync-instruction-contracts.schema.json",
        "schemas/template-sync-manifest.schema.json",
        "schemas/template-sync-marker.schema.json",
    )
    for path in retained:
        write(root, path, (ROOT / path).read_text(encoding="utf-8"))
    contracts = (root / ".github/instruction-contracts.yml").read_text(encoding="utf-8")
    write(root, ".template-sync/instruction-contracts.yml", contracts)
    write(
        root, ".github/instruction-profile.yml", "version: 1\nmode: marker\ncontext: downstream\n"
    )
    return {
        "template_sync": {
            "source_repo": "https://github.com/franklesniak/copilot-repo-template.git",
            "last_reviewed_template_commit": "a" * 40,
            "included_modules": ["agent-instructions", "agent-codex"],
        }
    }


FIXTURE_PROTECTED_REMOVAL = {
    "path": "AGENTS.md",
    "decision": "REMOVE-LOCAL",
    "authorization_basis": "Fixture owner authorized removal.",
    "authorized_scope": "AGENTS.md only.",
    "reason": "Fixture replaces the entry point.",
}


@pytest.mark.parametrize("entry_point", ["direct", "profile"])
@pytest.mark.parametrize(
    "case",
    [
        "present",
        "missing",
        "removed",
        "unselected",
        "unknown-module-in-schema",
        "duplicate",
        "mismatched-override",
        "deferred-conflict",
        "unavailable",
    ],
)
def test_downstream_entry_points_validate_the_selected_decisions(
    tmp_path: Path, entry_point: str, case: str
) -> None:
    """Validate the exact marker and preserve genuine contract outcomes in both CLIs."""
    marker = marker_profile_fixture(tmp_path)
    default_marker = ".template-sync/marker.yml"
    marker_path = default_marker
    if entry_point == "direct":
        write(tmp_path, default_marker, yaml.safe_dump(marker))
        marker_path = ".template-sync/selected-marker.yml"
    state = marker["template_sync"]
    removal_cases = {"removed", "duplicate", "mismatched-override", "deferred-conflict"}
    if case in removal_cases | {"missing", "unselected"}:
        (tmp_path / "AGENTS.md").unlink()
    if case in removal_cases:
        decision = FIXTURE_PROTECTED_REMOVAL.copy()
        state["protected_file_decisions"] = [decision]
        if case == "duplicate":
            state["protected_file_decisions"].append(
                {**decision, "reason": "Second fixture record."}
            )
        if case == "mismatched-override":
            state["local_overrides"] = [
                {"path": "AGENTS.md", "default_decision": "SKIP", "reason": "Fixture conflict."}
            ]
        if case == "deferred-conflict":
            state["deferred_protected_candidates"] = [
                {
                    "path": "AGENTS.md",
                    "source_commit": "b" * 40,
                    "reason": "Fixture review pending.",
                }
            ]
    if case == "unknown-module-in-schema":
        state["included_modules"].append("undefined-fixture-module")
    if case == "unselected":
        state["included_modules"] = ["baseline"]
    if case == "unavailable":
        (tmp_path / "schemas/template-sync-marker.schema.json").unlink()
    write(tmp_path, marker_path, yaml.safe_dump(marker))

    if entry_point == "profile":
        result = run(tmp_path)
    else:
        result = subprocess.run(
            [
                sys.executable,
                str(tmp_path / ".template-sync/scripts/validate_instruction_contracts.py"),
                "--repo-root",
                str(tmp_path),
                "--mode",
                "downstream",
                "--require-marker",
                "--marker",
                marker_path,
            ],
            check=False,
            text=True,
            capture_output=True,
        )
    diagnostics = {
        "duplicate": "Duplicate protected_file_decisions path(s): AGENTS.md",
        "mismatched-override": "protected decision and local override decisions differ",
        "deferred-conflict": "deferred candidate is awaiting authorization",
        "unavailable": "template-sync-marker.schema.json",
        "unknown-module-in-schema": "'undefined-fixture-module' is not one of",
    }
    if case in diagnostics:
        assert result.returncode == 1 and not result.stdout, result.stdout + result.stderr
        assert result.stderr.startswith("ERROR:") and diagnostics[case] in result.stderr
    elif case == "missing":
        assert result.returncode == 1 and not result.stderr
        assert "Required instruction files absent without authorized removal:" in result.stdout
    else:
        assert result.returncode == 0 and not result.stderr, result.stdout + result.stderr
        assert "Instruction-contract validation passed" in result.stdout
        assert ("Authorized removals skipped:" in result.stdout) is (case == "removed")
        assert ("Contracts skipped by downstream module selection:" in result.stdout) is (
            case == "unselected"
        )


@pytest.mark.parametrize("case", ["verified", "rejected", "verification-error"])
def test_downstream_validates_one_marker_snapshot_before_contracts(
    tmp_path: Path, case: str
) -> None:
    """Only a verified snapshot reaches the contract engine in the installed adapter."""
    marker = marker_profile_fixture(tmp_path)
    removal = FIXTURE_PROTECTED_REMOVAL.copy()
    decisions = [removal]
    if case == "rejected":
        decisions.append({**removal, "reason": "Second fixture record."})
    marker["template_sync"]["protected_file_decisions"] = decisions
    (tmp_path / "AGENTS.md").unlink()
    selected = ".template-sync/selected-marker.yml"
    write(tmp_path, selected, yaml.safe_dump(marker))
    driver = """
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
selected, case = sys.argv[2:4]
sys.path.insert(0, str(root / ".template-sync/scripts"))
import validate_instruction_contracts as adapter
import template_sync_materialization_helpers as marker_helpers

load_document = adapter.load_schema_validated_yaml
parse_decisions = adapter.validate_marker.parse_marker_decision_data
validate_contracts = adapter.validate_contracts
events = []
selected_documents = []
verified_decisions = []

def load(path, schema, repo_root):
    document = load_document(path, schema, repo_root)
    if path == root / selected:
        selected_documents.append(document)
        events.append("read")
    return document

def reject_unavailable(*args, **kwargs):
    events.append("unavailable")
    raise adapter.validate_marker.MarkerValidationError("Fixture decision verification unavailable")

def verify(document, **kwargs):
    assert kwargs["validate_protected_decision_integrity"]
    assert len(selected_documents) == 1 and document is selected_documents[0]
    events.append("verify")
    result = parse_decisions(document, **kwargs)
    verified_decisions.append(result.protected_decisions)
    return result

def validate(**kwargs):
    events.append("contracts")
    assert len(verified_decisions[0]) == 1
    assert kwargs["protected_decisions"] is verified_decisions[0]
    return validate_contracts(**kwargs)

adapter.load_schema_validated_yaml = load
adapter.validate_marker.parse_marker_decision_data = verify
adapter.validate_contracts = validate
if case == "verification-error":
    marker_helpers.validate_protected_file_decisions = reject_unavailable
try:
    status = adapter.main(["--repo-root", str(root), "--mode", "downstream", "--marker", selected])
except SystemExit as error:
    status = error.code
expected = {
    "verified": ["read", "verify", "contracts"],
    "rejected": ["read", "verify"],
    "verification-error": ["read", "verify", "unavailable"],
}
assert events == expected[case], events
sys.exit(status)
"""
    result = subprocess.run(
        [sys.executable, "-c", driver, str(tmp_path), selected, case],
        check=False,
        capture_output=True,
        text=True,
    )
    if case == "verified":
        assert result.returncode == 0 and not result.stderr, result.stdout + result.stderr
        assert "Authorized removals skipped:" in result.stdout
    else:
        diagnostic = {
            "rejected": "Duplicate protected_file_decisions path(s): AGENTS.md",
            "verification-error": "Fixture decision verification unavailable",
        }[case]
        assert result.returncode == 1 and not result.stdout, result.stdout + result.stderr
        assert result.stderr == f"ERROR: {diagnostic}\n"


@pytest.mark.parametrize(
    ("included_modules", "checked_count"),
    [(["agent-instructions", "agent-codex"], 1), (["baseline"], 0)],
    ids=["active-contract", "no-active-contract"],
)
def test_downstream_rejects_duplicate_decision_outside_contract(
    tmp_path: Path, included_modules: list[str], checked_count: int
) -> None:
    """A record for a file outside the active catalog still requires integrity checks."""
    marker = marker_profile_fixture(tmp_path)
    decision = {
        **FIXTURE_PROTECTED_REMOVAL,
        "path": "CLAUDE.md",
        "authorized_scope": "CLAUDE.md only.",
    }
    decisions = [decision]
    marker["template_sync"]["protected_file_decisions"] = decisions
    marker["template_sync"]["included_modules"] = included_modules
    path = ".template-sync/marker.yml"
    write(tmp_path, path, yaml.safe_dump(marker))
    accepted = run(tmp_path)
    assert accepted.returncode == 0 and not accepted.stderr, accepted.stdout + accepted.stderr
    assert f"Contracts checked: {checked_count}" in accepted.stdout.splitlines()
    assert ("Contracts skipped by downstream module selection:" in accepted.stdout) is (
        checked_count == 0
    )
    assert "Authorized removals skipped:" not in accepted.stdout

    decisions.append({**decision, "reason": "Second fixture record."})
    write(tmp_path, path, yaml.safe_dump(marker))
    rejected = run(tmp_path)
    assert rejected.returncode == 1 and not rejected.stdout, rejected.stdout + rejected.stderr
    assert rejected.stderr == "ERROR: Duplicate protected_file_decisions path(s): CLAUDE.md\n"


@pytest.mark.parametrize(
    ("declarations", "diagnostic"),
    [
        (
            "required_phrase_mode: structural\nrequired_phrase_mode: rendered\n",
            "duplicate explicit mapping key",
        ),
        (
            "<<: {required_phrase_mode: rendered}\nrequired_phrase_mode: structural\n",
            "required_phrase_mode must be declared only at the top level",
        ),
    ],
)
def test_profile_phrase_selection_rejects_conflicting_yaml(
    tmp_path: Path, declarations: str, diagnostic: str
) -> None:
    """The production profile loader rejects misplaced and duplicate declarations."""
    profile(tmp_path)
    path = tmp_path / ".github/instruction-profile.yml"
    path.write_text(path.read_text(encoding="utf-8") + declarations, encoding="utf-8")
    result = run(tmp_path)
    assert result.returncode == 1
    assert diagnostic in result.stderr


def test_direct_marker_route_rejects_a_different_profile_context(tmp_path: Path) -> None:
    """An active direct route may not replace the canonical profile's context."""
    profile(tmp_path)
    write(
        tmp_path,
        ".github/instruction-profile.yml",
        "version: 1\nmode: marker\ncontext: downstream\n",
    )
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / ".template-sync/scripts/validate_instruction_contracts.py"),
            "--repo-root",
            str(tmp_path),
            "--mode",
            "upstream-template",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "context disagrees with the instruction profile" in result.stderr


@pytest.mark.parametrize("authoring_error", [False, True])
def test_valid_standalone_exception_preserves_independent_authoring_failure(
    tmp_path: Path, authoring_error: bool
) -> None:
    """A digest-bound anchor exception has no effect on the file authoring result."""
    document = profile(tmp_path)
    text = "Agents MAY validate.\nAgents MUST preserve authority.\n"
    if authoring_error:
        text += "\n<br>\n"
    write(tmp_path, "AGENTS.md", text)
    document["exceptions"] = [
        {
            "path": "AGENTS.md",
            "anchor": "Agents MUST validate.",
            "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "reason": "Owner-reviewed fixture",
            "authorization_basis": "Fixture declaration",
        }
    ]
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    result = run(tmp_path)
    assert result.returncode == int(authoring_error), result.stdout + result.stderr
    assert "Applied local exception" in result.stdout
    assert "Missing required anchors:" not in result.stdout
    assert ("AGENTS.md:4:1: raw-html:" in result.stdout) is authoring_error


@pytest.mark.parametrize("source_kind", ["plain", "bom", "absent"])
def test_standalone_claude_exception_binds_to_single_decoded_source(
    tmp_path: Path, source_kind: str
) -> None:
    """Require the exact source already validated, with the existing newline normalization."""
    document = profile(tmp_path)
    text = "---\na: Garden notes.\n---\n\nOther content.\n"
    absent = source_kind == "absent"
    if source_kind == "bom":
        text = "\ufeff" + text
    if not absent:
        (tmp_path / "CLAUDE.md").write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    anchor = "file:absent" if absent else "Garden notes."
    write(
        tmp_path,
        ".github/instruction-contracts.yml",
        yaml.safe_dump(
            {
                "instruction_contracts": [
                    {
                        "path": "CLAUDE.md",
                        "requires_modules": ["agent-instructions"],
                        "required_phrases": ["Garden notes."],
                    }
                ]
            }
        ),
    )
    document["exceptions"] = [
        {
            "path": "CLAUDE.md",
            "anchor": anchor,
            "content_sha256": "absent" if absent else hashlib.sha256(text.encode()).hexdigest(),
            "reason": "Owner-reviewed fixture",
            "authorization_basis": "Fixture declaration",
        }
    ]
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    driver = """
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / ".github/scripts"))
import instruction_contract_core as core
import validate_instruction_profile as cli

read = core.read_instruction_file
observed = []

def observe(root, path, **options):
    if path == "CLAUDE.md":
        assert not observed, "CLAUDE.md was decoded again while applying the exception"
        observed.append(path)
    return read(root, path, **options)

core.read_instruction_file = observe
status = cli.main(["--repo-root", str(root)])
assert observed == ["CLAUDE.md"]
sys.exit(status)
"""
    result = subprocess.run(
        [sys.executable, "-c", driver, str(tmp_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert ("Claude frontmatter was removed" in result.stdout) == (not absent)
    assert f"Applied local exception: CLAUDE.md: {anchor}" in result.stdout


@pytest.mark.parametrize(
    ("fault", "diagnostic"),
    [
        (
            "prerequisite",
            "Required phrase mode 'rendered', prerequisite cmarkgfm: fixture unavailable",
        ),
        (
            "evidence",
            "AGENTS.md: Required phrase mode 'rendered', native evidence: fixture mapping unavailable",
        ),
    ],
)
@pytest.mark.parametrize("valid_digest", [True, False], ids=["matching-content", "changed-content"])
def test_standalone_exception_error_preserves_rendered_report(
    tmp_path: Path, fault: str, diagnostic: str, valid_digest: bool
) -> None:
    """A declaration error still reports a partial, accurately filtered result."""
    document = profile(tmp_path)
    document["required_phrase_mode"] = "rendered"
    source = "Ordinary text.\n\nAgents MUST preserve authority.\n\n<em>Ordinary note</em>\n"
    write(tmp_path, "AGENTS.md", source)
    catalog_path = ".github/instruction-contracts.yml"
    contracts = yaml.safe_load((tmp_path / catalog_path).read_text(encoding="utf-8"))
    contracts["instruction_contracts"][0]["required_headings"] = ["## Waived", "## Retained"]
    write(tmp_path, catalog_path, yaml.safe_dump(contracts))
    checksum = hashlib.sha256(source.encode()).hexdigest()
    document["exceptions"] = [
        {
            "path": "AGENTS.md",
            "anchor": anchor,
            "content_sha256": checksum if matching else "0" * 64,
            "reason": "Reviewed fixture",
            "authorization_basis": "Fixture declaration",
        }
        for anchor, matching in (
            ("## Waived", True),
            ("Agents MUST validate." if valid_digest else "## Retained", valid_digest),
        )
    ]
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    bootstrap = """
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_profile as cli

def unavailable(*_args):
    if sys.argv[3] == "prerequisite":
        raise cli.support.RenderedPhrasePrerequisiteError("cmarkgfm", "fixture unavailable")
    raise cli.support.RenderedPhraseEvidenceError("fixture mapping unavailable")

if sys.argv[3] == "prerequisite":
    cli.support.load_rendered_phrase_runtime = unavailable
else:
    cli.support.load_rendered_phrase_runtime = object
    cli.support.RenderedNativeTreeAccess = lambda _runtime: object()
    cli.support.open_rendered_native_tree = unavailable
raise SystemExit(cli.main(["--repo-root", sys.argv[2]]))
"""
    scripts = tmp_path / ".github/scripts"
    result = subprocess.run(
        [sys.executable, "-B", "-c", bootstrap, str(scripts), str(tmp_path), fault],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "Applied local exception: AGENTS.md: ## Waived" in result.stdout
    assert "missing required heading: ## Waived" not in result.stdout
    assert "missing required heading: ## Retained" in result.stdout
    assert result.stdout.count(diagnostic) == 1
    assert result.stdout.index("Missing required anchors:") < result.stdout.index(diagnostic)
    assert result.stdout.index(diagnostic) < result.stdout.index("Raw HTML authoring errors:")
    assert "AGENTS.md:5:1: raw-html:" in result.stdout
    assert "missing required phrase:" not in result.stdout
    assert "A required phrase counts" not in result.stdout
    if valid_digest:
        assert "Could not verify that the exception matches" in result.stderr
    else:
        assert "Exception does not match a current failure and exact content" in result.stderr


@pytest.mark.parametrize("change", ["delete", "weaken", "unrelated", "unsafe", "oversized"])
def test_scoped_exception_cannot_hide_unrelated_failures(tmp_path: Path, change: str) -> None:
    """Fixed required clauses and a content-bound waiver have independent outcomes."""
    document = profile(tmp_path)
    text = "Agents MAY validate.\nAgents MUST preserve authority.\n"
    write(tmp_path, "AGENTS.md", text)
    assert run(tmp_path).returncode == 1
    document["exceptions"] = [
        {
            "path": "AGENTS.md",
            "anchor": "Agents MUST validate.",
            "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "reason": "Owner-reviewed fixture",
            "authorization_basis": "Fixture declaration",
        }
    ]
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    accepted = run(tmp_path)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert "Applied local exception" in accepted.stdout
    assert "not independent proof" in accepted.stdout
    if change == "delete":
        (tmp_path / "AGENTS.md").unlink()
    elif change == "weaken":
        write(tmp_path, "AGENTS.md", text.replace("MUST preserve", "MAY preserve"))
    elif change == "unrelated":
        write(tmp_path, "AGENTS.md", text + "Unrelated new content.\n")
    elif change == "unsafe":
        document["exceptions"][0]["path"] = "../outside.md"
        write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    else:
        write(tmp_path, ".github/instruction-profile.yml", " " * (1024 * 1024 + 1))
    assert run(tmp_path).returncode == 1


def test_content_scope_guard_removal_is_detected_by_fixed_oracle(tmp_path: Path) -> None:
    """A guard mutant must recreate false acceptance of an unrelated file edit."""
    document = profile(tmp_path)
    text = "Agents MAY validate.\nAgents MUST preserve authority.\n"
    document["exceptions"] = [
        {
            "path": "AGENTS.md",
            "anchor": "Agents MUST validate.",
            "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "reason": "Fixture",
            "authorization_basis": "Fixture declaration",
        }
    ]
    write(tmp_path, ".github/instruction-profile.yml", yaml.safe_dump(document))
    write(tmp_path, "AGENTS.md", text + "Unrelated content.\n")
    assert run(tmp_path).returncode == 1
    script = tmp_path / RUNTIME[2]
    source = script.read_text(encoding="utf-8")
    guard = (
        'declaration["content_sha256"] != (\n'
        "                claude_digests.get(path) or file_digest(root, path)\n"
        "            )"
    )
    assert source.count(guard) == 1
    script.write_text(source.replace(guard, "False"), encoding="utf-8")
    assert run(tmp_path).returncode == 0


def test_seed_taxonomy_rejects_a_change_to_only_one_catalog(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A valid but byte-different standalone mirror must fail the existing equality check."""
    for name in (
        ".github/instruction-contracts.yml",
        ".template-sync/instruction-contracts.yml",
        ".template-sync/manifest.yml",
        "schemas/instruction-profile.schema.json",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    test_reviewed_seed_and_module_taxonomy_do_not_drift()

    mirror = tmp_path / ".github/instruction-contracts.yml"
    original = mirror.read_bytes()
    mirror.write_bytes(original + b"\n")
    with pytest.raises(AssertionError):
        test_reviewed_seed_and_module_taxonomy_do_not_drift()
    mirror.write_bytes(original)
    test_reviewed_seed_and_module_taxonomy_do_not_drift()


def test_reviewed_seed_and_module_taxonomy_do_not_drift() -> None:
    """The seed is reviewed source data, never a standalone runtime dependency."""
    assert (ROOT / ".github/instruction-contracts.yml").read_bytes() == (
        ROOT / ".template-sync/instruction-contracts.yml"
    ).read_bytes()
    schema = json.loads((ROOT / "schemas/instruction-profile.schema.json").read_text())
    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    assert set(schema["$defs"]["moduleName"]["enum"]) == {
        item["name"] for item in manifest["template_manifest"]["modules"]
    }


def candidate_installation_marker(marker: dict[str, Any]) -> dict[str, Any]:
    """Record the candidate profile/catalog installation used by synthetic fixtures."""
    selected: dict[str, Any] = json.loads(json.dumps(marker))
    decisions = selected["template_sync"].setdefault("protected_file_decisions", [])
    for path in (".github/instruction-profile.yml", ".github/instruction-contracts.yml"):
        if not any(item["path"] == path for item in decisions):
            decisions.append(
                {
                    "path": path,
                    "decision": "TAKE",
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Fixture owner installs candidate input",
                    "authorized_scope": path,
                    "reason": "Explicit synthetic candidate installation",
                }
            )
    return selected


def test_migration_preserves_scoped_declarations_and_repeated_noop(tmp_path: Path) -> None:
    """Migrated decisions bind local content and do not duplicate on repeat adoption."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from instruction_profile_migration import render_instruction_profile

    target, stage = tmp_path / "target", tmp_path / "stage"
    document = profile(target)
    profile(stage)
    text = "Agents MAY validate.\nAgents MUST preserve authority.\n"
    write(target, "AGENTS.md", text)
    marker = {
        "template_sync": {
            "included_modules": document["modules"],
            "instruction_contract_waivers": [
                {
                    "path": "AGENTS.md",
                    "anchor": "Agents MUST validate.",
                    "reason": "Fixture",
                    "authorization_basis": "Reviewed fixture declaration",
                }
            ],
        }
    }
    marker = candidate_installation_marker(marker)
    render_instruction_profile(staging_root=stage, target_root=target, marker_document=marker)
    first = (stage / ".github/instruction-profile.yml").read_bytes()
    (target / ".github/instruction-profile.yml").write_bytes(first)
    assert run(target).returncode == 0
    render_instruction_profile(staging_root=stage, target_root=target, marker_document=marker)
    assert first == (stage / ".github/instruction-profile.yml").read_bytes()
    migrated = yaml.safe_load(first)
    assert len(migrated["exceptions"]) == 1
    assert (
        migrated["source_decisions"]["instruction_contract_waivers"]
        == marker["template_sync"]["instruction_contract_waivers"]
    )


def test_later_agent_removal_retires_exception_as_nonoperative_evidence(tmp_path: Path) -> None:
    """Reviewed module removal preserves history without retaining active waivers."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from instruction_profile_migration import render_instruction_profile

    target, stage = tmp_path / "target", tmp_path / "stage"
    document = profile(target)
    profile(stage)
    text = "Agents MAY validate.\nAgents MUST preserve authority.\n"
    write(target, "AGENTS.md", text)
    document["exceptions"] = [
        {
            "path": "AGENTS.md",
            "anchor": "Agents MUST validate.",
            "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "reason": "Fixture",
            "authorization_basis": "Reviewed fixture declaration",
        }
    ]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    for root in (target, stage):
        catalog = yaml.safe_load((root / ".github/instruction-contracts.yml").read_text())
        catalog["instruction_contracts"][0]["requires_modules"].append("agent-codex")
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
    render_instruction_profile(
        staging_root=stage,
        target_root=target,
        marker_document=candidate_installation_marker(
            {"template_sync": {"included_modules": document["modules"]}}
        ),
    )
    result = yaml.safe_load((stage / ".github/instruction-profile.yml").read_text())
    assert result["exceptions"] == []
    assert result["source_decisions"]["retired_exceptions"] == document["exceptions"]
    assert run(stage).returncode == 0


@pytest.mark.parametrize(
    "modules",
    [
        {"instruction-enforcement", "baseline"},
        {"instruction-enforcement", "agent-instructions"},
        {"agent-codex", "baseline"},
    ],
)
def test_materializer_rejects_contradictory_selections(modules: set[str]) -> None:
    """Selection validity is enforced before any candidate file is written."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from template_sync_materialization_helpers import validate_module_compatibility

    assert validate_module_compatibility(modules, ())


def test_legacy_agent_selection_requires_deliberate_migration(tmp_path: Path) -> None:
    """Old all-agent markers cannot silently delete existing agent entry points."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from materialize_downstream_adoption import (
        MaterializationError,
        validate_agent_selection_migration,
    )
    from template_sync_materialization_helpers import parse_marker_decision_data

    write(tmp_path, "AGENTS.md", "Existing local instructions.\n")
    marker = parse_marker_decision_data(
        {"template_sync": {"included_modules": ["agent-instructions"]}}
    )
    with pytest.raises(MaterializationError, match="Legacy agent selection"):
        validate_agent_selection_migration(tmp_path, {"agent-instructions"}, marker)
    validate_agent_selection_migration(tmp_path, {"agent-instructions", "agent-codex"}, marker)


@pytest.mark.parametrize(
    "path",
    [
        ".github/instruction-contracts.yml",
        "schemas/instruction-contracts.schema.json",
        "schemas/instruction-profile.schema.json",
    ],
)
@pytest.mark.parametrize("change", ["missing", "malformed"])
def test_standalone_missing_or_malformed_companion_inputs_fail(
    tmp_path: Path, path: str, change: str
) -> None:
    """Every required local input fails visibly, independently of profile selection."""
    profile(tmp_path)
    if change == "missing":
        (tmp_path / path).unlink()
    else:
        (tmp_path / path).write_text("[", encoding="utf-8")
    result = run(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr


@pytest.mark.parametrize("modules", [set(), {"baseline"}, {"agent-instructions", "baseline"}])
def test_policy_only_selection_has_no_enforcement_runtime_or_routes(modules: set[str]) -> None:
    """Instruction retention never silently makes optional enforcement mandatory."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from template_sync_materialization_helpers import (
        parse_manifest_mappings,
        selected_relation_for_path,
    )

    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    _known, mappings = parse_manifest_mappings(manifest)
    for path in (
        *RUNTIME,
        ".github/instruction-profile.yml",
        ".github/instruction-contracts.yml",
        ".github/workflows/instruction-contracts.yml",
        ".azuredevops/pipelines/instruction-contracts.yml",
    ):
        relation = selected_relation_for_path(path, mappings)
        assert relation is not None and not relation.is_retained_by(modules)


def test_current_decision_authorizes_legacy_agent_removal(tmp_path: Path) -> None:
    """An explicit current protected removal is accepted without inferring retention."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from materialize_downstream_adoption import validate_agent_selection_migration
    from template_sync_materialization_helpers import parse_marker_decision_data

    write(tmp_path, "AGENTS.md", "Existing local instructions.\n")
    marker = parse_marker_decision_data(
        {
            "template_sync": {
                "included_modules": ["agent-instructions"],
                "protected_file_decisions": [
                    {
                        "path": "AGENTS.md",
                        "decision": "REMOVE-LOCAL",
                        "authorization_basis": "Fixture owner approved removing AGENTS.md",
                        "authorized_scope": "Remove AGENTS.md",
                        "reason": "Codex omitted",
                    }
                ],
            }
        }
    )
    validate_agent_selection_migration(tmp_path, {"agent-instructions"}, marker)


def run_migration_schema_control(
    stage: Path,
    target: Path,
    *,
    redirect_trust: bool = False,
    omit_root_normalization: bool = False,
    omit_scoped_retirement: bool = False,
    omit_reference_validation: bool = False,
    restore_prior_path_prefilter: bool = False,
    reverse_section_precedence: bool = False,
    restore_content_preference: str | None = None,
    omit_retained_check: str | None = None,
    marker_document: dict[str, Any] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the real migration or an exact schema-provenance mutant natively."""
    source_path = ROOT / ".template-sync/scripts/instruction_profile_migration.py"
    source = source_path.read_text(encoding="utf-8")
    if omit_retained_check is not None:
        guards = {
            "anchor": "(path, anchor) not in failure_keys[content_root]",
            "digest": "original_digest != digest",
        }
        for key, guard in guards.items():
            if omit_retained_check in (key, "both"):
                assert source.count(guard) == 1
                source = source.replace(guard, "False")
    if restore_content_preference:
        guard = '    """Select reconciled bytes without granting authority to unresolved decisions."""\n'
        assert source.count(guard) == 1
        source = source.replace(
            guard,
            guard
            + f"    if relative_path == {restore_content_preference!r}:\n"
            + "        return (target_root if (target_root / relative_path).exists() else staging_root), False\n",
        )
    if redirect_trust:
        guard = "TRUSTED_TOOL_ROOT = Path(__file__).resolve().parents[2]"
        assert source.count(guard) == 1
        source = source.replace(guard, "TRUSTED_TOOL_ROOT = Path(sys.argv[1])")
    if omit_root_normalization:
        for name in ("staging_root", "target_root"):
            guard = f"    {name} = {name}.resolve()\n"
            assert source.count(guard) == 1
            source = source.replace(guard, "")
    if omit_scoped_retirement:
        guard = "return core.section_applies(section, modules)"
        assert source.count(guard) == 1
        source = source.replace(guard, "return True")
    if omit_reference_validation:
        guard = "                protected_guide_reference_obligations=reference_obligations,\n"
        assert source.count(guard) == 1
        source = source.replace(guard, "")
    if restore_prior_path_prefilter:
        guard = '            exceptions.extend(local.get("exceptions", []))'
        assert source.count(guard) == 1
        source = source.replace(
            guard,
            "            active_paths = {item.path for item in contracts if set(item.requires_modules) <= modules}\n"
            '            for declaration in local.get("exceptions", []):\n'
            '                if declaration["path"] in active_paths:\n'
            "                    exceptions.append(declaration)\n"
            "                else:\n"
            "                    retired_exceptions.append(declaration)",
        )
    if reverse_section_precedence:
        guard = "key=lambda item: len(item.heading), reverse=True"
        assert source.count(guard) == 1
        source = source.replace(guard, "key=lambda item: len(item.heading), reverse=False")
    marker_document = candidate_installation_marker(
        marker_document
        or {
            "template_sync": {
                "included_modules": ["agent-instructions", "instruction-enforcement", "baseline"]
            }
        }
    )
    program = (
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(ROOT / '.template-sync/scripts')!r})\n"
        f"namespace = {{'__file__': {str(source_path)!r}, '__name__': 'schema_control'}}\n"
        f"exec(compile({source!r}, {str(source_path)!r}, 'exec'), namespace)\n"
        "namespace['render_instruction_profile'](\n"
        "    staging_root=Path(sys.argv[1]), target_root=Path(sys.argv[2]),\n"
        f"    marker_document={marker_document!r})\n"
    )
    return subprocess.run(
        # The embedded migration source can exceed Windows' argument limit.
        [sys.executable, "-X", "utf8", "-", str(stage), str(target)],
        input=program,
        check=False,
        capture_output=True,
        encoding="utf-8",
    )


def test_migration_ignores_rejecting_candidate_schemas_and_detects_trust_mutant(
    tmp_path: Path,
) -> None:
    """Valid local data uses the installed tool schema even if candidates reject all."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    profile(target)
    for path in RUNTIME[3:]:
        write(stage, path, json.dumps({"type": "object", "not": {}}))
    accepted = run_migration_schema_control(stage, target)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    mutant = run_migration_schema_control(stage, target, redirect_trust=True)
    assert mutant.returncode == 1, mutant.stdout + mutant.stderr
    assert "Schema validation failed" in mutant.stderr


@pytest.mark.parametrize("invalid_input", ["prior-profile", "candidate-catalog"])
def test_permissive_candidate_schema_cannot_excuse_invalid_data(
    tmp_path: Path, invalid_input: str
) -> None:
    """Fixed forbidden fields remain errors unless trusted schema provenance is removed."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    profile(target)
    # Preserve the module definition needed by the renderer while removing all
    # candidate validation constraints. The reviewed installed schemas stay intact.
    reviewed = json.loads((ROOT / RUNTIME[3]).read_text(encoding="utf-8"))
    write(stage, RUNTIME[3], json.dumps({"$defs": reviewed["$defs"]}))
    write(stage, RUNTIME[4], "{}")
    root, path = (
        (target, ".github/instruction-profile.yml")
        if invalid_input == "prior-profile"
        else (stage, ".github/instruction-contracts.yml")
    )
    document = yaml.safe_load((root / path).read_text(encoding="utf-8"))
    document["unreviewed_schema_bypass"] = True
    write(root, path, yaml.safe_dump(document))
    rejected = run_migration_schema_control(stage, target)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "unreviewed_schema_bypass" in rejected.stderr
    mutant = run_migration_schema_control(stage, target, redirect_trust=True)
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr


def test_installed_support_only_tool_later_enables_standalone_enforcement(tmp_path: Path) -> None:
    """Exercise installed dependency closure through the native adoption pipeline."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from template_sync_materialization_helpers import (
        is_protected_instruction_path,
        iter_safe_repository_files,
        parse_manifest_mappings,
        selected_relation_for_path,
    )

    target = tmp_path / "installed"
    target.mkdir()
    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    _known, mappings = parse_manifest_mappings(manifest)
    source_paths = iter_safe_repository_files(ROOT)[0]
    script_relative = ".template-sync/scripts/materialize_downstream_adoption.py"

    def adopt(
        script_root: Path, modules: set[str], *, source_root: Path = ROOT
    ) -> subprocess.CompletedProcess[str]:
        decisions = []
        for relative in source_paths:
            relation = selected_relation_for_path(relative, mappings)
            if (
                relation is not None
                and relation.is_retained_by(modules)
                and is_protected_instruction_path(relative)
            ):
                decisions.append(
                    {
                        "path": relative,
                        "decision": (
                            "SKIP" if source_root != ROOT and relative in RUNTIME[3:] else "TAKE"
                        ),
                        "adoption_mode": "minimal-preservation",
                        "authorization_basis": "Fixture owner authorizes this exact file",
                        "authorized_scope": relative,
                        "reason": "Fixture keeps reviewed schemas and selects retained files",
                    }
                )
        write(
            target,
            "decisions.yml",
            yaml.safe_dump(
                {
                    "template_sync": {
                        "source_repo": "https://github.com/franklesniak/copilot-repo-template",
                        "included_modules": sorted(modules),
                        "protected_file_decisions": decisions,
                        "protected_guide_contract_waivers": (
                            [_constitution_azure_section_waiver()]
                            if "instruction-enforcement" in modules
                            else []
                        ),
                    }
                }
            ),
        )
        return subprocess.run(
            [
                sys.executable,
                str(script_root / script_relative),
                "--template-root",
                str(source_root),
                "--target-root",
                str(target),
                "--decisions-file",
                "decisions.yml",
            ],
            check=False,
            capture_output=True,
            text=True,
        )

    initial = adopt(ROOT, {"template-sync-support"})
    assert initial.returncode == 0, initial.stdout + initial.stderr
    assert not (target / RUNTIME[2]).exists()
    assert not (target / ".github/instruction-profile.yml").exists()
    assert not (target / ".github/decision-making-process.md").exists()
    assert not (target / ".github/decision-making-stakeholders.md").exists()
    assert all((target / path).is_file() for path in RUNTIME[3:])
    help_result = subprocess.run(
        [sys.executable, str(target / script_relative), "--help"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert help_result.returncode == 0, help_result.stdout + help_result.stderr
    assert "--included-modules" in help_result.stdout
    installed_migration = target / ".template-sync/scripts/instruction_profile_migration.py"
    intact_migration = installed_migration.read_bytes()
    installed_migration.write_bytes(
        intact_migration + b"\nfrom validate_instruction_profile import file_digest\n"
    )
    missing_cli = subprocess.run(
        [sys.executable, str(target / script_relative), "--help"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert missing_cli.returncode == 1, missing_cli.stdout + missing_cli.stderr
    assert "ModuleNotFoundError" in missing_cli.stderr
    installed_migration.write_bytes(intact_migration)
    selected = {"baseline", "agent-instructions", "instruction-enforcement"}
    installed_schema = target / RUNTIME[3]
    reviewed_schema = installed_schema.read_bytes()
    installed_schema.unlink()
    missing_schema = adopt(target, selected)
    assert missing_schema.returncode == 1, missing_schema.stdout + missing_schema.stderr
    installed_schema.write_bytes(reviewed_schema)
    enabled = adopt(target, selected)
    assert enabled.returncode == 0, enabled.stdout + enabled.stderr
    generated = yaml.safe_load((target / ".github/instruction-profile.yml").read_text())
    assert generated["mode"] == "standalone"
    assert set(generated["modules"]) == selected
    assert (target / ".github/decision-making-process.md").is_file()
    assert (target / ".github/decision-making-stakeholders.md").is_file()
    candidate = tmp_path / "candidate"
    for relative in source_paths:
        destination = candidate / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, destination)
    for relative in RUNTIME[3:]:
        write(candidate, relative, json.dumps({"type": "object", "not": {}}))
    # Explicit SKIP declarations preserve installed reviewed schemas while the
    # selected source carries rejecting candidates. Migration must not execute them.
    poisoned = adopt(target, selected, source_root=candidate)
    assert poisoned.returncode == 0, poisoned.stdout + poisoned.stderr
    assert all((target / path).read_bytes() == (ROOT / path).read_bytes() for path in RUNTIME[3:])
    before = {
        path.relative_to(target).as_posix(): path.read_bytes()
        for path in target.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    repeated = adopt(target, selected, source_root=candidate)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    after = {
        path.relative_to(target).as_posix(): path.read_bytes()
        for path in target.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    assert before == after
    # Materialization reports excluded surfaces; cleanup is an explicit owner
    # step. Remove support-only files after its installed tool has finished.
    for path in tuple(target.rglob("*")):
        if not path.is_file():
            continue
        relation = selected_relation_for_path(path.relative_to(target).as_posix(), mappings)
        if relation is not None and not relation.is_retained_by(selected):
            path.unlink()
    shutil.rmtree(target / ".template-sync")
    assert not (target / ".template-sync").exists()
    validated = run(target)
    assert validated.returncode == 0, validated.stdout + validated.stderr


@pytest.mark.parametrize("root_form", ["canonical", "parent", "symlink"])
@pytest.mark.parametrize("aliased_root", ["stage", "target"])
def test_migration_normalizes_caller_roots_without_changing_profile(
    tmp_path: Path, root_form: str, aliased_root: str
) -> None:
    """Trusted caller roots may use aliases while input containment stays enforced."""
    real = tmp_path / "real"
    stage, target = real / "stage", real / "target"
    profile(stage)
    document = profile(target)
    roots = {"stage": stage, "target": target}
    if root_form == "parent":
        (real / "unused").mkdir()
        roots[aliased_root] = real / "unused" / ".." / aliased_root
    elif root_form == "symlink":
        alias = tmp_path / "alias"
        try:
            alias.symlink_to(real, target_is_directory=True)
        except OSError as error:
            pytest.skip(f"Directory symlink creation unavailable: {type(error).__name__}")
        roots[aliased_root] = alias / aliased_root
    accepted = run_migration_schema_control(roots["stage"], roots["target"])
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    generated = yaml.safe_load(
        (stage / ".github/instruction-profile.yml").read_text(encoding="utf-8")
    )
    assert generated["mode"] == "standalone"
    assert set(generated["modules"]) == set(document["modules"])
    assert generated["exceptions"] == []
    if root_form != "canonical":
        mutant = run_migration_schema_control(
            roots["stage"], roots["target"], omit_root_normalization=True
        )
        assert mutant.returncode == 1, mutant.stdout + mutant.stderr
        assert "Path escapes the repository root" in mutant.stderr


@pytest.mark.parametrize("escaped_input", ["catalog", "previous-profile"])
@pytest.mark.parametrize("root_form", ["canonical", "parent", "symlink"])
def test_migration_root_normalization_keeps_external_symlink_escape_rejected(
    tmp_path: Path, escaped_input: str, root_form: str
) -> None:
    """Normalizing trusted roots never makes sibling-prefix input targets trusted."""
    real = tmp_path / "real"
    stage, target = real / "stage", real / "target"
    profile(stage)
    profile(target)
    destination = stage / ".github/instruction-profile.yml"
    before = destination.read_bytes()
    escaped_path = (
        stage / ".github/instruction-contracts.yml"
        if escaped_input == "catalog"
        else target / ".github/instruction-profile.yml"
    )
    outside = real / ("stage-outside" if escaped_input == "catalog" else "target-outside")
    outside.mkdir()
    outside_file = outside / escaped_path.name
    outside_file.write_bytes(escaped_path.read_bytes())
    escaped_path.unlink()
    try:
        escaped_path.symlink_to(outside_file)
        if root_form == "symlink":
            alias = tmp_path / "alias"
            alias.symlink_to(real, target_is_directory=True)
            stage, target = alias / "stage", alias / "target"
    except OSError as error:
        pytest.skip(f"Symlink creation unavailable: {type(error).__name__}")
    if root_form == "parent":
        (real / "unused").mkdir()
        stage, target = real / "unused/../stage", real / "unused/../target"
    rejected = run_migration_schema_control(stage, target)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "Path escapes the repository root" in rejected.stderr
    assert destination.read_bytes() == before


@pytest.mark.parametrize("source", ["standalone", "marker"])
@pytest.mark.parametrize("heading", ["## Azure review", "## Azure: review"])
@pytest.mark.parametrize("kind", ["paragraph", "table-columns"])
def test_migration_retires_scoped_section_declaration_and_detects_mutant(
    tmp_path: Path, source: str, heading: str, kind: str
) -> None:
    """A retained file cannot keep a declaration for an excluded section scope."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    document["modules"].append("azure-devops-collaboration")
    paragraph = "Owner MUST review Azure changes."
    obligation = (
        {"required_paragraphs": [paragraph]}
        if kind == "paragraph"
        else {"required_table_columns": ["ID", "Stakeholder", "What they need"]}
    )
    for root in (stage, target):
        catalog_path = root / ".github/instruction-contracts.yml"
        catalog = yaml.safe_load(catalog_path.read_text())
        catalog["instruction_contracts"][0]["required_sections"] = [
            {
                "heading": heading,
                "next_heading": None,
                **obligation,
                "requires_modules": ["azure-devops-collaboration"],
            }
        ]
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
        with (root / "AGENTS.md").open("a", encoding="utf-8") as stream:
            stream.write(f"\n{heading}\n")
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    active = run(target)
    assert active.returncode == 1, active.stdout + active.stderr
    anchors = re.findall(re.escape(f"section:{heading}:{kind}:") + r"[0-9a-f]{64}", active.stdout)
    assert len(anchors) == 1, active.stdout + active.stderr
    (anchor,) = anchors
    declaration = {
        "path": "AGENTS.md",
        "anchor": anchor,
        "content_sha256": hashlib.sha256(
            (target / "AGENTS.md").read_text(encoding="utf-8").encode()
        ).hexdigest(),
        "reason": "Owner retains local section",
        "authorization_basis": "Fixture owner approval",
    }
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    before = run(target)
    assert before.returncode == 0, before.stdout + before.stderr
    marker: dict[str, Any] = {
        "template_sync": {
            "included_modules": ["baseline", "agent-instructions", "instruction-enforcement"]
        }
    }
    if source == "marker":
        document["exceptions"] = []
        write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
        marker["template_sync"]["instruction_contract_waivers"] = [
            {key: value for key, value in declaration.items() if key != "content_sha256"}
        ]
    migrated = run_migration_schema_control(stage, target, marker_document=marker)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    destination = stage / ".github/instruction-profile.yml"
    generated = yaml.safe_load(destination.read_text())
    assert generated["exceptions"] == []
    assert generated["source_decisions"]["retired_exceptions"] == [declaration]
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr

    before_mutation = destination.read_bytes()
    mutant = run_migration_schema_control(
        stage, target, marker_document=marker, omit_scoped_retirement=True
    )
    if source == "standalone":
        assert mutant.returncode == 1, mutant.stdout + mutant.stderr
        assert "Existing standalone exception conflicts" in mutant.stderr
    else:
        assert mutant.returncode == 1, mutant.stdout + mutant.stderr
        assert "Instruction waiver conflicts with selected preserved content" in mutant.stderr
        assert destination.read_bytes() == before_mutation
        with pytest.raises(AssertionError):
            assert mutant.returncode == 0
    restored = run_migration_schema_control(stage, target, marker_document=marker)
    assert restored.returncode == 0, restored.stdout + restored.stderr
    before_bytes = destination.read_bytes()
    write(target, ".github/instruction-profile.yml", before_bytes.decode())
    repeated = run_migration_schema_control(stage, target, marker_document=marker)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert destination.read_bytes() == before_bytes


@pytest.mark.parametrize("control", ["active", "unknown", "changed-content"])
def test_migration_keeps_active_and_unrecognized_declarations(tmp_path: Path, control: str) -> None:
    """Retirement must not hide invalid declarations by inspecting current failures."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    for root in (stage, target):
        write(root, "AGENTS.md", "Agents MUST preserve authority.\n")
    declaration = {
        "path": "AGENTS.md",
        "anchor": "unknown-anchor" if control == "unknown" else "Agents MUST validate.",
        "content_sha256": (
            "0" * 64
            if control == "changed-content"
            else hashlib.sha256(
                (target / "AGENTS.md").read_text(encoding="utf-8").encode()
            ).hexdigest()
        ),
        "reason": "Owner retains local text",
        "authorization_basis": "Fixture owner approval",
    }
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    before = (stage / ".github/instruction-profile.yml").read_bytes()
    migrated = run_migration_schema_control(stage, target)
    if control != "active":
        assert migrated.returncode == 1, migrated.stdout + migrated.stderr
        assert "Existing standalone exception conflicts" in migrated.stderr
        assert (stage / ".github/instruction-profile.yml").read_bytes() == before
        assert yaml.safe_load((target / ".github/instruction-profile.yml").read_text()) == document
        return
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    generated = yaml.safe_load((stage / ".github/instruction-profile.yml").read_text())
    assert generated["exceptions"] == [declaration]
    assert "retired_exceptions" not in generated["source_decisions"]
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr


def test_migration_retires_stale_section_declaration_when_module_returns(tmp_path: Path) -> None:
    """Restoring the target module retires its previously permitted stale section."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    for root in (stage, target):
        catalog_path = root / ".github/instruction-contracts.yml"
        catalog = yaml.safe_load(catalog_path.read_text())
        catalog["protected_guide_section_obligations"] = [
            {
                "key": "azure-section",
                "path": "AGENTS.md",
                "target_modules": ["azure-devops-collaboration"],
                "stale_headings": ["## Azure review"],
            }
        ]
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
        with (root / "AGENTS.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## Azure review\n")
    declaration = {
        "path": "AGENTS.md",
        "anchor": "stale:azure-section:heading:## Azure review",
        "content_sha256": hashlib.sha256(
            (target / "AGENTS.md").read_text(encoding="utf-8").encode()
        ).hexdigest(),
        "reason": "Owner retains local text",
        "authorization_basis": "Fixture owner approval",
    }
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    before = run(target)
    assert before.returncode == 0, before.stdout + before.stderr
    marker = {
        "template_sync": {"included_modules": document["modules"] + ["azure-devops-collaboration"]}
    }
    migrated = run_migration_schema_control(stage, target, marker_document=marker)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    generated = yaml.safe_load((stage / ".github/instruction-profile.yml").read_text())
    assert generated["exceptions"] == []
    assert generated["source_decisions"]["retired_exceptions"] == [declaration]
    after = run(stage)
    assert after.returncode == 0, after.stdout + after.stderr


@pytest.mark.parametrize(
    "kind,target_text,content",
    [
        ("prose-reference", "Azure workflow", "Use Azure workflow."),
        ("absolute-url", "https://example.invalid/azure", "Read https://example.invalid/azure."),
        (
            "markdown-relative-link",
            "docs/azure%20guide.md#review",
            "Read [Azure](docs/azure%20guide.md#review).",
        ),
    ],
)
@pytest.mark.parametrize("selector", ["matching", "wrong-key", "wrong-module", "wrong-path"])
def test_migration_reference_waiver_scope_and_module_return(
    tmp_path: Path, kind: str, target_text: str, content: str, selector: str
) -> None:
    """Only exact reviewed reference failures migrate; later scope changes retire them."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    obligation: dict[str, Any] = {
        "key": "azure-reference",
        "path": "AGENTS.md",
        "reference_kind": kind,
        "target_modules": ["azure-devops-collaboration"],
    }
    if kind == "markdown-relative-link":
        obligation["target_path"] = "docs/azure guide.md"
    else:
        obligation["tokens"] = [target_text]
    for root in (stage, target):
        catalog_path = root / ".github/instruction-contracts.yml"
        catalog = yaml.safe_load(catalog_path.read_text())
        catalog["protected_guide_reference_obligations"] = [obligation]
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
        old_text = (root / "AGENTS.md").read_text(encoding="utf-8")
        write(root, "AGENTS.md", old_text + "\n" + content + "\n")
    waiver: dict[str, str] = {
        "path": "CLAUDE.md" if selector == "wrong-path" else "AGENTS.md",
        "contract_key": "wrong-key" if selector == "wrong-key" else "azure-reference",
        "target_module": "python" if selector == "wrong-module" else "azure-devops-collaboration",
        "reason": "Owner retains exact reference",
        "authorization_basis": "Fixture owner approval",
    }
    # Relative-link declarations may use the reviewed target-path selector.
    if kind == "markdown-relative-link" and selector == "matching":
        waiver.pop("target_module")
        waiver["target_path"] = "docs/azure guide.md"
    marker = {
        "template_sync": {
            "included_modules": document["modules"],
            "protected_guide_contract_waivers": [waiver],
        }
    }
    before = run(stage)
    assert before.returncode == 1, before.stdout + before.stderr
    migrated = run_migration_schema_control(stage, target, marker_document=marker)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    destination = stage / ".github/instruction-profile.yml"
    generated = yaml.safe_load(destination.read_text())
    assert generated["source_decisions"]["protected_guide_contract_waivers"] == [waiver]
    if selector != "matching":
        assert generated["exceptions"] == []
        rejected = run(stage)
        assert rejected.returncode == 1, rejected.stdout + rejected.stderr
        return
    declaration = {
        "path": "AGENTS.md",
        "anchor": f"reference:azure-reference:{kind}:{target_text}",
        "content_sha256": hashlib.sha256(
            (target / "AGENTS.md").read_text(encoding="utf-8").encode()
        ).hexdigest(),
        "reason": waiver["reason"],
        "authorization_basis": waiver["authorization_basis"],
    }
    assert generated["exceptions"] == [declaration]
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    mutant = run_migration_schema_control(
        stage, target, marker_document=marker, omit_reference_validation=True
    )
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    rejected = run(stage)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    restored = run_migration_schema_control(stage, target, marker_document=marker)
    assert restored.returncode == 0, restored.stdout + restored.stderr
    before_bytes = destination.read_bytes()
    write(target, ".github/instruction-profile.yml", before_bytes.decode())
    repeated = run_migration_schema_control(stage, target, marker_document=marker)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert destination.read_bytes() == before_bytes
    marker["template_sync"]["included_modules"] = document["modules"] + [
        "azure-devops-collaboration"
    ]
    retired = run_migration_schema_control(stage, target, marker_document=marker)
    assert retired.returncode == 0, retired.stdout + retired.stderr
    generated = yaml.safe_load(destination.read_text())
    assert generated["exceptions"] == []
    assert generated["source_decisions"]["retired_exceptions"] == [declaration]
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr


@pytest.mark.parametrize("kind", ["section", "reference"])
@pytest.mark.parametrize("declaration_source", ["profile", "instruction-waiver", "removal"])
def test_migration_preserves_obligation_only_paths_and_retires_only_known_scope(
    tmp_path: Path, kind: str, declaration_source: str
) -> None:
    """Catalog obligations do not require a parallel instruction-contract row."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    obligation: dict[str, Any] = {
        "key": "azure-only",
        "path": "REFERENCE.md",
        "target_modules": ["azure-devops-collaboration"],
    }
    if kind == "section":
        obligation["stale_headings"] = ["## Azure"]
        anchor = "stale:azure-only:heading:## Azure"
        content = "## Azure\n"
    else:
        obligation.update(reference_kind="prose-reference", tokens=["Azure workflow"])
        anchor = "reference:azure-only:prose-reference:Azure workflow"
        content = "Azure workflow\n"
    for root in (stage, target):
        catalog_path = root / ".github/instruction-contracts.yml"
        catalog = yaml.safe_load(catalog_path.read_text())
        catalog[f"protected_guide_{kind}_obligations"] = [obligation]
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
        if declaration_source != "removal":
            write(root, "REFERENCE.md", content)
    declaration = {
        "path": "REFERENCE.md",
        "anchor": "file:absent" if declaration_source == "removal" else anchor,
        "content_sha256": (
            "absent"
            if declaration_source == "removal"
            else hashlib.sha256(content.encode()).hexdigest()
        ),
        "reason": "Owner retains exact local decision",
        "authorization_basis": "Fixture owner approval",
    }
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    before = run(target)
    assert before.returncode == 0, before.stdout + before.stderr
    marker: dict[str, Any] = {"template_sync": {"included_modules": document["modules"]}}
    if declaration_source != "profile":
        document["exceptions"] = []
        write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
        if declaration_source == "instruction-waiver":
            marker["template_sync"]["instruction_contract_waivers"] = [
                {key: value for key, value in declaration.items() if key != "content_sha256"}
            ]
        else:
            marker["template_sync"]["protected_file_decisions"] = [
                {
                    "path": "REFERENCE.md",
                    "decision": "REMOVE-LOCAL",
                    "authorized_scope": "REFERENCE.md",
                    "reason": declaration["reason"],
                    "authorization_basis": declaration["authorization_basis"],
                }
            ]
    migrated = run_migration_schema_control(stage, target, marker_document=marker)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    destination = stage / ".github/instruction-profile.yml"
    generated = yaml.safe_load(destination.read_text())
    assert generated["exceptions"] == [declaration]
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    saved = destination.read_bytes()
    write(target, ".github/instruction-profile.yml", saved.decode())
    repeated = run_migration_schema_control(stage, target, marker_document=marker)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert destination.read_bytes() == saved
    if declaration_source == "profile":
        mutant = run_migration_schema_control(
            stage, target, marker_document=marker, restore_prior_path_prefilter=True
        )
        assert mutant.returncode == 0, mutant.stdout + mutant.stderr
        rejected = run(stage)
        assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    marker["template_sync"]["included_modules"] = document["modules"] + [
        "azure-devops-collaboration"
    ]
    retired = run_migration_schema_control(stage, target, marker_document=marker)
    assert retired.returncode == 0, retired.stdout + retired.stderr
    generated = yaml.safe_load(destination.read_text())
    assert generated["exceptions"] == []
    assert generated["source_decisions"]["retired_exceptions"] == [declaration]
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr


@pytest.mark.parametrize("anchor", ["unknown-anchor", "file:absent"])
def test_migration_preserves_unknown_path_failure_and_detects_false_success_mutant(
    tmp_path: Path, anchor: str
) -> None:
    """An unknown path is not evidence that its declaration is legitimately retired."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    declaration = {
        "path": "UNKNOWN.md",
        "anchor": anchor,
        "content_sha256": "absent",
        "reason": "Unknown fixture declaration",
        "authorization_basis": "Fixture owner approval",
    }
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    before = run(target)
    assert before.returncode == 1, before.stdout + before.stderr
    before_profile = (stage / ".github/instruction-profile.yml").read_bytes()
    migrated = run_migration_schema_control(stage, target)
    assert migrated.returncode == 1, migrated.stdout + migrated.stderr
    assert "Existing standalone exception conflicts" in migrated.stderr
    assert (stage / ".github/instruction-profile.yml").read_bytes() == before_profile
    assert yaml.safe_load((target / ".github/instruction-profile.yml").read_text()) == document
    mutant = run_migration_schema_control(stage, target, restore_prior_path_prefilter=True)
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    false_success = run(stage)
    assert false_success.returncode == 0, false_success.stdout + false_success.stderr


def test_migration_does_not_invent_exception_for_unknown_protected_removal(tmp_path: Path) -> None:
    """Ordinary protected removal history does not manufacture an instruction failure."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    removal = {
        "path": "UNKNOWN.md",
        "decision": "REMOVE-LOCAL",
        "authorized_scope": "UNKNOWN.md",
        "authorization_basis": "Fixture owner approval",
        "reason": "Ordinary file removal",
    }
    marker = {
        "template_sync": {
            "included_modules": document["modules"],
            "protected_file_decisions": [removal],
        }
    }
    migrated = run_migration_schema_control(stage, target, marker_document=marker)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    generated = yaml.safe_load((stage / ".github/instruction-profile.yml").read_text())
    assert generated["exceptions"] == []
    expected_decisions = candidate_installation_marker(marker)["template_sync"][
        "protected_file_decisions"
    ]
    assert expected_decisions[0] == removal
    assert generated["source_decisions"]["protected_file_decisions"] == expected_decisions
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr


def test_migration_direct_phrase_can_resemble_excluded_structured_section(tmp_path: Path) -> None:
    """A direct phrase takes precedence over a syntactically identical section key."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    anchor = "section:## Azure: review"
    for root in (stage, target):
        catalog_path = root / ".github/instruction-contracts.yml"
        catalog = yaml.safe_load(catalog_path.read_text())
        contract = catalog["instruction_contracts"][0]
        contract["required_phrases"].append(anchor)
        contract["required_sections"] = [
            {
                "heading": "## Azure: review",
                "next_heading": None,
                "required_paragraphs": ["Owner MUST review."],
                "requires_modules": ["azure-devops-collaboration"],
            }
        ]
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
    declaration = {
        "path": "AGENTS.md",
        "anchor": anchor,
        "content_sha256": hashlib.sha256((target / "AGENTS.md").read_bytes()).hexdigest(),
        "reason": "Fixture direct phrase",
        "authorization_basis": "Fixture owner approval",
    }
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    migrated = run_migration_schema_control(stage, target)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    generated = yaml.safe_load((stage / ".github/instruction-profile.yml").read_text())
    assert generated["exceptions"] == [declaration]
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr


def test_migration_uses_longest_overlapping_colon_heading_and_detects_mutant(
    tmp_path: Path,
) -> None:
    """A full heading must outrank a shorter heading with a plausible suffix."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    heading = "## Azure:paragraph:" + "a" * 64
    anchor = "section:" + heading
    for root in (stage, target):
        catalog_path = root / ".github/instruction-contracts.yml"
        catalog = yaml.safe_load(catalog_path.read_text())
        catalog["instruction_contracts"][0]["required_sections"] = [
            {
                "heading": "## Azure",
                "next_heading": heading,
                "required_paragraphs": ["Owner MUST review."],
                "requires_modules": ["azure-devops-collaboration"],
            },
            {
                "heading": heading,
                "next_heading": None,
                "required_paragraphs": ["Owner MUST validate."],
                "requires_modules": ["baseline"],
            },
        ]
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
    declaration = {
        "path": "AGENTS.md",
        "anchor": anchor,
        "content_sha256": hashlib.sha256((target / "AGENTS.md").read_bytes()).hexdigest(),
        "reason": "Fixture missing long heading",
        "authorization_basis": "Fixture owner approval",
    }
    # Fixed missing-heading, boundary and paragraph identities are independently
    # asserted; do not derive expected failures from the validator under test.
    declarations = [declaration] + [
        {**declaration, "anchor": anchor + suffix}
        for suffix in (
            ":boundary:66d48f215ef64df932d7f6213bfe29d3276997c3455f54ab40955aa9938c7a78",
            ":paragraph:1ae271af103a21057c05f2d53240e5694f34b8b461031f30c47b38619fa4f995",
        )
    ]
    document["exceptions"] = declarations
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    before = run(target)
    assert before.returncode == 0, before.stdout + before.stderr
    migrated = run_migration_schema_control(stage, target)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    generated = yaml.safe_load((stage / ".github/instruction-profile.yml").read_text())
    assert generated["exceptions"] == declarations
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    mutant = run_migration_schema_control(stage, target, reverse_section_precedence=True)
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    rejected = run(stage)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr


@pytest.mark.parametrize("decision", ["TAKE", "SKIP"])
@pytest.mark.parametrize("retained_catalog", [False, True])
@pytest.mark.parametrize("selected_finding", [False, True])
def test_migration_enforces_authoring_only_on_selected_content(
    tmp_path: Path, decision: str, retained_catalog: bool, selected_finding: bool
) -> None:
    """Reject selected authoring errors before changing a staged or retained profile."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    selection = stage if decision == "TAKE" else target
    discarded = target if decision == "TAKE" else stage
    invalid = selection if selected_finding else discarded
    source = (invalid / "AGENTS.md").read_text(encoding="utf-8")
    write(invalid, "AGENTS.md", source + "\n<br>\n")
    decisions = [
        {
            "path": "AGENTS.md",
            "decision": decision,
            "adoption_mode": "minimal-preservation",
            "authorization_basis": "Fixture owner",
            "authorized_scope": "AGENTS.md",
            "reason": "Reviewed content selection",
        }
    ]
    if retained_catalog:
        catalog = ".github/instruction-contracts.yml"
        decisions.append(
            {**decisions[0], "path": catalog, "decision": "SKIP", "authorized_scope": catalog}
        )
    marker = {
        "template_sync": {
            "included_modules": document["modules"],
            "protected_file_decisions": decisions,
        }
    }
    staged_profile = stage / ".github/instruction-profile.yml"
    original_profile = staged_profile.read_bytes()
    result = run_migration_schema_control(stage, target, marker_document=marker)
    assert result.returncode == int(selected_finding), result.stdout + result.stderr
    if selected_finding:
        assert "non-exceptable authoring error" in result.stderr
        assert "AGENTS.md:4:1: raw-html:" in result.stderr
        assert staged_profile.read_bytes() == original_profile


@pytest.mark.parametrize("path", ["AGENTS.md", "docs/review.md"])
@pytest.mark.parametrize("kind", ["direct", "section", "reference"])
@pytest.mark.parametrize("decision", ["TAKE", "SKIP"])
@pytest.mark.parametrize("candidate_failure", [True, False])
def test_migration_binds_only_selected_content(
    tmp_path: Path, path: str, kind: str, decision: str, candidate_failure: bool
) -> None:
    """Scoped declarations describe reconciled bytes, not a replaced local file."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    intact = "Agents MUST validate.\nAgents MUST preserve authority.\n"
    damaged = intact.replace("Agents MUST validate.\n", "") if kind == "direct" else intact
    if kind == "section":
        damaged += "\n## Azure review\n"
    elif kind == "reference":
        damaged += "\nUse Azure workflow.\n"
    for root in (stage, target):
        catalog = yaml.safe_load((root / ".github/instruction-contracts.yml").read_text())
        catalog["instruction_contracts"][0]["path"] = path
        if kind == "section":
            catalog["protected_guide_section_obligations"] = [
                {
                    "path": path,
                    "key": "azure-section",
                    "stale_headings": ["## Azure review"],
                    "target_modules": ["azure-devops-collaboration"],
                }
            ]
        elif kind == "reference":
            catalog["protected_guide_reference_obligations"] = [
                {
                    "path": path,
                    "key": "azure-reference",
                    "reference_kind": "prose-reference",
                    "tokens": ["Azure workflow"],
                    "target_modules": ["azure-devops-collaboration"],
                }
            ]
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
    write(target, path, "<!-- Local bytes. -->\n\n" + damaged)
    write(stage, path, damaged if candidate_failure else intact)
    marker: dict[str, Any] = {"template_sync": {"included_modules": document["modules"]}}
    fields = marker["template_sync"]
    if path == "AGENTS.md":
        fields["protected_file_decisions"] = [
            {
                "path": path,
                "decision": decision,
                "adoption_mode": "minimal-preservation",
                "authorization_basis": "Fixture owner",
                "authorized_scope": path,
                "reason": "Reviewed content selection",
            }
        ]
    else:
        fields["local_overrides"] = [
            {"path": path, "default_decision": decision, "reason": "Owner selection"}
        ]
    waiver = {
        "path": path,
        "reason": "Exact reviewed failure",
        "authorization_basis": "Fixture owner",
    }
    if kind == "direct":
        waiver["anchor"] = "Agents MUST validate."
        fields["instruction_contract_waivers"] = [waiver]
    else:
        waiver.update(
            {"contract_key": "azure-" + kind, "target_module": "azure-devops-collaboration"}
        )
        fields["protected_guide_contract_waivers"] = [waiver]
    before = (stage / ".github/instruction-profile.yml").read_bytes()
    selected = (stage if decision == "TAKE" else target) / path
    selected_text = selected.read_text(encoding="utf-8")
    migrated = run_migration_schema_control(stage, target, marker_document=marker)
    if kind == "direct" and decision == "TAKE" and not candidate_failure:
        assert migrated.returncode == 1, migrated.stdout + migrated.stderr
        assert "Instruction waiver conflicts with selected TAKE content" in migrated.stderr
        assert (stage / ".github/instruction-profile.yml").read_bytes() == before
        assert (target / path).read_text(encoding="utf-8").startswith("<!-- Local bytes.")
        return
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    generated = yaml.safe_load((stage / ".github/instruction-profile.yml").read_text())
    expected_count = int(decision == "SKIP" or candidate_failure)
    assert len(generated["exceptions"]) == expected_count
    if expected_count:
        assert (
            generated["exceptions"][0]["content_sha256"]
            == hashlib.sha256(selected_text.encode()).hexdigest()
        )
    # Reconcile the one fixture guide, then exercise the real installed CLI.
    write(stage, path, selected_text)
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    assert not (stage / ".template-sync").exists()
    if decision == "TAKE" and candidate_failure:
        mutant = run_migration_schema_control(
            stage, target, marker_document=marker, restore_content_preference=path
        )
        assert mutant.returncode == 0, mutant.stdout + mutant.stderr
        rejected = run(stage)
        assert rejected.returncode == 1, rejected.stdout + rejected.stderr
        assert "Exception does not match" in rejected.stderr
        restored = run_migration_schema_control(stage, target, marker_document=marker)
        assert restored.returncode == 0, restored.stdout + restored.stderr
    write(
        stage, path, selected_text.replace("Agents MUST preserve authority.", "Unreviewed removal.")
    )
    unrelated = run(stage)
    assert unrelated.returncode == 1, unrelated.stdout + unrelated.stderr


@pytest.mark.parametrize("selection", ["SKIP", "TAKE"])
def test_migration_selection_preserves_absence_and_old_bindings(
    tmp_path: Path, selection: str
) -> None:
    """SKIP absence stays absent; TAKE never renews prior standalone declarations."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    marker = {
        "template_sync": {
            "included_modules": document["modules"],
            "protected_file_decisions": [
                {
                    "path": "AGENTS.md",
                    "decision": selection,
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Fixture owner",
                    "authorized_scope": "AGENTS.md",
                    "reason": "Reviewed selection",
                }
            ],
        }
    }
    if selection == "SKIP":
        (target / "AGENTS.md").unlink()
        document["exceptions"] = [
            {
                "path": "AGENTS.md",
                "anchor": "file:absent",
                "content_sha256": "absent",
                "reason": "Reviewed absence",
                "authorization_basis": "Owner",
            }
        ]
    else:
        write(target, "AGENTS.md", "Agents MUST preserve authority.\n")
        write(
            stage, "AGENTS.md", "<!-- Selected replacement. -->\nAgents MUST preserve authority.\n"
        )
        document["exceptions"] = [
            {
                "path": "AGENTS.md",
                "anchor": "Agents MUST validate.",
                "content_sha256": hashlib.sha256((target / "AGENTS.md").read_bytes()).hexdigest(),
                "reason": "Old local binding",
                "authorization_basis": "Owner",
            }
        ]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    before_profile = (stage / ".github/instruction-profile.yml").read_bytes()
    migrated = run_migration_schema_control(stage, target, marker_document=marker)
    if selection == "TAKE":
        assert migrated.returncode == 1, migrated.stdout + migrated.stderr
        assert "Existing standalone exception conflicts" in migrated.stderr
        assert (stage / ".github/instruction-profile.yml").read_bytes() == before_profile
        assert yaml.safe_load((target / ".github/instruction-profile.yml").read_text()) == document
        return
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    generated = yaml.safe_load((stage / ".github/instruction-profile.yml").read_text())
    assert generated["exceptions"] == document["exceptions"]
    if selection == "SKIP":
        (stage / "AGENTS.md").unlink()
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ([("docs/", "SKIP"), ("docs/review.md", "TAKE")], "TAKE"),
        ([("docs/review.md", "TAKE"), ("docs/", "SKIP")], "TAKE"),
        ([("docs/review.md", "TAKE"), ("docs/review.md", "SKIP")], "SKIP"),
        ([("docs/review.md", "SKIP"), ("docs/review.md", "TAKE")], "TAKE"),
        ([("docs/", "SKIP"), ("other/", "TAKE")], "SKIP"),
        ([("docs/review.md/", "SKIP"), ("docs/review.md", "TAKE")], "TAKE"),
    ],
)
def test_migration_override_selection_matches_reconciliation(
    tmp_path: Path, overrides: list[tuple[str, str]], expected: str
) -> None:
    """Fixed precedence expectations independently match the real caller selector."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from instruction_profile_migration import selected_content_root
    from materialize_downstream_adoption import most_specific_local_override
    from template_sync_materialization_helpers import parse_marker_decision_data

    stage, target = tmp_path / "stage", tmp_path / "target"
    for root in (stage, target):
        write(root, "docs/review.md", "Reviewed guide\n")
        write(root, "AGENTS.md", "Reviewed agent\n")
    marker = {
        "included_modules": ["baseline"],
        "local_overrides": [
            {"path": path, "default_decision": decision, "reason": "Reviewed selection"}
            for path, decision in overrides
        ],
    }
    parsed = parse_marker_decision_data({"template_sync": marker})
    actual = most_specific_local_override("docs/review.md", parsed.local_overrides)
    assert actual is not None and actual.default_decision == expected
    chosen, taken = selected_content_root("docs/review.md", stage, target, marker)
    assert chosen == (stage if expected == "TAKE" else target)
    assert taken == (expected == "TAKE")
    protected_marker = {
        **marker,
        "local_overrides": [
            {
                "path": "AGENTS.md",
                "default_decision": "TAKE",
                "reason": "Cannot override protected SKIP",
            }
        ],
        "protected_file_decisions": [{"path": "AGENTS.md", "decision": "SKIP"}],
    }
    assert selected_content_root("AGENTS.md", stage, target, protected_marker) == (target, False)


def test_materialized_protected_waivers_follow_take_skip_and_noop(tmp_path: Path) -> None:
    """Actual reconciliation and installed validation agree on selected guide bytes."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from template_sync_materialization_helpers import (
        is_protected_instruction_path,
        iter_safe_repository_files,
        parse_manifest_mappings,
        selected_relation_for_path,
    )

    modules = {
        "baseline",
        "agent-instructions",
        "instruction-enforcement",
        "agent-codex",
        "github-actions",
    }
    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    _, mappings = parse_manifest_mappings(manifest)
    protected = []
    for relative in iter_safe_repository_files(ROOT)[0]:
        relation = selected_relation_for_path(relative, mappings)
        if (
            relation is not None
            and relation.is_retained_by(modules)
            and is_protected_instruction_path(relative)
        ):
            protected.append(relative)
    for case in ("empty-take", "existing-take", "existing-skip"):
        target = tmp_path / case
        previous_text = ""
        if case != "empty-take":
            previous_text = "<!-- Local annotation. -->\n" + (
                tmp_path / "empty-take/AGENTS.md"
            ).read_text(encoding="utf-8")
            write(target, "AGENTS.md", previous_text)
        decisions = [
            {
                "path": path,
                "decision": "SKIP" if case == "existing-skip" and path == "AGENTS.md" else "TAKE",
                "adoption_mode": "minimal-preservation",
                "authorization_basis": "Fixture owner selects this exact path",
                "authorized_scope": path,
                "reason": "Native content binding control",
            }
            for path in protected
        ]
        marker = {
            "template_sync": {
                "source_repo": "https://github.com/franklesniak/copilot-repo-template",
                "included_modules": sorted(modules),
                "protected_file_decisions": decisions,
                "protected_guide_contract_waivers": [
                    _constitution_azure_section_waiver(),
                    {
                        "path": "AGENTS.md",
                        "contract_key": "agents-azure-devops-pr-review-protocol",
                        "target_module": "azure-devops-collaboration",
                        "reason": "Retain reviewed protocol",
                        "authorization_basis": "Fixture owner retains this protocol",
                    },
                ],
            }
        }
        write(target, "decisions.yml", yaml.safe_dump(marker))
        command = [
            sys.executable,
            str(ROOT / ".template-sync/scripts/materialize_downstream_adoption.py"),
            "--template-root",
            str(ROOT),
            "--target-root",
            str(target),
            "--decisions-file",
            "decisions.yml",
        ]
        adopted = subprocess.run(command, check=False, capture_output=True, text=True, timeout=60)
        assert adopted.returncode == 0, adopted.stdout + adopted.stderr
        validated = run(target)
        assert validated.returncode == 0, validated.stdout + validated.stderr
        assert not (target / ".template-sync").exists()
        selected_text = (target / "AGENTS.md").read_text(encoding="utf-8")
        assert selected_text == (
            previous_text
            if case == "existing-skip"
            else (tmp_path / "empty-take/AGENTS.md").read_text(encoding="utf-8")
        )
        generated_path = target / ".github/instruction-profile.yml"
        before = generated_path.read_bytes()
        generated = yaml.safe_load(before)
        assert len(generated["exceptions"]) == 2
        exceptions = {item["path"]: item for item in generated["exceptions"]}
        assert set(exceptions) == {CONSTITUTION, "AGENTS.md"}
        assert exceptions[CONSTITUTION] == _constitution_azure_section_exception(modules)
        assert (
            exceptions["AGENTS.md"]["content_sha256"]
            == hashlib.sha256(selected_text.encode()).hexdigest()
        )
        repeated = subprocess.run(command, check=False, capture_output=True, text=True, timeout=60)
        assert repeated.returncode == 0, repeated.stdout + repeated.stderr
        assert generated_path.read_bytes() == before


@pytest.mark.parametrize("case", ["absent-skip", "missing-candidate", "external-candidate"])
def test_selected_content_keeps_absence_and_path_guards(tmp_path: Path, case: str) -> None:
    """Neither candidate absence nor an escaping symlink invents selected authority."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from instruction_profile_migration import selected_content_root
    from template_sync_materialization_helpers import TemplateSyncMaterializationError

    stage, target = tmp_path / "stage", tmp_path / "target"
    stage.mkdir()
    target.mkdir()
    marker = {
        "included_modules": ["baseline"],
        "protected_file_decisions": [
            {"path": "AGENTS.md", "decision": "SKIP" if case == "absent-skip" else "TAKE"}
        ],
    }
    if case == "absent-skip":
        write(stage, "AGENTS.md", "Candidate must not fill absent SKIP\n")
        assert selected_content_root("AGENTS.md", stage, target, marker) == (target, False)
    elif case == "missing-candidate":
        write(target, "AGENTS.md", "Retained local bytes\n")
        assert selected_content_root("AGENTS.md", stage, target, marker) == (target, False)
    else:
        outside = tmp_path / "outside.md"
        outside.write_text("External bytes\n", encoding="utf-8")
        (stage / "AGENTS.md").symlink_to(outside)
        with pytest.raises(TemplateSyncMaterializationError, match="escapes the repository root"):
            selected_content_root("AGENTS.md", stage, target, marker)


@pytest.mark.parametrize("guard", ["anchor", "digest", "both"])
def test_retained_declaration_guards_reject_before_candidate_write(
    tmp_path: Path, guard: str
) -> None:
    """Removing each compatibility condition restores a false migration success."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    text = "Agents MUST preserve authority.\n"
    for root in (stage, target):
        write(root, "AGENTS.md", text)
    declaration = {
        "path": "AGENTS.md",
        "anchor": "Agents MUST validate.",
        "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "reason": "Reviewed local text",
        "authorization_basis": "Fixture owner",
    }
    if guard == "anchor":
        declaration["anchor"] = "Agents MUST preserve authority."
    else:
        declaration["content_sha256"] = "0" * 64
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    destination = stage / ".github/instruction-profile.yml"
    before = destination.read_bytes()
    retained = (target / ".github/instruction-profile.yml").read_bytes()
    rejected = run_migration_schema_control(stage, target)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert (
        "Existing standalone exception conflicts with selected content: AGENTS.md:"
        in rejected.stderr
    )
    assert "Review or remove the declaration" in rejected.stderr
    assert destination.read_bytes() == before
    assert (target / ".github/instruction-profile.yml").read_bytes() == retained
    mutant = run_migration_schema_control(stage, target, omit_retained_check=guard)
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    assert destination.read_bytes() != before
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1
    with pytest.raises(AssertionError):
        assert destination.read_bytes() == before


def test_retained_declarations_fail_before_real_materializer_writes(tmp_path: Path) -> None:
    """Real adoption rejects stale retained bindings without changing the target."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from template_sync_materialization_helpers import (
        is_protected_instruction_path,
        iter_safe_repository_files,
        parse_manifest_mappings,
        selected_relation_for_path,
    )

    modules = {
        "baseline",
        "agent-instructions",
        "instruction-enforcement",
        "agent-codex",
        "github-actions",
    }
    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    _, mappings = parse_manifest_mappings(manifest)
    decisions = []
    for relative in iter_safe_repository_files(ROOT)[0]:
        relation = selected_relation_for_path(relative, mappings)
        if (
            relation is not None
            and relation.is_retained_by(modules)
            and is_protected_instruction_path(relative)
        ):
            decisions.append(
                {
                    "path": relative,
                    "decision": "TAKE",
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Fixture owner selects this exact path",
                    "authorized_scope": relative,
                    "reason": "Retained declaration lifecycle",
                }
            )
    marker: dict[str, Any] = {
        "template_sync": {
            "source_repo": "https://github.com/franklesniak/copilot-repo-template",
            "included_modules": sorted(modules),
            "protected_file_decisions": decisions,
            "protected_guide_contract_waivers": [
                _constitution_azure_section_waiver(),
                {
                    "path": "AGENTS.md",
                    "contract_key": "agents-azure-devops-pr-review-protocol",
                    "target_module": "azure-devops-collaboration",
                    "reason": "Reviewed fixture protocol",
                    "authorization_basis": "Fixture owner retains protocol",
                },
            ],
        }
    }

    def adopt(target: Path, *, omit_guard: bool = False) -> subprocess.CompletedProcess[str]:
        arguments = [
            str(ROOT / ".template-sync/scripts/materialize_downstream_adoption.py"),
            "--template-root",
            str(ROOT),
            "--target-root",
            str(target),
            "--decisions-file",
            "decisions.yml",
        ]
        command = [sys.executable, "-B", *arguments]
        if omit_guard:
            # Change only the reviewed migration module in this child process.
            guard = "(path, anchor) not in failure_keys[content_root] or original_digest != digest"
            code = (
                "import sys, runpy\n"
                f"sys.path.insert(0, {str(ROOT / '.template-sync/scripts')!r})\n"
                "import instruction_profile_migration as migration\n"
                "source = migration.Path(migration.__file__).read_text(encoding='utf-8')\n"
                f"assert source.count({guard!r}) == 1\n"
                f"source = source.replace({guard!r}, 'False')\n"
                "exec(compile(source, migration.__file__, 'exec'), migration.__dict__)\n"
                f"sys.argv = {arguments!r}\n"
                "runpy.run_path(sys.argv[0], run_name='__main__')\n"
            )
            command = [sys.executable, "-B", "-c", code]
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def snapshot(target: Path) -> dict[str, bytes]:
        files, skipped = iter_safe_repository_files(target, skipped_dirs=())
        assert not skipped
        return {relative: (target / relative).read_bytes() for relative in files}

    seed = tmp_path / "seed"
    write(seed, "decisions.yml", yaml.safe_dump(marker))
    initial = adopt(seed)
    assert initial.returncode == 0, initial.stdout + initial.stderr
    validated = run(seed)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    for case in (
        "take-changed",
        "skip-changed",
        "take-same",
        "take-absent",
        "override-absent",
        "skip-stale",
    ):
        target = tmp_path / case
        shutil.copytree(seed, target)
        selection = yaml.safe_load(yaml.safe_dump(marker))
        del selection["template_sync"]["protected_guide_contract_waivers"]
        profile_path = target / ".github/instruction-profile.yml"
        document = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
        relative = "docs/PR_REVIEW_PROMPTS.md" if case == "override-absent" else "AGENTS.md"
        if case in ("take-changed", "skip-changed", "skip-stale"):
            text = "<!-- Reviewed local annotation. -->\n" + (target / relative).read_text(
                encoding="utf-8"
            )
            write(target, relative, text)
            if case != "skip-stale":
                for declaration in document["exceptions"]:
                    if declaration["path"] == relative:
                        declaration["content_sha256"] = hashlib.sha256(text.encode()).hexdigest()
        if "absent" in case:
            (target / relative).unlink()
            document["exceptions"] = [
                item for item in document["exceptions"] if item["path"] != relative
            ]
            document["exceptions"].append(
                {
                    "path": relative,
                    "anchor": "file:absent",
                    "content_sha256": "absent",
                    "reason": "Explicit fixture absence",
                    "authorization_basis": "Fixture owner declaration",
                }
            )
        if case.startswith("skip"):
            next(
                item
                for item in selection["template_sync"]["protected_file_decisions"]
                if item["path"] == relative
            )["decision"] = "SKIP"
        if case == "override-absent":
            selection["template_sync"]["local_overrides"] = [
                {
                    "path": relative,
                    "default_decision": "TAKE",
                    "reason": "Reviewed staged documentation",
                }
            ]
        write(target, ".github/instruction-profile.yml", yaml.safe_dump(document, sort_keys=False))
        write(target, "decisions.yml", yaml.safe_dump(selection))
        before_validation = run(target)
        assert before_validation.returncode == (
            1 if case == "skip-stale" else 0
        ), before_validation.stderr
        before = snapshot(target)
        result = adopt(target)
        assert not (target / ".template-sync").exists()
        if case in ("skip-changed", "take-same"):
            assert result.returncode == 0, result.stdout + result.stderr
            retained = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
            assert retained["exceptions"] == document["exceptions"]
            after_validation = run(target)
            assert after_validation.returncode == 0, (
                after_validation.stdout + after_validation.stderr
            )
            before_repeat = snapshot(target)
            repeated = adopt(target)
            assert repeated.returncode == 0, repeated.stdout + repeated.stderr
            assert snapshot(target) == before_repeat
        else:
            assert result.returncode == 1, result.stdout + result.stderr
            assert (
                f"Existing standalone exception conflicts with selected content: {relative}:"
                in result.stderr
            )
            assert snapshot(target) == before
            if case == "take-changed":
                mutant = adopt(target, omit_guard=True)
                assert mutant.returncode == 0, mutant.stdout + mutant.stderr
                assert snapshot(target) != before
                after_mutation = run(target)
                assert after_mutation.returncode == 1, after_mutation.stderr
                with pytest.raises(AssertionError):
                    assert mutant.returncode == 1
                with pytest.raises(AssertionError):
                    assert snapshot(target) == before


def test_excluded_scope_retires_prior_declaration_before_digest_check(tmp_path: Path) -> None:
    """Known module retirement does not require renewing an obsolete content hash."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    for root in (stage, target):
        catalog_path = root / ".github/instruction-contracts.yml"
        catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8"))
        catalog["instruction_contracts"][0]["requires_modules"] = ["python"]
        write(root, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
    declaration = {
        "path": "AGENTS.md",
        "anchor": "Agents MUST validate.",
        "content_sha256": "0" * 64,
        "reason": "Old declaration for removed scope",
        "authorization_basis": "Fixture owner",
    }
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    migrated = run_migration_schema_control(stage, target)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    destination = stage / ".github/instruction-profile.yml"
    generated = yaml.safe_load(destination.read_text(encoding="utf-8"))
    assert generated["exceptions"] == []
    assert generated["source_decisions"]["retired_exceptions"] == [declaration]
    validated = run(stage)
    assert validated.returncode == 0, validated.stdout + validated.stderr


def _constitution_azure_section_waiver() -> dict[str, str]:
    """Declare the fixture's retained constitution subsection."""
    return {
        "path": CONSTITUTION,
        "contract_key": AZURE_PROFILE_FINDINGS["constitution-section"][1],
        "target_module": "azure-devops-collaboration",
        "reason": "Reviewed fixture constitution subsection",
        "authorization_basis": "Fixture owner retains this protocol",
    }


def _constitution_azure_section_exception(modules: set[str]) -> dict[str, str]:
    """Bind a preserved fixture profile to the selected constitution bytes."""
    with pytest.MonkeyPatch.context() as imports:
        imports.syspath_prepend(str(ROOT / ".template-sync/scripts"))
        from template_sync_materialization_helpers import remove_inline_blocks_for_modules

    source = (ROOT / CONSTITUTION).read_text(encoding="utf-8")
    selected = remove_inline_blocks_for_modules(source, modules, relative_path=CONSTITUTION)
    waiver = _constitution_azure_section_waiver()
    return {
        "path": CONSTITUTION,
        "anchor": AZURE_PROFILE_FINDINGS["constitution-section"][2],
        "content_sha256": hashlib.sha256(selected.encode("utf-8")).hexdigest(),
        "reason": waiver["reason"],
        "authorization_basis": waiver["authorization_basis"],
    }


def enforcement_adoption_decisions(
    modules: set[str], *, skipped_path: str | None = None
) -> dict[str, Any]:
    """Build public decisions for an actual template adoption fixture."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from template_sync_materialization_helpers import (
        is_protected_instruction_path,
        iter_safe_repository_files,
        parse_manifest_mappings,
        selected_relation_for_path,
    )

    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_text(encoding="utf-8"))
    _, mappings = parse_manifest_mappings(manifest)
    decisions = []
    for relative in iter_safe_repository_files(ROOT)[0]:
        relation = selected_relation_for_path(relative, mappings)
        if (
            relation
            and relation.is_retained_by(modules)
            and is_protected_instruction_path(relative)
        ):
            decisions.append(
                {
                    "path": relative,
                    "decision": "SKIP" if relative == skipped_path else "TAKE",
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Fixture owner selects this exact path",
                    "authorized_scope": relative,
                    "reason": "Enforcement input lifecycle",
                }
            )
    marker: dict[str, Any] = {
        "included_modules": sorted(modules),
        "source_repo": "https://github.com/franklesniak/copilot-repo-template",
        "protected_file_decisions": decisions,
    }
    if "agent-instructions" in modules and "azure-devops-collaboration" not in modules:
        waivers = [_constitution_azure_section_waiver()]
        if "agent-codex" in modules:
            waivers.append(
                {
                    "path": "AGENTS.md",
                    "contract_key": "agents-azure-devops-pr-review-protocol",
                    "target_module": "azure-devops-collaboration",
                    "reason": "Reviewed fixture protocol",
                    "authorization_basis": "Fixture owner retains protocol",
                }
            )
        marker["protected_guide_contract_waivers"] = waivers
    if skipped_path is not None and not is_protected_instruction_path(skipped_path):
        marker["local_overrides"] = [
            {
                "path": skipped_path,
                "default_decision": "SKIP",
                "reason": "Fixture owner retains local input",
            }
        ]
    return {"template_sync": marker}


def run_enforcement_adoption(
    target: Path, *, omit_check: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run adoption, optionally removing one preflight only inside a child process."""
    arguments = [
        str(ROOT / ".template-sync/scripts/materialize_downstream_adoption.py"),
        "--template-root",
        str(ROOT),
        "--target-root",
        str(target),
        "--decisions-file",
        "decisions.yml",
    ]
    command = [sys.executable, "-B", *arguments]
    if omit_check is not None:
        guards = {
            "inputs": "    validate_selected_enforcement_inputs(staging_root, target_root, marker)\n",
            "applicability": "    validate_skipped_profile_applicability(target_root, marker)\n",
        }
        guard = guards[omit_check]
        program = (
            "import sys, runpy\n"
            f"sys.path.insert(0, {str(ROOT / '.template-sync/scripts')!r})\n"
            "import instruction_profile_migration as migration\n"
            "source = migration.Path(migration.__file__).read_text(encoding='utf-8')\n"
            f"assert source.count({guard!r}) == 1\n"
            f"source = source.replace({guard!r}, '')\n"
            "exec(compile(source, migration.__file__, 'exec'), migration.__dict__)\n"
            f"sys.argv = {arguments!r}\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        command = [sys.executable, "-B", "-c", program]
    return subprocess.run(command, capture_output=True, text=True, check=False, timeout=90)


def snapshot_enforcement_target(target: Path) -> dict[str, bytes]:
    """Capture every regular fixture file to detect writes before rejection."""
    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from template_sync_materialization_helpers import iter_safe_repository_files

    paths, skipped = iter_safe_repository_files(target, skipped_dirs=())
    assert not skipped
    return {relative: (target / relative).read_bytes() for relative in paths}


@pytest.mark.parametrize(
    ("relative", "sync"),
    [
        (".github/instruction-profile.yml", False),
        ("schemas/instruction-profile.schema.json", False),
        (".github/scripts/validate_instruction_profile.py", False),
        (".github/scripts/instruction_contract_core.py", False),
        (".github/scripts/instruction_contract_support.py", False),
        (".github/instruction-contracts.yml", False),
        ("schemas/instruction-contracts.schema.json", False),
        (".github/instruction-profile.yml", True),
    ],
)
def test_skipped_missing_enforcement_inputs_reject_before_adoption_writes(
    tmp_path: Path, relative: str, sync: bool
) -> None:
    """A retained hook cannot be installed successfully with a missing selected input."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    if sync:
        modules.add("template-sync-support")
    marker = enforcement_adoption_decisions(modules, skipped_path=relative)
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    result = run_enforcement_adoption(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        f"Selected enforcement input is missing or not a regular file: {relative}" in result.stderr
    )
    assert snapshot_enforcement_target(tmp_path) == before


@pytest.mark.parametrize("mode", ["policy-only", "marker", "standalone"])
@pytest.mark.parametrize("local", ["missing", "malformed"])
def test_local_roster_skip_requires_valid_existing_bytes_before_writes(
    tmp_path: Path, mode: str, local: str
) -> None:
    """All adoption modes reject an absent or invalid selected protected roster."""
    modules = {"agent-instructions", "agent-codex"}
    if mode != "policy-only":
        modules.update({"baseline", "instruction-enforcement"})
    if mode != "standalone":
        modules.add("template-sync-support")
    relative = ".github/decision-making-stakeholders.md"
    marker = enforcement_adoption_decisions(modules, skipped_path=relative)
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    if local == "malformed":
        source = (ROOT / relative).read_text(encoding="utf-8")
        write(tmp_path, relative, source.replace("| S11 |", "| S12 |", 1))
    before = snapshot_enforcement_target(tmp_path)

    result = run_enforcement_adoption(tmp_path)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"Protected SKIP requires a valid stakeholder roster at {relative}." in result.stderr
    anchor = "file:absent" if local == "missing" else "section:## Stakeholders:table-columns:"
    assert anchor in result.stderr
    assert before == snapshot_enforcement_target(tmp_path)


@pytest.mark.parametrize("sync", [False, True])
@pytest.mark.parametrize(
    "weakening",
    ["missing", "columns", "successor", "section-heading", "heading", "phrase", "module"],
)
def test_selected_catalog_must_enforce_stakeholder_roster(
    tmp_path: Path, sync: bool, weakening: str
) -> None:
    """A preserved catalog may remain local when it still checks the roster."""
    modules = {"baseline", "agent-instructions", "agent-codex", "instruction-enforcement"}
    relative = ".github/instruction-contracts.yml"
    if sync:
        modules.add("template-sync-support")
        relative = ".template-sync/instruction-contracts.yml"
    roster = ".github/decision-making-stakeholders.md"
    decisions = enforcement_adoption_decisions(modules, skipped_path=relative)
    current = (ROOT / relative).read_text(encoding="utf-8")
    old = yaml.safe_load(current)
    records = old["instruction_contracts"]
    record = next(item for item in records if item["path"] == roster)
    section = next(item for item in record["required_sections"] if "required_table_columns" in item)
    match weakening:
        case "missing":
            records.remove(record)
        case "columns":
            section["required_table_columns"].remove("Stakeholder")
        case "successor":
            section["next_heading"] = "## A different successor"
        case "section-heading":
            section["heading"] = "## Alternate roster"
        case "heading":
            record["required_headings"].remove("## Scope")
        case "phrase":
            del record["required_phrases"]
        case "module":
            section["requires_modules"] = ["azure-devops-collaboration"]

    rejected = tmp_path / "old"
    write(rejected, relative, yaml.safe_dump(old))
    write(rejected, "decisions.yml", yaml.safe_dump(decisions))
    before = snapshot_enforcement_target(rejected)
    missing = run_enforcement_adoption(rejected)
    assert missing.returncode == 1, missing.stdout + missing.stderr
    assert (
        f"Selected enforcement catalog lacks the active stakeholder roster contract: {relative}."
        in missing.stderr
    )
    assert before == snapshot_enforcement_target(rejected)

    if weakening != "missing":
        return

    allowed = tmp_path / "reviewed"
    write(allowed, relative, current)
    write(allowed, "decisions.yml", yaml.safe_dump(decisions))
    applied = run_enforcement_adoption(allowed)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert (allowed / relative).read_text(encoding="utf-8") == current
    assert (allowed / roster).is_file()


def test_roster_skip_migrates_from_marker_to_standalone(tmp_path: Path) -> None:
    """Both deployed modes validate the same locally tailored roster bytes."""
    relative = ".github/decision-making-stakeholders.md"
    marker_modules = {
        "baseline",
        "agent-instructions",
        "agent-codex",
        "instruction-enforcement",
        "template-sync-support",
    }
    write(tmp_path, "decisions.yml", yaml.safe_dump(enforcement_adoption_decisions(marker_modules)))
    adopted = run_enforcement_adoption(tmp_path)
    assert adopted.returncode == 0, adopted.stdout + adopted.stderr
    marker_profile = yaml.safe_load((tmp_path / ".github/instruction-profile.yml").read_bytes())
    assert marker_profile["mode"] == "marker"

    roster = tmp_path / relative
    local = roster.read_text(encoding="utf-8").replace(
        "## Stakeholders\n", "## Stakeholders\n\n### Besoins locaux\n", 1
    )
    customized = local.replace("\n", "\r\n").encode("utf-8")
    roster.write_bytes(customized)
    marker_result = run(tmp_path)
    assert marker_result.returncode == 0, marker_result.stdout + marker_result.stderr

    standalone_modules = marker_modules - {"template-sync-support"}
    decisions = enforcement_adoption_decisions(standalone_modules, skipped_path=relative)
    decisions["template_sync"]["local_overrides"] = [
        {
            "path": path,
            "default_decision": "TAKE",
            "reason": "Fixture owner accepts removal of dependency on sync support.",
        }
        for path in (".pre-commit-config.yaml", "CONTRIBUTING.md", "README.md")
    ]
    write(tmp_path, "decisions.yml", yaml.safe_dump(decisions))
    migrated = run_enforcement_adoption(tmp_path)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert roster.read_bytes() == customized

    sys.path.insert(0, str(ROOT / ".template-sync/scripts"))
    from template_sync_materialization_helpers import (
        iter_safe_repository_files,
        parse_manifest_mappings,
        selected_relation_for_path,
    )

    manifest = yaml.safe_load((ROOT / ".template-sync/manifest.yml").read_bytes())
    _, mappings = parse_manifest_mappings(manifest)
    for filename in iter_safe_repository_files(tmp_path)[0]:
        relation = selected_relation_for_path(filename, mappings)
        if relation is not None and not relation.is_retained_by(standalone_modules):
            (tmp_path / filename).unlink()
    support_root = tmp_path / ".template-sync"
    assert support_root.resolve().parent == tmp_path.resolve()
    shutil.rmtree(support_root)
    standalone_result = run(tmp_path)
    assert standalone_result.returncode == 0, standalone_result.stdout + standalone_result.stderr
    assert "Mode: standalone" in standalone_result.stdout
    assert roster.read_bytes() == customized


@pytest.mark.parametrize(
    ("mode", "runtime"),
    [
        ("standalone", "missing"),
        ("marker", "missing"),
        ("policy-only", "missing"),
        ("standalone", "nomatch"),
    ],
)
def test_materializer_uses_selected_phrase_mode_for_retained_roster(
    tmp_path: Path, mode: str, runtime: str
) -> None:
    """Prerequisite failures must replace false structural misses before target writes."""
    roster = ".github/decision-making-stakeholders.md"
    profile_path = ".github/instruction-profile.yml"
    installed = {
        "baseline",
        "agent-instructions",
        "agent-codex",
        "instruction-enforcement",
        "template-sync-support",
    }
    write(tmp_path, "decisions.yml", yaml.safe_dump(enforcement_adoption_decisions(installed)))
    first = run_enforcement_adoption(tmp_path)
    assert first.returncode == 0, first.stdout + first.stderr
    text = (tmp_path / roster).read_text(encoding="utf-8")
    phrase = (
        "Consider any other stakeholders that you can think of that are relevant "
        "to the situation under evaluation."
    )
    assert text.count(" " + phrase) == 1
    replacement = " Other circumstances apply." if runtime == "nomatch" else "\n\n- " + phrase
    write(tmp_path, roster, text.replace(" " + phrase, replacement, 1))
    document = yaml.safe_load((tmp_path / profile_path).read_bytes())
    document["required_phrase_mode"] = "rendered"
    write(tmp_path, profile_path, yaml.safe_dump(document))
    retained = set(installed)
    if mode == "standalone":
        retained.remove("template-sync-support")
    elif mode == "policy-only":
        retained.difference_update({"baseline", "instruction-enforcement"})
    decisions = enforcement_adoption_decisions(retained, skipped_path=roster)
    if runtime == "nomatch":
        decisions["template_sync"]["instruction_contract_waivers"] = [
            {
                "path": roster,
                "anchor": phrase,
                "reason": "Local declaration fixture",
                "authorization_basis": "Fixture source evidence",
            }
        ]
    write(tmp_path, "decisions.yml", yaml.safe_dump(decisions))
    before = snapshot_enforcement_target(tmp_path)
    script = ROOT / ".template-sync/scripts/materialize_downstream_adoption.py"
    bootstrap = """
from contextlib import nullcontext
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[2]).parents[2] / ".github/scripts"))
import instruction_contract_core as core

def unavailable():
    raise core.support.RenderedPhrasePrerequisiteError("cmarkgfm", "fixture unavailable")

if sys.argv[1] == "nomatch":
    core.support.load_rendered_phrase_runtime = object
    core.support.RenderedNativeTreeAccess = lambda _runtime: object()
    core.support.open_rendered_native_tree = lambda *_args: nullcontext(object())
    core.verified_rendered_policy_units = lambda *_args: ()
    core.match_verified_rendered_phrases = lambda *_args, **_kwargs: set()
else:
    core.support.load_rendered_phrase_runtime = unavailable
sys.argv = sys.argv[2:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            bootstrap,
            runtime,
            str(script),
            "--template-root",
            str(ROOT),
            "--target-root",
            str(tmp_path),
            "--decisions-file",
            "decisions.yml",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    if mode == "policy-only" or runtime == "nomatch":
        assert "Protected SKIP requires a valid stakeholder roster" in result.stderr
        assert "Consider any other stakeholders" in result.stderr
        assert "fixture unavailable" not in result.stderr
    else:
        assert "mode 'rendered', prerequisite cmarkgfm: fixture unavailable" in result.stderr
        assert "Consider any other stakeholders" not in result.stderr
    assert before == snapshot_enforcement_target(tmp_path)


@pytest.mark.parametrize("sync", [False, True])
def test_preserved_profile_directory_rejects_before_adoption_writes(
    tmp_path: Path, sync: bool
) -> None:
    """A wrong-kind profile fails before unrelated files are installed."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    if sync:
        modules.add("template-sync-support")
    relative = ".github/instruction-profile.yml"
    marker = enforcement_adoption_decisions(modules, skipped_path=relative)
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    (tmp_path / relative).mkdir(parents=True)
    before = snapshot_enforcement_target(tmp_path)
    result = run_enforcement_adoption(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        f"Selected enforcement input is missing or not a regular file: {relative}" in result.stderr
    )
    assert snapshot_enforcement_target(tmp_path) == before


@pytest.mark.parametrize(
    ("case", "sync", "field"),
    [
        ("wrong-mode", False, "mode"),
        ("missing-module", False, "modules"),
        ("extra-module", False, "modules"),
        ("wrong-mode", True, "mode"),
        ("upstream-context", True, "context"),
    ],
)
def test_preserved_profile_applicability_rejects_before_adoption_writes(
    tmp_path: Path, case: str, sync: bool, field: str
) -> None:
    """Schema-valid local applicability cannot silently override selected modules or mode."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    if sync:
        modules.add("template-sync-support")
    relative = ".github/instruction-profile.yml"
    marker = enforcement_adoption_decisions(modules, skipped_path=relative)
    local: dict[str, Any] = {
        "version": 1,
        "mode": "standalone",
        "modules": sorted(modules - {"template-sync-support"}),
        "exceptions": [],
    }
    if (case == "wrong-mode" and not sync) or case == "upstream-context":
        local = {
            "version": 1,
            "mode": "marker",
            "context": "upstream-template" if sync else "downstream",
        }
    if case == "missing-module":
        local["modules"].remove("agent-codex")
    if case == "extra-module":
        local["modules"].append("agent-claude")
    write(tmp_path, relative, yaml.safe_dump(local))
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    result = run_enforcement_adoption(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"Preserved {relative} {field} conflicts" in result.stderr
    assert snapshot_enforcement_target(tmp_path) == before


@pytest.mark.parametrize("sync", [False, True])
def test_valid_skipped_profile_keeps_local_bytes_and_repeated_adoption(
    tmp_path: Path, sync: bool
) -> None:
    """Owner comments, exceptions and module ordering survive repeated materialization."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    if sync:
        modules.add("template-sync-support")
    marker = enforcement_adoption_decisions(modules)
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    initial = run_enforcement_adoption(tmp_path)
    assert initial.returncode == 0, initial.stdout + initial.stderr
    validated = run(tmp_path)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    relative = ".github/instruction-profile.yml"
    local = yaml.safe_load((tmp_path / relative).read_text(encoding="utf-8"))
    if not sync:
        local["modules"].reverse()
    preserved = "# Owner comment must remain.\n" + yaml.safe_dump(local, sort_keys=False)
    write(tmp_path, relative, preserved)
    marker = enforcement_adoption_decisions(modules, skipped_path=relative)
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    for _ in range(2):
        adopted = run_enforcement_adoption(tmp_path)
        assert adopted.returncode == 0, adopted.stdout + adopted.stderr
        assert (tmp_path / relative).read_bytes() == preserved.encode("utf-8")
        validated = run(tmp_path)
        assert validated.returncode == 0, validated.stdout + validated.stderr


def protected_file_section(text: str) -> str:
    """Select the governed section without inspecting examples elsewhere."""
    return text.split("## Protected Instruction Files\n", 1)[1].split("\n## ", 1)[0]


def protected_file_list_and_authorization(text: str) -> str:
    """Select the shared block before the unchanged platform-specific guidance."""
    section = protected_file_section(text)
    paragraph, boundary, _ = section.partition("\n\nIf a style-guide update appears warranted")
    assert boundary
    return paragraph


def check_retained_protection(
    target: Path, relative: str, required: set[str], excluded: set[str]
) -> None:
    """Compare only the protected list and authorization with the retained canonical scope."""
    paragraph = protected_file_list_and_authorization(
        (target / relative).read_text(encoding="utf-8")
    )
    actual = set(re.findall(r"`([^`]+)`", paragraph))
    missing = required - actual
    assert not missing, f"{relative}: missing protected paths {', '.join(sorted(missing))}"
    stale = excluded & actual
    assert not stale, f"{relative}: excluded protected paths {', '.join(sorted(stale))}"
    prefix = "../../" if relative.startswith(".cursor/") else ""
    link = f"({prefix}.github/copilot-instructions.md#protected-instruction-files)"
    assert link in paragraph, relative
    assert "directly and explicitly authorized" in paragraph, relative
    assert "specific protected-governance change in the current task." in paragraph, relative
    assert "Implied consent is not enough;" in paragraph, relative


def check_missing_protected_path(
    target: Path, relative: str, required: set[str], excluded: set[str], path: str
) -> None:
    """Remove one name, verify the targeted failure, and restore the input bytes."""
    platform = target / relative
    before = platform.read_bytes()
    text = platform.read_text(encoding="utf-8")
    section = protected_file_list_and_authorization(text)
    name = f"`{path}`"
    assert path in required
    assert section.count(name) == 1
    try:
        broken = section.replace(name, "", 1)
        write(target, relative, text.replace(section, broken, 1))
        message = re.escape(f"{relative}: missing protected paths {path}")
        with pytest.raises(AssertionError, match=f"(?m)^{message}$"):
            check_retained_protection(target, relative, required, excluded)
    finally:
        platform.write_bytes(before)
    assert platform.read_bytes() == before
    check_retained_protection(target, relative, required, excluded)


@pytest.mark.parametrize(
    ("excluded", "mode"),
    [
        (set(), "marker"),
        ({"github-actions"}, "marker"),
        ({"instruction-enforcement"}, None),
        ({"agent-cursor"}, "marker"),
        ({"template-sync-support"}, "standalone"),
        ({"template-sync-support", "agent-codex"}, "standalone"),
    ],
    ids=[
        "marker",
        "marker-no-github-actions",
        "marker-no-instruction-enforcement",
        "marker-no-cursor",
        "standalone",
        "standalone-no-codex",
    ],
)
def test_retained_agent_protection_lists(
    tmp_path: Path, excluded: set[str], mode: str | None
) -> None:
    """Retained platform protection follows the adopted canonical list."""
    from tests.test_materialize_downstream_adoption import (
        FULL_TEMPLATE_MODULES,
        materialize_module_fixture,
    )

    platform_paths = {
        "agent-codex": "AGENTS.md",
        "agent-claude": "CLAUDE.md",
        "agent-cursor": ".cursor/rules/repository-instructions.mdc",
        "agent-gemini": "GEMINI.md",
        "agent-hermes": ".hermes.md",
    }
    workflow_contract = ".github/workflow-security-contract.yml"
    sync_catalog = ".template-sync/instruction-contracts.yml"
    modules = tuple(module for module in FULL_TEMPLATE_MODULES if module not in excluded)
    target = materialize_module_fixture(tmp_path, modules, authorize_protected_files=True)
    profile = target / ".github/instruction-profile.yml"
    if mode is not None:
        result = run(target)
        assert result.returncode == 0, result.stdout + result.stderr
        assert yaml.safe_load(profile.read_bytes())["mode"] == mode
    else:
        assert not profile.exists()
    assert (target / sync_catalog).is_file() == ("template-sync-support" in modules)
    has_workflow_contract = "github-actions" in modules
    assert (target / workflow_contract).is_file() == has_workflow_contract

    canonical = protected_file_section(
        (target / ".github/copilot-instructions.md").read_text(encoding="utf-8")
    )
    protected_list = canonical.split("Agents **MUST NOT**", 1)[0]
    required = {
        path
        for line in protected_list.splitlines()
        if line.startswith("- ")
        for path in re.findall(r"`([^`]+)`", line)
    }
    standalone_paths = {
        ".github/instruction-profile.yml",
        ".github/instruction-contracts.yml",
    }
    schema_paths = {
        "schemas/instruction-contracts.schema.json",
        "schemas/instruction-profile.schema.json",
    }
    assert (standalone_paths <= required) == (mode is not None)
    decision_paths = {
        ".github/decision-making-process.md",
        ".github/decision-making-stakeholders.md",
    }
    assert decision_paths <= set(re.findall(r"`([^`]+)`", protected_list))
    required.update(decision_paths)
    assert all((target / path).is_file() for path in decision_paths)
    assert sync_catalog in required
    assert (workflow_contract in required) == has_workflow_contract
    has_sync = "template-sync-support" in modules
    if not has_sync:
        required.discard(sync_catalog)
    for schema in schema_paths:
        assert (target / schema).is_file() == (mode is not None or has_sync)
        if mode is not None or has_sync:
            required.add(schema)
    conditional = standalone_paths | schema_paths | {sync_catalog, workflow_contract}
    excluded_paths = conditional - required

    for module, relative in platform_paths.items():
        platform = target / relative
        assert platform.is_file() == (module in modules)
        if not platform.is_file():
            continue
        check_retained_protection(target, relative, required, excluded_paths)
        missing = ".github/copilot-instructions.md"
        if mode is not None:
            missing = ".github/instruction-profile.yml"
        if has_workflow_contract:
            missing = workflow_contract
        check_missing_protected_path(target, relative, required, excluded_paths, missing)
        for decision_path in sorted(decision_paths):
            check_missing_protected_path(target, relative, required, excluded_paths, decision_path)
        if module == "agent-cursor" and "template-sync-support" in modules:
            check_missing_protected_path(target, relative, required, excluded_paths, sync_catalog)
    if has_workflow_contract:
        workflow = subprocess.run(
            [
                sys.executable,
                str(target / ".github/scripts/validate_workflow_security.py"),
                "--repo-root",
                str(target),
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert workflow.returncode == 0, workflow.stdout + workflow.stderr


@pytest.mark.parametrize("decision", ["TAKE", "SKIP"])
def test_policy_only_roster_normalizes_selected_root(tmp_path: Path, decision: str) -> None:
    """The policy-only roster preflight accepts a trusted caller path alias."""
    stage = tmp_path / "stage"
    target = tmp_path / "target"
    stage.mkdir()
    target.mkdir()
    (tmp_path / "unused").mkdir()
    roster = ".github/decision-making-stakeholders.md"
    selected = stage if decision == "TAKE" else target
    write(selected, roster, (ROOT / roster).read_text(encoding="utf-8"))
    alias = tmp_path / "unused" / ".." / selected.name
    before = {root: snapshot_enforcement_target(root) for root in (stage, target)}
    marker = {
        "template_sync": {
            "included_modules": ["baseline", "agent-instructions"],
            "protected_file_decisions": [{"path": roster, "decision": decision}],
        }
    }

    result = run_migration_schema_control(
        alias if decision == "TAKE" else stage,
        alias if decision == "SKIP" else target,
        marker_document=marker,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert {root: snapshot_enforcement_target(root) for root in (stage, target)} == before


def test_policy_only_materialization_does_not_require_profile(tmp_path: Path) -> None:
    """Optional enforcement remains optional in the actual materializer."""
    marker = enforcement_adoption_decisions({"baseline", "agent-instructions", "agent-codex"})
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    result = run_enforcement_adoption(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (tmp_path / ".github/instruction-profile.yml").exists()
    assert not (tmp_path / ".github/scripts/validate_instruction_profile.py").exists()


@pytest.mark.parametrize(
    ("omitted", "case"),
    [
        ("inputs", "catalog"),
        ("inputs", "entrypoint"),
        ("applicability", "mode"),
        ("applicability", "modules"),
    ],
)
def test_actual_adoption_preflights_detect_independent_guard_removal(
    tmp_path: Path, omitted: str, case: str
) -> None:
    """Fixed failure oracles catch removed guards, including silent coverage loss."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    relative = {
        "catalog": ".github/instruction-contracts.yml",
        "entrypoint": ".github/scripts/validate_instruction_profile.py",
        "mode": ".github/instruction-profile.yml",
        "modules": ".github/instruction-profile.yml",
    }[case]
    marker = enforcement_adoption_decisions(modules, skipped_path=relative)
    if case == "mode":
        local: dict[str, Any] = {"version": 1, "mode": "marker", "context": "downstream"}
        write(tmp_path, relative, yaml.safe_dump(local))
    elif case == "modules":
        local = {
            "version": 1,
            "mode": "standalone",
            "modules": sorted(modules - {"agent-codex"}),
            "exceptions": [_constitution_azure_section_exception(modules)],
        }
        write(tmp_path, relative, yaml.safe_dump(local))
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    rejected = run_enforcement_adoption(tmp_path)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    expected_diagnostic = (
        f"Selected enforcement input is missing or not a regular file: {relative}"
        if omitted == "inputs"
        else f"Preserved .github/instruction-profile.yml {case} conflicts"
    )
    assert expected_diagnostic in rejected.stderr
    mutant = run_enforcement_adoption(tmp_path, omit_check=omitted)
    if case != "entrypoint":
        # New independent backstops still reject; the removed early guard loses
        # its exact diagnostic, rather than creating a native false success.
        assert mutant.returncode == 1, mutant.stdout + mutant.stderr
        assert expected_diagnostic not in mutant.stderr
        backstop_diagnostic = {
            "catalog": "ERROR: Unable to read .github/instruction-contracts.yml: FileNotFoundError:",
            "mode": "ERROR: Selected preserved instruction profile mode conflicts with standalone migration.",
            "modules": (
                "ERROR: Retained instruction catalog conflicts with selected content: AGENTS.md: "
                "stale:agents-azure-devops-pr-review-protocol:heading:## Azure DevOps PR Review Protocol."
            ),
        }[case]
        assert backstop_diagnostic in mutant.stderr
        assert "Traceback" not in mutant.stderr
        assert snapshot_enforcement_target(tmp_path) == before
        with pytest.raises(AssertionError):
            assert expected_diagnostic in mutant.stderr
        return
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1
    with pytest.raises(AssertionError):
        assert snapshot_enforcement_target(tmp_path) == before
    if case == "entrypoint":
        assert not (tmp_path / relative).exists()
    else:
        validated = run(tmp_path)
        expected = 0 if case == "modules" else 2 if case == "mode" else 1
        assert validated.returncode == expected, validated.stdout + validated.stderr


def run_schema_reference_control(
    root: Path, *, unsafe_default: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run the deployed CLI behind a public retrieval stub, never an external server."""
    program = (
        "import io, json, runpy, sys, urllib.request\n"
        "calls = []\n"
        "def retrieve(request, *args, **kwargs):\n"
        "    calls.append(request.full_url)\n"
        "    return io.BytesIO(b'{}')\n"
        "urllib.request.urlopen = retrieve\n"
        "sys.dont_write_bytecode = True\n"
        f"if {unsafe_default!r}:\n"
        "    import jsonschema\n"
        "    from referencing import Registry, Resource\n"
        "    from referencing.jsonschema import DRAFT202012\n"
        "    original_validator = jsonschema.Draft202012Validator\n"
        "    def retrieve_schema(uri):\n"
        "        with urllib.request.urlopen(urllib.request.Request(uri)) as response:\n"
        "            return Resource(contents=json.load(response), specification=DRAFT202012)\n"
        "    def dependency_default(schema, *args, **kwargs):\n"
        "        if 'registry' not in kwargs:\n"
        "            kwargs['registry'] = Registry(retrieve=retrieve_schema)\n"
        "        return original_validator(schema, *args, **kwargs)\n"
        "    dependency_default.check_schema = original_validator.check_schema\n"
        "    jsonschema.Draft202012Validator = dependency_default\n"
        "root = sys.argv[1]\n"
        "sys.path.insert(0, root + '/.github/scripts')\n"
        "sys.argv = [root + '/.github/scripts/validate_instruction_profile.py', '--repo-root', root]\n"
        "try:\n"
        "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
        "finally:\n"
        "    print('REFERENCE_RETRIEVALS=' + json.dumps(calls))\n"
    )
    return subprocess.run(
        [sys.executable, "-c", program, str(root)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("slot", ["profile", "contracts"])
@pytest.mark.parametrize("keyword", ["$ref", "$dynamicRef"])
@pytest.mark.parametrize(
    "reference", ["https://schema.invalid/private", "file:///private.json", "other.json"]
)
def test_instruction_schema_external_references_fail_without_retrieval(
    tmp_path: Path, slot: str, keyword: str, reference: str
) -> None:
    """Both standalone schema ingresses reject HTTP, file and relative references."""
    profile(tmp_path, ["agent-instructions", "instruction-enforcement", "github-actions"])
    path = tmp_path / f"schemas/instruction-{slot}.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["allOf"] = [{keyword: reference}]
    write(tmp_path, path.relative_to(tmp_path).as_posix(), json.dumps(schema))
    result = run_schema_reference_control(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Only local instruction schema references are supported." in result.stderr
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout
    assert "Traceback" not in result.stderr
    assert reference not in result.stderr
    assert not (tmp_path / ".template-sync").exists()
    assert not (tmp_path / ".pre-commit-config.yaml").exists()
    assert not (tmp_path / "pyproject.toml").exists()


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("fragment", 0),
        ("anchor", 0),
        ("dynamic-anchor", 0),
        ("annotations", 0),
        ("boolean", 0),
        ("missing-fragment", 1),
        ("invalid-reference-type", 1),
        ("indirect-external", 1),
        ("unused-external", 1),
    ],
)
def test_instruction_schema_reference_boundaries(tmp_path: Path, case: str, expected: int) -> None:
    """Preserve local reuse and annotation data while rejecting unresolved schemas."""
    profile(tmp_path)
    path = tmp_path / "schemas/instruction-profile.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    if case == "fragment":
        schema["$defs"]["local"] = {"type": "object"}
        schema["allOf"] = [{"$ref": "#/$defs/local"}]
    elif case in {"anchor", "dynamic-anchor"}:
        anchor = "$dynamicAnchor" if case == "dynamic-anchor" else "$anchor"
        schema["$defs"]["local"] = {anchor: "local", "type": "object"}
        schema["allOf"] = [{"$dynamicRef" if case == "dynamic-anchor" else "$ref": "#local"}]
    elif case == "annotations":
        schema["examples"] = [{"$ref": 7, "$dynamicRef": "https://schema.invalid/data"}]
        schema["default"] = {"$ref": "file:///annotation.json"}
    elif case == "boolean":
        schema["allOf"] = [True]
    elif case == "missing-fragment":
        schema["allOf"] = [{"$ref": "#/$defs/missing"}]
    elif case == "invalid-reference-type":
        schema["allOf"] = [{"$ref": 7}]
    elif case == "indirect-external":
        schema["examples"] = [{"$ref": "https://schema.invalid/indirect"}]
        schema["allOf"] = [{"$ref": "#/examples/0"}]
    else:
        schema["$defs"]["unused"] = {"$ref": "https://schema.invalid/unused"}
    write(tmp_path, path.relative_to(tmp_path).as_posix(), json.dumps(schema))
    result = run_schema_reference_control(tmp_path)
    assert result.returncode == expected, result.stdout + result.stderr
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout
    assert "Traceback" not in result.stderr
    if case in {"missing-fragment", "indirect-external"}:
        assert "Unable to resolve an instruction validation schema reference." in result.stderr
    elif case == "invalid-reference-type":
        assert "Invalid instruction validation schema." in result.stderr


@pytest.mark.parametrize("guard", ["preflight", "registry"])
def test_instruction_schema_reference_guards_have_independent_native_oracles(
    tmp_path: Path, guard: str
) -> None:
    """Removing either guard causes a fixed rejected deployment to pass natively."""
    profile(tmp_path)
    path = tmp_path / "schemas/instruction-profile.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    if guard == "preflight":
        schema["$defs"]["unused"] = {"$ref": "https://schema.invalid/unused"}
    else:
        schema["examples"] = [{"$ref": "https://schema.invalid/indirect"}]
        schema["allOf"] = [{"$ref": "#/examples/0"}]
    write(tmp_path, path.relative_to(tmp_path).as_posix(), json.dumps(schema))
    rejected = run_schema_reference_control(tmp_path, unsafe_default=guard == "registry")
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "REFERENCE_RETRIEVALS=[]" in rejected.stdout
    source_path = tmp_path / ".github/scripts/instruction_contract_support.py"
    source = source_path.read_text(encoding="utf-8")
    anchor = (
        "        validate_local_schema_references(schema, referencing_schema.DRAFT202012)\n"
        if guard == "preflight"
        else ", registry=referencing_module.Registry()"
    )
    assert source.count(anchor) == 1
    source_path.write_text(source.replace(anchor, ""), encoding="utf-8")
    mutant = run_schema_reference_control(tmp_path, unsafe_default=guard == "registry")
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    assert "Traceback" not in mutant.stderr
    expected_calls = "[]" if guard == "preflight" else '["https://schema.invalid/indirect"]'
    assert "REFERENCE_RETRIEVALS=" + expected_calls in mutant.stdout


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("known", [False, True])
def test_instruction_schema_reference_scan_preserves_dialect_semantics(
    tmp_path: Path, nested: bool, known: bool
) -> None:
    """Root remains explicit 2020-12; nested known dialects retain existing evolution."""
    profile(tmp_path)
    path = tmp_path / "schemas/instruction-profile.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    dialect = (
        "http://json-schema.org/draft-07/schema#" if known else "https://schema.invalid/dialect"
    )
    declaration = {"$schema": dialect, "dependentRequired": {"mode": ["privateMissing"]}}
    if nested:
        schema["allOf"] = [declaration]
    else:
        schema.update(declaration)
    write(tmp_path, path.relative_to(tmp_path).as_posix(), json.dumps(schema))
    result = run_schema_reference_control(tmp_path)
    assert result.returncode == (0 if nested and known else 1), result.stdout + result.stderr
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout
    assert "Traceback" not in result.stderr


def run_catalog_selection_adoption(
    target: Path, *, control: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Exercise the public CLI with independent child-only guard and input controls."""
    program = (
        "import sys, yaml\n"
        f"sys.path.insert(0, {str(ROOT / '.template-sync/scripts')!r})\n"
        "import instruction_profile_migration as migration\n"
        "source = migration.Path(migration.__file__).read_text(encoding='utf-8')\n"
    )
    mutations = {
        "claude-state": (
            "        validate_selected_non_exceptable_findings(staging_root, target_root, marker, reports)\n",
            "",
        ),
        "claude-selection": (
            "if item.path not in removed and selected_root(item.path) == content_root",
            "if item.path not in removed",
        ),
        "catalog": (
            (
                "        catalog_root, _ = selected_content_root(\n"
                '            ".github/instruction-contracts.yml", staging_root, target_root, marker\n'
                "        )\n"
            ),
            "        catalog_root = staging_root\n",
        ),
        "preflight": (
            (
                "            validate_retained_catalog_selection(\n"
                "                staging_root, target_root, marker, document, reports, path_applicability\n"
                "            )\n"
            ),
            "            pass\n",
        ),
        "waiver": (
            (
                "                declaration_applies(\n"
                "                    waiver, contracts, section_obligations, modules, reference_obligations\n"
            ),
            (
                "                taken and declaration_applies(\n"
                "                    waiver, contracts, section_obligations, modules, reference_obligations\n"
            ),
        ),
        "mode": (
            (
                '    if effective_profile["mode"] != "standalone":\n'
                "        raise TemplateSyncMaterializationError(\n"
                '            "Selected preserved instruction profile mode conflicts with standalone migration. "\n'
                '            "Review the profile or supply an explicit protected selection."\n'
                "        )\n"
            ),
            "",
        ),
        "skipped-profile": (
            (
                " or any(\n"
                '            item["path"] == PROFILE_PATH and item["decision"] == "SKIP"\n'
                '            for item in marker.get("protected_file_decisions", [])\n'
                "        )"
            ),
            "",
        ),
        "removal-scope": (
            (
                "            if not path_applicability.get(path, False):\n"
                "                continue\n"
            ),
            "",
        ),
        "removal-presence": (
            (
                "            if removal_target.exists() or removal_target.is_symlink():\n"
                "                raise TemplateSyncMaterializationError(\n"
                '                    f"Selected protected removal is not complete: {path}. "\n'
                '                    "Complete the reviewed local removal before standalone migration."\n'
                "                )\n"
            ),
            "",
        ),
        "removal": (
            (
                "        removed_paths = {\n"
                '            item["path"]\n'
                '            for item in marker.get("protected_file_decisions", [])\n'
                '            if item["decision"] == "REMOVE-LOCAL"\n'
                "        }\n"
            ),
            "        removed_paths: set[str] = set()\n",
        ),
        "diagnostic": (
            "        raise TemplateSyncMaterializationError(str(error)) from error\n",
            "        raise\n",
        ),
    }
    if control in mutations:
        original, replacement = mutations[control]
        program += (
            f"assert source.count({original!r}) == 1\n"
            f"source = source.replace({original!r}, {replacement!r})\n"
        )
    program += (
        "exec(compile(source, migration.__file__, 'exec'), migration.__dict__)\n"
        "import materialize_downstream_adoption as materializer\n"
    )
    if control in {"semantic", "diagnostic"}:
        program += (
            "original_writer = materializer.write_staged_candidate\n"
            "def prepared(**kwargs):\n"
            "    result = original_writer(**kwargs)\n"
            "    path = kwargs['staging_root'] / '.github/instruction-contracts.yml'\n"
            "    catalog = yaml.safe_load(path.read_text(encoding='utf-8'))\n"
            "    contract = next(c for c in catalog['instruction_contracts'] if c['path'] == 'AGENTS.md')\n"
            "    extra = dict(contract['required_sections'][0])\n"
            "    extra['required_paragraphs'] = ['Distinct schema-valid paragraph']\n"
            "    contract['required_sections'].append(extra)\n"
            "    path.write_text(yaml.safe_dump(catalog), encoding='utf-8')\n"
            "    return result\n"
            "materializer.write_staged_candidate = prepared\n"
        )
    program += (
        f"raise SystemExit(materializer.main(['--template-root', {str(ROOT)!r}, "
        f"'--target-root', {str(target)!r}, '--decisions-file', 'decisions.yml']))\n"
    )
    return subprocess.run(
        [sys.executable, "-B", "-c", program],
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )


@pytest.mark.parametrize("case", ["incompatible", "compatible", "waived", "take", "skip-profile"])
def test_selected_local_catalog_controls_native_adoption(tmp_path: Path, case: str) -> None:
    """The installed catalog and effective profile control actual selected guide bytes."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    marker = enforcement_adoption_decisions(
        modules, skipped_path=None if case == "take" else ".github/instruction-contracts.yml"
    )
    catalog = yaml.safe_load(
        (ROOT / ".github/instruction-contracts.yml").read_text(encoding="utf-8")
    )
    contract = next(
        item for item in catalog["instruction_contracts"] if item["path"] == "AGENTS.md"
    )
    anchor = (
        "Canonical Instructions" if case == "compatible" else "Local reviewed clause is absent."
    )
    contract.setdefault("required_phrases", []).append(anchor)
    catalog_text = yaml.safe_dump(catalog)
    write(tmp_path, ".github/instruction-contracts.yml", catalog_text)
    if case in {"waived", "skip-profile"}:
        marker["template_sync"]["instruction_contract_waivers"] = [
            {
                "path": "AGENTS.md",
                "anchor": anchor,
                "reason": "Fixture owner reviewed local catalog requirement",
                "authorization_basis": "Explicit private fixture declaration",
            }
        ]
    if case == "skip-profile":
        for decision in marker["template_sync"]["protected_file_decisions"]:
            if decision["path"] == ".github/instruction-profile.yml":
                decision["decision"] = "SKIP"
        write(
            tmp_path,
            ".github/instruction-profile.yml",
            yaml.safe_dump(
                {
                    "version": 1,
                    "mode": "standalone",
                    "modules": sorted(modules),
                    "exceptions": [_constitution_azure_section_exception(modules)],
                }
            ),
        )
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    adopted = run_catalog_selection_adoption(tmp_path)
    if case in {"incompatible", "skip-profile"}:
        assert adopted.returncode == 1, adopted.stdout + adopted.stderr
        assert "Retained instruction catalog conflicts with selected content" in adopted.stderr
        assert anchor in adopted.stderr
        assert snapshot_enforcement_target(tmp_path) == before
        return
    assert adopted.returncode == 0, adopted.stdout + adopted.stderr
    checked = run(tmp_path)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert not (tmp_path / ".template-sync").exists()
    if case != "take":
        assert (tmp_path / ".github/instruction-contracts.yml").read_text(
            encoding="utf-8"
        ) == catalog_text
    profile_bytes = (tmp_path / ".github/instruction-profile.yml").read_bytes()
    repeated = run_catalog_selection_adoption(tmp_path)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert (tmp_path / ".github/instruction-profile.yml").read_bytes() == profile_bytes


@pytest.mark.parametrize("guard", ["catalog", "preflight"])
def test_retained_catalog_guards_have_independent_native_oracles(
    tmp_path: Path, guard: str
) -> None:
    """Removing either guard restores adoption success with a failing installed hook."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    marker = enforcement_adoption_decisions(
        modules, skipped_path=".github/instruction-contracts.yml"
    )
    catalog = yaml.safe_load(
        (ROOT / ".github/instruction-contracts.yml").read_text(encoding="utf-8")
    )
    contract = next(
        item for item in catalog["instruction_contracts"] if item["path"] == "AGENTS.md"
    )
    contract.setdefault("required_phrases", []).append("Fixed unwaived local obligation.")
    write(tmp_path, ".github/instruction-contracts.yml", yaml.safe_dump(catalog))
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    rejected = run_catalog_selection_adoption(tmp_path)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "Retained instruction catalog conflicts" in rejected.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    mutant = run_catalog_selection_adoption(tmp_path, control=guard)
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    assert snapshot_enforcement_target(tmp_path) != before
    invalid = run(tmp_path)
    assert invalid.returncode == 1, invalid.stdout + invalid.stderr
    assert "Fixed unwaived local obligation." in invalid.stdout
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1


@pytest.mark.parametrize("active", [False, True])
def test_direct_skip_waivers_follow_current_selected_failures(tmp_path: Path, active: bool) -> None:
    """Satisfied SKIP waivers reject; exact missing clauses remain valid declarations."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    document = profile(stage)
    profile(target)
    if active:
        write(target, "AGENTS.md", "Agents MUST preserve authority.\n")
    marker = {
        "template_sync": {
            "included_modules": document["modules"],
            "protected_file_decisions": [
                {
                    "path": path,
                    "decision": decision,
                    "adoption_mode": "minimal-preservation",
                    "authorization_basis": "Fixture owner",
                    "authorized_scope": path,
                    "reason": "Reviewed selected input",
                }
                for path, decision in (
                    ("AGENTS.md", "SKIP"),
                    (".github/instruction-contracts.yml", "TAKE"),
                    (".github/instruction-profile.yml", "TAKE"),
                )
            ],
            "instruction_contract_waivers": [
                {
                    "path": "AGENTS.md",
                    "anchor": "Agents MUST validate.",
                    "reason": "Reviewed exact selected clause",
                    "authorization_basis": "Fixture owner",
                }
            ],
        }
    }
    before = (stage / ".github/instruction-profile.yml").read_bytes()
    result = run_migration_schema_control(stage, target, marker_document=marker)
    if not active:
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Instruction waiver conflicts with selected preserved content" in result.stderr
        assert (stage / ".github/instruction-profile.yml").read_bytes() == before
        return
    assert result.returncode == 0, result.stdout + result.stderr
    write(stage, "AGENTS.md", (target / "AGENTS.md").read_text(encoding="utf-8"))
    checked = run(stage)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert not (stage / ".template-sync").exists()


def test_direct_skip_waiver_guard_catches_native_false_success(tmp_path: Path) -> None:
    """A satisfied known paragraph cannot become an active standalone exception."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    marker = enforcement_adoption_decisions(modules)
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    initial = run_enforcement_adoption(tmp_path)
    assert initial.returncode == 0, initial.stdout + initial.stderr
    for decision in marker["template_sync"]["protected_file_decisions"]:
        if decision["path"] == "AGENTS.md":
            decision["decision"] = "SKIP"
    marker["template_sync"]["instruction_contract_waivers"] = [
        {
            "path": "AGENTS.md",
            "anchor": "section:## Execution:paragraph:2eea7e4977d47083984c652d3bfcbccce8d48317ca6c14354736ec3c672e9894",
            "reason": "Reviewed fixed paragraph",
            "authorization_basis": "Fixture owner",
        }
    ]
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    rejected = run_catalog_selection_adoption(tmp_path)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "Instruction waiver conflicts with selected preserved content" in rejected.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    mutant = run_catalog_selection_adoption(tmp_path, control="waiver")
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    invalid = run(tmp_path)
    assert invalid.returncode == 1, invalid.stdout + invalid.stderr
    assert "Exception does not match a current failure and exact content" in invalid.stderr
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1


def test_migration_core_errors_preserve_native_diagnostic_boundary(tmp_path: Path) -> None:
    """Semantic core failures remain nonzero without leaking an uncaught traceback."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    write(tmp_path, "decisions.yml", yaml.safe_dump(enforcement_adoption_decisions(modules)))
    before = snapshot_enforcement_target(tmp_path)
    rejected = run_catalog_selection_adoption(tmp_path, control="semantic")
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "ERROR: Duplicate required section: ## Execution" in rejected.stderr
    assert "Traceback" not in rejected.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    mutant = run_catalog_selection_adoption(tmp_path, control="diagnostic")
    assert mutant.returncode == 1, mutant.stdout + mutant.stderr
    assert "Duplicate required section: ## Execution" in mutant.stderr
    assert "Traceback" in mutant.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    with pytest.raises(AssertionError):
        assert "Traceback" not in mutant.stderr


def test_unresolved_preserved_marker_profile_fails_without_traceback(tmp_path: Path) -> None:
    """An unresolved marker profile cannot be treated as an authorized standalone candidate."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    marker = enforcement_adoption_decisions(
        modules, skipped_path=".github/instruction-contracts.yml"
    )
    marker["template_sync"]["protected_file_decisions"] = [
        item
        for item in marker["template_sync"]["protected_file_decisions"]
        if item["path"] != ".github/instruction-profile.yml"
    ]
    write(
        tmp_path,
        ".github/instruction-contracts.yml",
        (ROOT / ".github/instruction-contracts.yml").read_text(encoding="utf-8"),
    )
    write(
        tmp_path,
        ".github/instruction-profile.yml",
        yaml.safe_dump(
            {
                "version": 1,
                "mode": "marker",
                "context": "downstream",
            }
        ),
    )
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    rejected = run_catalog_selection_adoption(tmp_path)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "ERROR: Selected preserved instruction profile mode conflicts" in rejected.stderr
    assert "Traceback" not in rejected.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    mutant = run_catalog_selection_adoption(tmp_path, control="mode")
    assert mutant.returncode == 1, mutant.stdout + mutant.stderr
    assert "KeyError: 'exceptions'" in mutant.stderr
    with pytest.raises(AssertionError):
        assert "Traceback" not in mutant.stderr


@pytest.mark.parametrize("existing", [False, True])
def test_selected_removal_preserves_original_absence_declaration(
    tmp_path: Path, existing: bool
) -> None:
    """Authorized final absence preserves the original declaration without renewing a hash."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    marker = enforcement_adoption_decisions(
        modules, skipped_path=".github/instruction-contracts.yml"
    )
    for item in marker["template_sync"]["protected_file_decisions"]:
        if item["path"] == "AGENTS.md":
            item["decision"] = "REMOVE-LOCAL"
    declaration = {
        "path": "AGENTS.md",
        "anchor": "file:absent",
        "content_sha256": "absent",
        "reason": "Original absence rationale",
        "authorization_basis": "Original fixture owner",
    }
    write(
        tmp_path,
        ".github/instruction-profile.yml",
        yaml.safe_dump(
            {
                "version": 1,
                "mode": "standalone",
                "modules": sorted(modules),
                "exceptions": [declaration],
            }
        ),
    )
    catalog_path = ".github/instruction-contracts.yml"
    upstream_catalog = yaml.safe_load((ROOT / catalog_path).read_text(encoding="utf-8"))
    roster_record = next(
        record
        for record in upstream_catalog["instruction_contracts"]
        if record["path"] == ".github/decision-making-stakeholders.md"
    )
    write(
        tmp_path,
        catalog_path,
        yaml.safe_dump(
            {
                "instruction_contracts": [
                    {
                        "path": "AGENTS.md",
                        "requires_modules": ["agent-instructions", "agent-codex"],
                        "required_phrases": ["Reviewed absence fixture."],
                    },
                    roster_record,
                ],
            }
        ),
    )
    if existing:
        write(tmp_path, "AGENTS.md", "Content selected for explicit removal.\n")
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    if existing:
        rejected = run_catalog_selection_adoption(tmp_path)
        assert rejected.returncode == 1, rejected.stdout + rejected.stderr
        assert "Selected protected removal is not complete: AGENTS.md" in rejected.stderr
        assert snapshot_enforcement_target(tmp_path) == before
        mutant = run_catalog_selection_adoption(tmp_path, control="removal-presence")
        assert mutant.returncode == 0, mutant.stdout + mutant.stderr
        assert (tmp_path / "AGENTS.md").read_bytes() == before["AGENTS.md"]
        invalid = run(tmp_path)
        assert invalid.returncode == 1, invalid.stdout + invalid.stderr
        assert "Exception does not match a current failure and exact content" in invalid.stderr
        with pytest.raises(AssertionError):
            assert mutant.returncode == 1
        return
    mutant = run_catalog_selection_adoption(tmp_path, control="removal")
    assert mutant.returncode == 1, mutant.stdout + mutant.stderr
    assert "Existing standalone exception conflicts" in mutant.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    adopted = run_catalog_selection_adoption(tmp_path)
    assert adopted.returncode == 0, adopted.stdout + adopted.stderr
    assert not (tmp_path / "AGENTS.md").exists()
    generated = yaml.safe_load(
        (tmp_path / ".github/instruction-profile.yml").read_text(encoding="utf-8")
    )
    assert generated["exceptions"] == [declaration]
    checked = run(tmp_path)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert not (tmp_path / ".template-sync").exists()
    repeated = run_catalog_selection_adoption(tmp_path)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert yaml.safe_load(
        (tmp_path / ".github/instruction-profile.yml").read_text(encoding="utf-8")
    )["exceptions"] == [declaration]


@pytest.mark.parametrize("declaration_kind", ["wrong-absence-digest", "nonabsence"])
def test_selected_removal_does_not_renew_invalid_declarations(
    tmp_path: Path, declaration_kind: str
) -> None:
    """Removal does not make invalid hashes or old content-specific anchors valid."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    profile(stage)
    document = profile(target)
    write(target, "AGENTS.md", "Agents MUST preserve authority.\n")
    declaration = {
        "path": "AGENTS.md",
        "anchor": "file:absent",
        "content_sha256": "0" * 64,
        "reason": "Unchanged reviewed record",
        "authorization_basis": "Fixture owner",
    }
    if declaration_kind == "nonabsence":
        declaration["anchor"] = "Agents MUST validate."
        declaration["content_sha256"] = hashlib.sha256(
            (target / "AGENTS.md").read_bytes()
        ).hexdigest()
    document["exceptions"] = [declaration]
    write(target, ".github/instruction-profile.yml", yaml.safe_dump(document))
    marker = {
        "template_sync": {
            "included_modules": document["modules"],
            "protected_file_decisions": [
                {"path": "AGENTS.md", "decision": "REMOVE-LOCAL"},
            ],
        }
    }
    # The owner has completed removal; old content-specific authority remains invalid.
    (target / "AGENTS.md").unlink()
    before = (stage / ".github/instruction-profile.yml").read_bytes()
    rejected = run_migration_schema_control(stage, target, marker_document=marker)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "Existing standalone exception conflicts" in rejected.stderr
    assert (stage / ".github/instruction-profile.yml").read_bytes() == before
    assert not (target / "AGENTS.md").exists()


@pytest.mark.parametrize("stale", [False, True])
def test_skipped_profile_with_taken_catalog_uses_effective_exceptions(
    tmp_path: Path, stale: bool
) -> None:
    """A discarded generated profile cannot retire the retained profile's exception."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement"}
    marker = enforcement_adoption_decisions(modules, skipped_path=".github/instruction-profile.yml")
    # No agent-codex means the new catalog excludes AGENTS; its prior exception is stale.
    exceptions = [_constitution_azure_section_exception(modules)]
    if stale:
        exceptions.append(
            {
                "path": "AGENTS.md",
                "anchor": "file:absent",
                "content_sha256": "absent",
                "reason": "Earlier catalog clause",
                "authorization_basis": "Fixture owner",
            }
        )
    write(
        tmp_path,
        ".github/instruction-profile.yml",
        yaml.safe_dump(
            {
                "version": 1,
                "mode": "standalone",
                "modules": sorted(modules),
                "exceptions": exceptions,
            }
        ),
    )
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    result = run_catalog_selection_adoption(tmp_path)
    if not stale:
        assert result.returncode == 0, result.stdout + result.stderr
        validated = run(tmp_path)
        assert validated.returncode == 0, validated.stdout + validated.stderr
        return
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Retained instruction catalog conflicts with selected profile exception" in result.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    mutant = run_catalog_selection_adoption(tmp_path, control="skipped-profile")
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    invalid = run(tmp_path)
    assert invalid.returncode == 1, invalid.stdout + invalid.stderr
    assert "Exception does not match a current failure and exact content" in invalid.stderr
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1


@pytest.mark.parametrize("explicit", ["SKIP", "REMOVE-LOCAL", "TAKE"])
def test_candidate_installation_fixture_preserves_explicit_decisions(explicit: str) -> None:
    """Synthetic defaults never override an explicit profile or catalog selection."""
    marker = {
        "template_sync": {
            "included_modules": ["baseline"],
            "protected_file_decisions": [
                {"path": path, "decision": explicit, "reason": "Exact original record"}
                for path in (
                    ".github/instruction-profile.yml",
                    ".github/instruction-contracts.yml",
                    "AGENTS.md",
                )
            ],
        }
    }
    before = json.dumps(marker)
    selected = candidate_installation_marker(marker)
    assert selected == marker
    assert selected is not marker
    assert json.dumps(marker) == before


@pytest.mark.parametrize(
    "path",
    [
        ".github/instructions/local-owner-note.md",
        ".github/instructions/yaml.instructions.md",
    ],
)
def test_unrelated_or_inactive_removal_keeps_existing_reconciliation(
    tmp_path: Path, path: str
) -> None:
    """Only applicable enforcement absence requires completed local removal."""
    modules = {"baseline", "agent-instructions", "instruction-enforcement", "agent-codex"}
    marker = enforcement_adoption_decisions(modules)
    decision = {
        "path": path,
        "decision": "REMOVE-LOCAL",
        "authorized_scope": path,
        "authorization_basis": "Fixture owner",
        "reason": "Separate recorded local cleanup",
        "adoption_mode": "minimal-preservation",
    }
    marker["template_sync"]["protected_file_decisions"].append(decision)
    local_text = "Local content outside currently applicable instruction contracts.\n"
    write(tmp_path, path, local_text)
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    mutant = run_catalog_selection_adoption(tmp_path, control="removal-scope")
    assert mutant.returncode == 1, mutant.stdout + mutant.stderr
    assert f"Selected protected removal is not complete: {path}" in mutant.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    with pytest.raises(AssertionError):
        assert mutant.returncode == 0
    adopted = run_catalog_selection_adoption(tmp_path)
    assert adopted.returncode == 0, adopted.stdout + adopted.stderr
    assert (tmp_path / path).read_bytes() == before[path]
    document = yaml.safe_load(
        (tmp_path / ".github/instruction-profile.yml").read_text(encoding="utf-8")
    )
    assert decision in document["source_decisions"]["protected_file_decisions"]
    assert all(item["path"] != path for item in document["exceptions"])
    validated = run(tmp_path)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    assert not (tmp_path / ".template-sync").exists()


def selected_claude_adoption_fixture(target: Path) -> dict[str, Any]:
    """Install valid standalone Claude content before testing a selected local change."""
    modules = {
        "baseline",
        "agent-instructions",
        "instruction-enforcement",
        "agent-claude",
        "azure-devops-collaboration",
    }
    marker = enforcement_adoption_decisions(modules)
    write(target, "decisions.yml", yaml.safe_dump(marker))
    adopted = run_enforcement_adoption(target)
    assert adopted.returncode == 0, adopted.stdout + adopted.stderr
    validated = run(target)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    assert not (target / ".template-sync").exists()
    for decision in marker["template_sync"]["protected_file_decisions"]:
        if decision["path"] == "CLAUDE.md":
            decision["decision"] = "SKIP"
    return marker


@pytest.mark.parametrize("selection", ["take", "catalog-skip", "profile-skip"])
@pytest.mark.parametrize("kind", ["import", "root-memory", "nested-memory"])
def test_selected_claude_state_rejects_before_native_adoption(
    tmp_path: Path, selection: str, kind: str
) -> None:
    """Every standalone output rejects non-exceptable selected content before writes."""
    marker = selected_claude_adoption_fixture(tmp_path)
    if kind == "import":
        path = tmp_path / "CLAUDE.md"
        write(tmp_path, "CLAUDE.md", "@private-policy.md\n\n" + path.read_text(encoding="utf-8"))
        expected = "Active Claude imports:"
    else:
        memory = "sub/CLAUDE.local.md" if kind == "nested-memory" else "CLAUDE.local.md"
        write(tmp_path, memory, "Private fixture instruction.\n")
        for command in (
            ["git", "init", "--quiet"],
            ["git", "-c", "core.hooksPath=NUL", "add", "--force", "--", memory],
        ):
            initialized = subprocess.run(
                command, cwd=tmp_path, capture_output=True, text=True, check=False
            )
            assert initialized.returncode == 0, initialized.stdout + initialized.stderr
        expected = "Tracked Claude local memory:"
    if selection != "take":
        selected_path = (
            ".github/instruction-contracts.yml"
            if selection == "catalog-skip"
            else ".github/instruction-profile.yml"
        )
        for decision in marker["template_sync"]["protected_file_decisions"]:
            if decision["path"] == selected_path:
                decision["decision"] = "SKIP"
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    before = snapshot_enforcement_target(tmp_path)
    rejected = run_catalog_selection_adoption(tmp_path)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "Selected non-exceptable Claude instruction content" in rejected.stderr
    assert "Traceback" not in rejected.stderr
    assert snapshot_enforcement_target(tmp_path) == before
    mutant = run_catalog_selection_adoption(tmp_path, control="claude-state")
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    if selection == "profile-skip":
        assert snapshot_enforcement_target(tmp_path) == before
    else:
        assert snapshot_enforcement_target(tmp_path) != before
    invalid = run(tmp_path)
    assert invalid.returncode == 1, invalid.stdout + invalid.stderr
    assert expected in invalid.stdout
    assert "Missing required anchors:" not in invalid.stdout
    assert "Stale protected-guide sections" not in invalid.stdout
    assert not (tmp_path / ".template-sync").exists()
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1


@pytest.mark.parametrize("kind", ["clean", "discarded", "inline-code", "fenced-code", "untracked"])
def test_selected_claude_state_preserves_valid_native_adoption(tmp_path: Path, kind: str) -> None:
    """Selected clean bytes and literal/untracked examples preserve standalone no-op behavior."""
    marker = selected_claude_adoption_fixture(tmp_path)
    if kind == "untracked":
        write(tmp_path, "CLAUDE.local.md", "Private untracked local instructions.\n")
        initialized = subprocess.run(
            ["git", "init", "--quiet"], cwd=tmp_path, capture_output=True, text=True, check=False
        )
        assert initialized.returncode == 0, initialized.stdout + initialized.stderr
    elif kind != "clean":
        prefix = {
            "discarded": "@private-policy.md\n\n",
            "inline-code": "`@private-policy.md`\n\n",
            "fenced-code": "```text\n@private-policy.md\n```\n\n",
        }[kind]
        path = tmp_path / "CLAUDE.md"
        write(tmp_path, "CLAUDE.md", prefix + path.read_text(encoding="utf-8"))
        if kind == "discarded":
            for decision in marker["template_sync"]["protected_file_decisions"]:
                if decision["path"] == "CLAUDE.md":
                    decision["decision"] = "TAKE"
    write(tmp_path, "decisions.yml", yaml.safe_dump(marker))
    if kind == "discarded":
        before = snapshot_enforcement_target(tmp_path)
        mutant = run_catalog_selection_adoption(tmp_path, control="claude-selection")
        assert mutant.returncode == 1, mutant.stdout + mutant.stderr
        assert "Selected non-exceptable Claude instruction content" in mutant.stderr
        assert snapshot_enforcement_target(tmp_path) == before
        with pytest.raises(AssertionError):
            assert mutant.returncode == 0
    adopted = run_catalog_selection_adoption(tmp_path)
    assert adopted.returncode == 0, adopted.stdout + adopted.stderr
    validated = run(tmp_path)
    assert validated.returncode == 0, validated.stdout + validated.stderr
    assert not (tmp_path / ".template-sync").exists()
    profile_bytes = (tmp_path / ".github/instruction-profile.yml").read_bytes()
    repeated = run_catalog_selection_adoption(tmp_path)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert (tmp_path / ".github/instruction-profile.yml").read_bytes() == profile_bytes
    repeated_validation = run(tmp_path)
    assert repeated_validation.returncode == 0, (
        repeated_validation.stdout + repeated_validation.stderr
    )


@pytest.mark.parametrize("selected", [False, True])
def test_staged_claude_import_respects_catalog_module_selection(
    tmp_path: Path, selected: bool
) -> None:
    """The staged-content check reuses applicable core reports, including excluded contracts."""
    stage, target = tmp_path / "stage", tmp_path / "target"
    modules = ["baseline", "agent-instructions", "instruction-enforcement"]
    if selected:
        modules.append("agent-claude")
    for root in (stage, target):
        profile(root, modules)
        write(
            root,
            ".github/instruction-contracts.yml",
            yaml.safe_dump(
                {
                    "instruction_contracts": [
                        {
                            "path": "CLAUDE.md",
                            "requires_modules": ["agent-instructions", "agent-claude"],
                            "required_phrases": ["Retained Claude rule."],
                        }
                    ]
                }
            ),
        )
        write(root, "CLAUDE.md", "Retained Claude rule.\n")
    write(stage, "CLAUDE.md", "@private-policy.md\n\nRetained Claude rule.\n")
    marker = candidate_installation_marker(
        {
            "template_sync": {
                "included_modules": modules,
                "protected_file_decisions": [
                    {
                        "path": "CLAUDE.md",
                        "decision": "TAKE",
                        "adoption_mode": "minimal-preservation",
                        "authorization_basis": "Fixture owner selects staged instructions",
                        "authorized_scope": "CLAUDE.md",
                        "reason": "Exact candidate selection",
                    }
                ],
            }
        }
    )
    before = (stage / ".github/instruction-profile.yml").read_bytes()
    rendered = run_migration_schema_control(stage, target, marker_document=marker)
    assert rendered.returncode == (1 if selected else 0), rendered.stdout + rendered.stderr
    if selected:
        assert "Selected non-exceptable Claude instruction content" in rendered.stderr
        assert (stage / ".github/instruction-profile.yml").read_bytes() == before
    else:
        valid = run(stage)
        assert valid.returncode == 0, valid.stdout + valid.stderr
