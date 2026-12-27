"""Prove instruction and workflow contracts remain connected to blocking gates."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

from tests import instruction_contract_test_support as fixtures
from tests import test_validate_marker as marker_fixtures
from tests._pytest_compat import pytest

pytestmark = pytest.mark.upstream_template_only
ROOT = Path(__file__).resolve().parents[1]
HOOKS = {
    "validate-instruction-contracts-upstream": [
        "python",
        ".template-sync/scripts/validate_instruction_contracts.py",
        "--mode",
        "upstream-template",
        "--skip-if-marker-present",
    ],
    "validate-instruction-contracts-downstream": [
        "python",
        ".template-sync/scripts/validate_instruction_contracts.py",
        "--mode",
        "downstream",
    ],
    # template-sync: begin github-actions-only
    "validate-workflow-security": ["python", ".github/scripts/validate_workflow_security.py"],
    # template-sync: end github-actions-only
}
REQUIRED_SECTIONS = {
    "### Immutable action pins and release comments",
    "## Agent Instruction Files",
    "## Agent Execution",
    "### Ownership and delegation",
    "### Continuity and recovery",
    "## Shared Review Governance",
    "### Finding inventory and decisions",
    "### Owner decisions and authorization requests",
    "### Selected-action writing rule",
    "### Safe PR-head placement",
    "### Protected authority and deferral",
    "### Review inputs and attribution",
    "### Review recovery decisions",
    "### Polling and continuation",
    "### CI diagnosis and completion",
    "## Host-Specific PR Review Protocols",
    "### Azure DevOps Services with Azure Repos",
}


def read_yaml(relative: str) -> dict[str, Any]:
    """Read structured non-workflow fields used by independent wiring assertions."""
    return cast(dict[str, Any], yaml.safe_load((ROOT / relative).read_text(encoding="utf-8")))


def assert_hook(config: dict[str, Any], key: str) -> dict[str, Any]:
    """Check the actual always-running local entry, including bypass settings."""
    matches = [
        (repo, hook) for repo in config["repos"] for hook in repo["hooks"] if hook["id"] == key
    ]
    assert len(matches) == 1
    repo, hook = matches[0]
    assert repo["repo"] == "local"
    assert shlex.split(hook["entry"]) == HOOKS[key]
    assert hook["language"] == "python"
    assert hook.get("always_run") is True
    assert hook.get("pass_filenames") is False
    for field in ("files", "exclude", "stages", "args", "types", "types_or", "exclude_types"):
        assert field not in hook
    assert "default_stages" not in config
    return cast(dict[str, Any], hook)


def assert_ci(document: dict[str, Any], key: str, azure: bool = False) -> None:
    """Require an unmasked direct invocation from a non-advisory job and step."""
    if azure:
        steps = document["steps"]
    else:
        assert len(document["jobs"]) == 1
        job = next(iter(document["jobs"].values()))
        assert "if" not in job and "continue-on-error" not in job
        steps = job["steps"]
    command = f"pre-commit run {key} --all-files"
    matches = [
        step for step in steps if step.get("displayName" if azure else "name") == f"Run {key}"
    ]
    assert len(matches) == 1
    step = matches[0]
    assert step.get("bash" if azure else "run") == command
    for field in ("if", "condition", "continue-on-error", "continueOnError", "env"):
        assert field not in step


@pytest.mark.parametrize("key", list(HOOKS))
def test_authoritative_local_and_ci_routes(key: str) -> None:
    """Every applicable contract has a blocking pre-commit and Data CI route."""
    assert_hook(read_yaml(".pre-commit-config.yaml"), key)
    assert_ci(read_yaml(".github/workflows/data-ci.yml"), key)
    if key.startswith("validate-instruction-contracts-"):
        assert_ci(read_yaml(".azuredevops/pipelines/data-ci.yml"), key, azure=True)


@pytest.mark.parametrize("key", list(HOOKS))
@pytest.mark.parametrize(
    "mutation", ["delete", "rename", "mode", "always", "manual", "files", "args"]
)
def test_local_hook_bypass_mutations(key: str, mutation: str) -> None:
    """Removal, renaming, and dispatch bypasses are killed by the wiring oracle."""
    config = read_yaml(".pre-commit-config.yaml")
    hook = assert_hook(config, key)
    if mutation == "delete":
        for repo in config["repos"]:
            repo["hooks"] = [item for item in repo["hooks"] if item is not hook]
    elif mutation == "rename":
        hook["id"] += "-disabled"
    elif mutation == "mode":
        hook["entry"] = "python -c pass"
    else:
        changes: dict[str, dict[str, Any]] = {
            "always": {"always_run": False},
            "manual": {"stages": ["manual"]},
            "files": {"files": "^$"},
            "args": {"args": ["--help"]},
        }
        hook.update(changes[mutation])
    with pytest.raises(AssertionError):
        assert_hook(config, key)


@pytest.mark.parametrize("key", list(HOOKS))
@pytest.mark.parametrize("mutation", ["delete", "rename", "advisory", "skip", "mask", "echo"])
@pytest.mark.parametrize("azure", [False, True])
def test_ci_bypass_mutations(key: str, mutation: str, azure: bool) -> None:
    """CI cannot hide a hook's native failure through a conditional or shell suffix."""
    if azure and not key.startswith("validate-instruction-contracts-"):
        return
    doc = read_yaml(
        ".azuredevops/pipelines/data-ci.yml" if azure else ".github/workflows/data-ci.yml"
    )
    steps = doc["steps"] if azure else next(iter(doc["jobs"].values()))["steps"]
    name = "displayName" if azure else "name"
    command = "bash" if azure else "run"
    step = next(item for item in steps if item.get(name) == f"Run {key}")
    if mutation == "delete":
        steps.remove(step)
    elif mutation == "rename":
        step[command] = step[command].replace(key, key + "-disabled")
    elif mutation == "advisory":
        step["continueOnError" if azure else "continue-on-error"] = True
    elif mutation == "skip":
        step["condition" if azure else "if"] = False
    elif mutation == "mask":
        step[command] += " || true"
    else:
        step[command] = "echo passing"
    with pytest.raises(AssertionError):
        assert_ci(doc, key, azure)


@pytest.mark.parametrize("mode", ["upstream", "downstream"])
def test_configured_instruction_entry_propagates_failure(tmp_path: Path, mode: str) -> None:
    """Execute the configured command, with a real missing-clause defect and native exit."""
    fixtures._write_common_contract_repo(
        tmp_path, fixtures._contracts(required_headings=["## Required"])
    )
    fixtures._write_text(tmp_path, "CLAUDE.md", "# Agent\n")
    if mode == "downstream":
        fixtures._write_yaml(
            tmp_path, ".template-sync/marker.yml", fixtures._marker(["agent-instructions"])
        )
    entry = shlex.split(
        assert_hook(read_yaml(".pre-commit-config.yaml"), f"validate-instruction-contracts-{mode}")[
            "entry"
        ]
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / entry[1]), *entry[2:], "--repo-root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Required" in result.stdout


def assert_governance_inventory(catalog: dict[str, Any]) -> None:
    """An independent semantic inventory prevents deleting the catalog's obligations."""
    canonical = next(
        item
        for item in catalog["instruction_contracts"]
        if item["path"] == ".github/copilot-instructions.md"
    )
    assert REQUIRED_SECTIONS <= {section["heading"] for section in canonical["required_sections"]}
    for contract in catalog["instruction_contracts"]:
        assert "agent-instructions" in contract["requires_modules"]


@pytest.mark.parametrize("heading", sorted(REQUIRED_SECTIONS))
def test_catalog_obligation_removal_is_detected(heading: str) -> None:
    """Catalog edits cannot silently erase a mandatory P1 governance obligation."""
    catalog = read_yaml(".template-sync/instruction-contracts.yml")
    assert_governance_inventory(catalog)
    canonical = next(
        item
        for item in catalog["instruction_contracts"]
        if item["path"] == ".github/copilot-instructions.md"
    )
    canonical["required_sections"] = [
        section for section in canonical["required_sections"] if section["heading"] != heading
    ]
    with pytest.raises(AssertionError):
        assert_governance_inventory(catalog)


@pytest.mark.parametrize("field", ["authorization_basis", "anchor", "path"])
def test_waiver_misuse_fails_real_validator(tmp_path: Path, field: str) -> None:
    """Missing authorization and wrongly scoped waivers cannot hide a required clause."""
    fixtures._write_common_contract_repo(
        tmp_path, fixtures._contracts(required_headings=["## Required"])
    )
    fixtures._write_text(tmp_path, "CLAUDE.md", "# Agent\n")
    waiver = {
        "path": "CLAUDE.md",
        "anchor": "## Required",
        "reason": "Alternative protocol",
        "authorization_basis": "Owner explicitly authorized this fixture.",
    }
    waiver[field] = "" if field == "authorization_basis" else "unrelated"
    fixtures._write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        fixtures._marker(["agent-instructions"], waivers=[waiver]),
    )
    assert fixtures._run_validator(tmp_path, "--mode", "downstream").returncode == 1


def test_module_ownership_mutation_is_detected() -> None:
    """A valid but unrelated module cannot suppress the canonical governance catalog."""
    catalog = read_yaml(".template-sync/instruction-contracts.yml")
    assert_governance_inventory(catalog)
    catalog["instruction_contracts"][0]["requires_modules"] = ["terraform"]
    with pytest.raises(AssertionError):
        assert_governance_inventory(catalog)


@pytest.mark.parametrize("retained", [True, False])
def test_marker_module_mismatch_fails_real_cli(tmp_path: Path, retained: bool) -> None:
    """A retained missing control and an omitted leftover both fail marker validation."""
    marker_fixtures._run_git(tmp_path, "init", "-q")
    marker_fixtures._copy_schemas(tmp_path)
    manifest = marker_fixtures._manifest()
    manifest["template_manifest"]["path_mappings"].append(
        {
            "pattern": ".template-sync/instruction-contracts.yml",
            "requires_all": ["agent-instructions"],
        }
    )
    marker_fixtures._write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    modules = ["baseline", "template-sync-support"] + (["agent-instructions"] if retained else [])
    marker_fixtures._write_marker(tmp_path, modules)
    marker_fixtures._write_text(tmp_path, "README.md")
    marker_fixtures._write_text(tmp_path, ".template-sync/scripts/validate_marker.py")
    if not retained:
        marker_fixtures._write_text(
            tmp_path, ".template-sync/instruction-contracts.yml", "version: 1\n"
        )
    result = marker_fixtures._run_validator(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert ".template-sync/instruction-contracts.yml" in result.stdout


@pytest.mark.parametrize("retained", [False, True])
def test_excluded_parent_contract_does_not_require_missing_guide(
    tmp_path: Path, retained: bool
) -> None:
    """A guide follows its parent module, while retained missing guides still fail."""
    catalog = fixtures._contracts(required_headings=["## Required"])
    catalog["protected_guide_section_obligations"] = [
        {
            "key": "claude-azure-section",
            "path": "CLAUDE.md",
            "target_modules": ["azure-devops-collaboration"],
            "stale_headings": ["## Azure"],
        }
    ]
    fixtures._write_common_contract_repo(tmp_path, catalog)
    modules = ["agent-instructions"] if retained else ["template-sync-support"]
    fixtures._write_yaml(tmp_path, ".template-sync/marker.yml", fixtures._marker(modules))
    result = fixtures._run_validator(tmp_path, "--mode", "downstream", "--require-marker")
    assert result.returncode == (1 if retained else 0), result.stdout + result.stderr


def test_temporary_yaml_fix_and_selectors_move_together() -> None:
    """Check exact dev/hook selectors and both self-contained loader implementations."""
    import tomllib

    support = (ROOT / ".github/scripts/instruction_contract_support.py").read_text(encoding="utf-8")
    standalone = (ROOT / ".github/scripts/replace-template-placeholders.py").read_text(
        encoding="utf-8"
    )
    start = "# BEGIN TEMPORARY PYYAML 6.0.4 COMPATIBILITY"
    end = "# END TEMPORARY PYYAML 6.0.4 COMPATIBILITY"
    assert support.split(start)[1].split(end)[0] == standalone.split(start)[1].split(end)[0]
    assert "class InstructionProfileSafeLoader(UniqueKeySafeLoader):" in support
    assert (
        "loader = InstructionProfileSafeLoader if instruction_profile else UniqueKeySafeLoader"
        in support
    )
    assert (
        "_load_yaml_with_merge_compatibility(\n"
        "            text, yaml, loader, dependency_error=TemplateSyncMaterializationError\n"
        "        )"
    ) in support
    assert (
        "_load_yaml_with_merge_compatibility(\n"
        "        text,\n"
        "        yaml,\n"
        '        getattr(yaml, "SafeLoader", None),\n'
        "        dependency_error=TemplateSyncMaterializationError,\n"
        "    )"
    ) in support
    assert (
        "_load_yaml_with_merge_compatibility(\n"
        "        text, yaml_module, UniqueKeySafeLoader, dependency_error=PlaceholderError\n"
        "    )"
    ) in standalone
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    dev = project["optional-dependencies"]["dev"]
    assert [dep for dep in dev if dep.lower().startswith("pyyaml")] == ["PyYAML==6.0.4"]
    config = read_yaml(".pre-commit-config.yaml")
    for name in (
        "validate-instruction-contracts-upstream",
        "validate-instruction-contracts-downstream",
    ):
        dependencies = assert_hook(config, name)["additional_dependencies"]
        assert [dep for dep in dependencies if dep.lower().startswith("pyyaml")] == [
            "PyYAML==6.0.4"
        ]


_AZURE_CONSOLE_GUARD = r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
if ($PSVersionTable.PSEdition -cne 'Core') { exit 20 }
[Console]::WriteLine(('Azure wiring guard engine: {0} {1}' -f $PSVersionTable.PSEdition, $PSVersionTable.PSVersion))
$script:listLines = [System.Collections.Generic.List[string]]::new()
$script:intCharacters = 0
$script:intAnalyzerCalls = 0
$script:intFixtureReturns = 0
$script:intImports = 0
$script:strFixturePath = Join-Path $env:BUILD_SOURCESDIRECTORY 'src/Guide#1%23.ps1'

function Get-Module {
    # .SYNOPSIS
    # Supplies only the analyzer-availability response for this private test.
    # .DESCRIPTION
    # Prevents the real caller from requesting a Gallery installation.
    # .PARAMETER Name
    # Must name PSScriptAnalyzer.
    # .PARAMETER ListAvailable
    # Must request installed-module availability.
    # .EXAMPLE
    # Get-Module -ListAvailable -Name PSScriptAnalyzer
    # .INPUTS
    # None.
    # .OUTPUTS
    # System.Management.Automation.PSCustomObject
    # .NOTES
    # PRIVATE TEST DOUBLE. Version: 1.0.20261225.0.
    [CmdletBinding(PositionalBinding = $false)]
    [OutputType([pscustomobject])]
    param([string]$Name, [switch]$ListAvailable)
    if ($Name -cne 'PSScriptAnalyzer' -or -not $ListAvailable) {
        throw 'Unexpected module lookup in Azure wiring fixture.'
    }
    return [pscustomobject]@{ Name = 'PSScriptAnalyzer' }
}

function Import-Module {
    # .SYNOPSIS
    # Records the caller reaching its analyzer import without loading a module.
    # .DESCRIPTION
    # This fixture tests wiring, not real analyzer installation or import.
    # .PARAMETER Name
    # Must name PSScriptAnalyzer.
    # .EXAMPLE
    # Import-Module PSScriptAnalyzer
    # .INPUTS
    # None.
    # .OUTPUTS
    # None.
    # .NOTES
    # PRIVATE TEST DOUBLE. Version: 1.0.20261225.0.
    # Position zero mirrors the existing native-cmdlet call in the real step.
    [CmdletBinding(PositionalBinding = $false)]
    [OutputType([void])]
    param([Parameter(Position = 0)][string]$Name)
    if ($Name -cne 'PSScriptAnalyzer') { throw 'Unexpected import.' }
    $script:intImports++
}

function Install-Module {
    # .SYNOPSIS
    # Refuses every installation attempt from this private fixture.
    # .DESCRIPTION
    # No test path may contact a package service.
    # .PARAMETER Name
    # Native collaborator parameter; every request is refused.
    # .PARAMETER Force
    # Native collaborator parameter; it cannot enable installation.
    # .PARAMETER Scope
    # Native collaborator parameter; it cannot enable installation.
    # .EXAMPLE
    # Install-Module -Name PSScriptAnalyzer -Force -Scope CurrentUser
    # # Throws instead of contacting a service.
    # .INPUTS
    # None.
    # .OUTPUTS
    # None.
    # .NOTES
    # PRIVATE TEST DOUBLE. Version: 1.0.20261225.0.
    [CmdletBinding(PositionalBinding = $false)]
    [OutputType([void])]
    param([string]$Name, [switch]$Force, [string]$Scope)
    throw 'Module installation is forbidden in the Azure wiring fixture.'
}

function Invoke-ScriptAnalyzer {
    # .SYNOPSIS
    # Supplies one controlled Warning from the harmless marker filename.
    # .DESCRIPTION
    # The real candidate and Gate helpers run; analyzer I/O is simulated.
    # Helper files return no findings, so the expected file count is one.
    # .PARAMETER Path
    # The actual caller's escaped analyzer input path.
    # .PARAMETER Settings
    # Must be the copied committed settings path.
    # .EXAMPLE
    # Invoke-ScriptAnalyzer -Path $path -Settings $settingsPath
    # # Within this harness, emits a finding only for the marker fixture.
    # .INPUTS
    # None.
    # .OUTPUTS
    # System.Management.Automation.PSCustomObject
    # .NOTES
    # PRIVATE TEST DOUBLE. Version: 1.0.20261225.0.
    [CmdletBinding(PositionalBinding = $false)]
    [OutputType([pscustomobject])]
    param([string]$Path, [string]$Settings)
    $strExpectedSettings = Join-Path $env:BUILD_SOURCESDIRECTORY '.github/linting/PSScriptAnalyzerSettings.psd1'
    if ($Settings -cne $strExpectedSettings) { throw 'Unexpected settings input.' }
    $script:intAnalyzerCalls++
    if ($Path.EndsWith('Guide#1%23.ps1', [StringComparison]::Ordinal)) {
        $script:intFixtureReturns++
        return [pscustomobject]@{
            Severity = 'Warning'
            RuleName = 'PSAvoidUsingWriteHost'
            Message = 'Controlled wiring fixture.'
            ScriptPath = $script:strFixturePath
            Line = 1
            Column = 1
        }
    }
}

function Write-Output {
    # .SYNOPSIS
    # Records the real step's output through a bounded private test double.
    # .DESCRIPTION
    # Retains at most 128 string records and 65536 UTF-16 code units.
    # No subprocess stream is captured by the Python caller.
    # .PARAMETER InputObject
    # One string emitted by the actual step.
    # .EXAMPLE
    # Write-Output 'PowerShell lint gate passed.'
    # # Within this harness, records the line without emitting it.
    # .INPUTS
    # None.
    # .OUTPUTS
    # None.
    # .NOTES
    # PRIVATE TEST DOUBLE. Version: 1.0.20261225.0.
    # Position zero mirrors the existing native-cmdlet calls in the real step.
    [CmdletBinding(PositionalBinding = $false)]
    [OutputType([void])]
    param([Parameter(Position = 0)][AllowNull()][object]$InputObject)
    if ($InputObject -isnot [string]) { throw 'Unexpected non-text output.' }
    if (
        $script:listLines.Count -ge 128 -or
        $InputObject.Length -gt 8192 -or
        $script:intCharacters + $InputObject.Length -gt 65536
    ) {
        throw 'Azure wiring fixture output limit exceeded.'
    }
    $script:intCharacters += $InputObject.Length
    [void]$script:listLines.Add($InputObject)
}

try {
    & {
@@STEP@@
    }
    if (
        $script:intImports -ne 1 -or
        $script:intAnalyzerCalls -lt 1 -or
        $script:intFixtureReturns -ne 1
    ) {
        throw 'The actual step did not reach the controlled analyzer exactly once for the fixture.'
    }
    $arrSummary = @(
        $script:listLines | Where-Object {
            $_.StartsWith('Top files by findings: ', [StringComparison]::Ordinal)
        }
    )
    # Literal oracle is independent of the production encoder.
    if (
        $arrSummary.Count -ne 1 -or
        $arrSummary[0] -cne 'Top files by findings: src/Guide%231%2523.ps1 (1).'
    ) {
        exit 41
    }
} catch {
    Write-Error -ErrorRecord $_ -ErrorAction Continue
    exit 20
}
exit 0
"""


def _run_azure_console_guard(tmp_path: Path, source: str) -> int:
    """Run the real step with bounded test doubles and inherited native streams.

    The caller owns a fresh temporary directory. No analyzer module is loaded
    and no install is allowed. Exit 41 means only the independent summary oracle
    rejected the output; setup or collaborator errors have another status.
    """
    executable = shutil.which("pwsh")
    if executable is None:
        if (
            os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY", "").casefold()
            == "franklesniak/copilot-repo-template"
            and sys.platform == "win32"
        ):
            pytest.fail("Upstream Windows Python CI must provide pwsh for the Azure wiring guard")
        pytest.skip("PowerShell Core is unavailable; upstream Windows CI exercises this guard")
    assert executable is not None
    tmp_path.mkdir()
    root = tmp_path / "repo"
    root.mkdir()
    for relative in (
        ".github/linting/PSScriptAnalyzerSettings.psd1",
        "src/tools/Resolve-PSScriptAnalyzerCandidate.ps1",
        "src/tools/Resolve-PSScriptAnalyzerGate.ps1",
    ):
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((ROOT / relative).read_bytes())
    (root / "src" / "Guide#1%23.ps1").write_text(
        "Write-Host 'Ready for review'\n", encoding="utf-8", newline="\n"
    )
    script = tmp_path / "azure-console-guard.ps1"
    script.write_text(
        _AZURE_CONSOLE_GUARD.replace("@@STEP@@", source),
        encoding="utf-8",
        newline="\n",
    )
    env = {
        key: os.environ[key]
        for key in ("PATH", "SystemRoot", "WINDIR", "TMP", "TEMP", "HOME", "USERPROFILE")
        if key in os.environ
    }
    env.update(
        {
            "BUILD_SOURCESDIRECTORY": str(root),
            "PSSCRIPTANALYZER_GATE_MODE": "first-adoption",
            "TF_BUILD": "True",
            "POWERSHELL_TELEMETRY_OPTOUT": "1",
            "POWERSHELL_UPDATECHECK": "Off",
        }
    )
    # Inherit stdout/stderr; this call creates no pipe or file capture of its
    # own. Fakes prohibit module installation and start no descendants.
    result = subprocess.run(
        [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script)],
        cwd=root,
        env=env,
        timeout=30,
        check=False,
    )
    return result.returncode


def test_azure_analyzer_summary_rejects_raw_projection(tmp_path: Path) -> None:
    """Witness the maintained caller and reject its wrong-property mutation."""
    document = read_yaml(".azuredevops/pipelines/powershell-ci.yml")
    jobs = [job for job in document["jobs"] if job.get("job") == "lint"]
    assert len(jobs) == 1
    steps = [step for step in jobs[0]["steps"] if step.get("displayName") == "Run PSScriptAnalyzer"]
    assert len(steps) == 1
    source = steps[0]["inputs"]["script"]
    assert isinstance(source, str)
    assert source.count("$(Build.SourcesDirectory)") == 1
    source = source.replace("$(Build.SourcesDirectory)", "$env:BUILD_SOURCESDIRECTORY")
    target = "$gateResult.ConsoleSummaryLines"
    assert source.count(target) == 1
    assert _AZURE_CONSOLE_GUARD.count("@@STEP@@") == 1
    assert _run_azure_console_guard(tmp_path / "positive", source) == 0
    mutant = source.replace(target, "$gateResult.SummaryLines")
    assert _run_azure_console_guard(tmp_path / "raw-property", mutant) == 41
