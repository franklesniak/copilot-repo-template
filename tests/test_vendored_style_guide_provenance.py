"""Offline acceptance checks for exact vendored style-guide provenance."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from tests._pytest_compat import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIRECTORY = ROOT / ".github" / "scripts"
if str(SCRIPT_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIRECTORY))

import verify_vendored_style_guide as provenance  # noqa: E402

pytestmark = pytest.mark.upstream_template_only

ORIGIN_BYTES = (ROOT / provenance.ORIGIN_PATH).read_bytes()
IMPORTED_BLOBS = {
    "powershell": "c608f7036ad031b93434b41716f8f49eae062bb5",
    "terraform": "df24a7ec737ee085e8880d55a0e7fc7cfaaf8489",
}
# These expected imports were independently checked at the two pinned source commits.
IMPORTED_VERSIONS = {"powershell": b"2.47.20261206.0", "terraform": b"2.8.20261122.0"}
IMPORTED_DATES = {"powershell": b"2026-12-06", "terraform": b"2026-11-22"}
NEW_VERSION = b"2.90.20261207.0"
NEW_DATE = b"2026-12-07"
DATE_LINE = b"- **Last Updated:** " + NEW_DATE
QUOTED_EXAMPLE = b"\n> **Version:** " + NEW_VERSION + b"\n> " + DATE_LINE + b"\n"
BODY_CHANGE = b"\nDeliberate change to the vendored guidance.\n"
LOCAL_DIFFERENCE_LABEL = b"- **Deliberate local content differences:**"


def git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    """Use a real repository with deterministic local Git configuration."""
    environment = {
        key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")
    }
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Provenance Test",
            "-c",
            "user.email=provenance@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        input=data,
        capture_output=True,
        check=True,
        timeout=30,
        env=environment,
    ).stdout


def import_fixture(language: str) -> tuple[provenance.GuideOrigin, bytes, bytes]:
    """Read the actual guide and derive an authorized-looking header case on a copy."""
    origin = provenance.read_origin(ORIGIN_BYTES, language)
    source = (ROOT / origin.destination).read_bytes()
    assert origin.imported_blob == IMPORTED_BLOBS[language]
    assert provenance.compare(source, origin).status == "unchanged"
    version_line = b"**Version:** " + IMPORTED_VERSIONS[language]
    date_line = b"- **Last Updated:** " + IMPORTED_DATES[language]
    assert source.count(version_line) == source.count(date_line) == 1
    derivative = source.replace(version_line, b"**Version:** " + NEW_VERSION, 1)
    derivative = derivative.replace(date_line, DATE_LINE, 1)
    assert derivative != source
    return origin, source, derivative


@pytest.mark.parametrize("language", ["powershell", "terraform"])
def test_retained_import_and_blob_comparison(language: str) -> None:
    """Each actual import accepts header-only changes and rejects extra body bytes."""
    origin, source, derivative = import_fixture(language)
    assert provenance.restore_imported_header(derivative, origin) == source
    assert provenance.compare(derivative, origin).status == "different"
    assert (
        provenance.compare(derivative, origin, verify_metadata_only=True).status == "metadata-only"
    )
    custom = derivative + BODY_CHANGE
    assert custom.startswith(derivative) and custom != derivative
    assert provenance.restore_imported_header(custom, origin) == source + BODY_CHANGE
    assert provenance.compare(custom, origin, verify_metadata_only=True).status == "different"


@pytest.mark.parametrize(
    ("field", "case", "diagnostic"),
    [
        (b"**Version:** " + NEW_VERSION, "missing", "Version line"),
        (b"**Version:** " + NEW_VERSION, "duplicate", "Metadata section"),
        (b"**Version:** " + NEW_VERSION, "misplaced", "Version line"),
        (DATE_LINE, "missing", "exactly one Last Updated"),
        (DATE_LINE, "duplicate", "exactly one Last Updated"),
        (DATE_LINE, "misplaced", "exactly one Last Updated"),
    ],
)
def test_requires_canonical_document_fields(field: bytes, case: str, diagnostic: str) -> None:
    """A quoted or relocated field cannot stand in for the document-level value."""
    origin, source, derivative = import_fixture("powershell")
    origin = replace(origin, imported_blob=provenance.upstream_blob_id(source + QUOTED_EXAMPLE))
    derivative += QUOTED_EXAMPLE
    assert (
        provenance.compare(derivative, origin, verify_metadata_only=True).status == "metadata-only"
    )
    replacement = field + b"\n" + field if case == "duplicate" else b""
    bad = derivative.replace(field, replacement, 1)
    if case == "misplaced":
        bad += b"\n" + field + b"\n"
    assert QUOTED_EXAMPLE in bad and bad != derivative
    with pytest.raises(provenance.ProvenanceError, match=diagnostic):
        provenance.compare(bad, origin, verify_metadata_only=True)


def test_reconstruction_preserves_quoted_examples() -> None:
    """Restoring the two document fields retains exact metadata-looking example bytes."""
    origin, source, derivative = import_fixture("terraform")
    source += QUOTED_EXAMPLE
    derivative += QUOTED_EXAMPLE
    origin = replace(origin, imported_blob=provenance.upstream_blob_id(source))
    restored = provenance.restore_imported_header(derivative, origin)
    assert restored == source and restored.endswith(QUOTED_EXAMPLE)
    assert (
        provenance.compare(derivative, origin, verify_metadata_only=True).status == "metadata-only"
    )
    custom = derivative + BODY_CHANGE
    assert QUOTED_EXAMPLE in custom
    assert provenance.compare(custom, origin, verify_metadata_only=True).status == "different"


@pytest.mark.parametrize("field", [b"Imported Version", b"Imported Last Updated"])
def test_metadata_only_requires_both_pinned_values(field: bytes) -> None:
    """An older origin record still identifies an exact unchanged import."""
    origin, source, derivative = import_fixture("powershell")
    assert (
        provenance.compare(derivative, origin, verify_metadata_only=True).status == "metadata-only"
    )
    record = b"\n".join(line for line in ORIGIN_BYTES.split(b"\n") if field not in line)
    assert record != ORIGIN_BYTES
    older = provenance.read_origin(record, "powershell")
    assert provenance.compare(source, older, verify_metadata_only=True).status == "unchanged"
    with pytest.raises(provenance.ProvenanceError, match="both imported metadata values"):
        provenance.compare(derivative, older, verify_metadata_only=True)


def origin_with_local_note(note: bytes) -> bytes:
    """Replace only the optional action note in the actual PowerShell origin."""
    start = ORIGIN_BYTES.index(b"## PowerShell\n")
    beginning = ORIGIN_BYTES.index(LOCAL_DIFFERENCE_LABEL, start)
    end = ORIGIN_BYTES.index(b"\n", beginning) + 1
    return ORIGIN_BYTES[:beginning] + note + ORIGIN_BYTES[end:]


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        (b"", None),
        (LOCAL_DIFFERENCE_LABEL + b"\n", None),
        (LOCAL_DIFFERENCE_LABEL + b"  \n  - Nested prose.\n", None),
        (
            LOCAL_DIFFERENCE_LABEL + b"  Preserve the note exactly. \n",
            " Preserve the note exactly. ",
        ),
    ],
)
def test_read_origin_opt_in_preserves_legacy_behavior_and_exact_action_note(
    note: bytes, expected: str | None
) -> None:
    """Only the adoption caller reads the optional note and keeps its exact value."""
    record = origin_with_local_note(note)
    original = provenance.read_origin(ORIGIN_BYTES, "powershell")
    assert provenance.read_origin(record, "powershell") == original
    adoption = provenance.read_origin(record, "powershell", include_local_difference=True)
    assert adoption == replace(original, local_difference=expected)


@pytest.mark.parametrize("separator", [b"", b" ", b"\t"])
def test_repeated_optional_note_only_blocks_the_adoption_reader(separator: bytes) -> None:
    """A blank repeated field cannot be used to select affirmative action evidence."""
    record = origin_with_local_note(
        LOCAL_DIFFERENCE_LABEL
        + separator
        + b"\n"
        + LOCAL_DIFFERENCE_LABEL
        + b" Keep this addition.\n"
    )
    assert provenance.read_origin(record, "powershell") == provenance.read_origin(
        ORIGIN_BYTES, "powershell"
    )
    with pytest.raises(
        provenance.ProvenanceError, match="one valid Deliberate local content differences"
    ):
        provenance.read_origin(record, "powershell", include_local_difference=True)


def test_custom_committed_candidate_paths_are_exact_and_leave_default_scope_unchanged(
    tmp_path: Path,
) -> None:
    """The report may select its reviewed source path without broadening normal verification."""
    git(tmp_path, "init", "--quiet")
    path = "guide.instructions.md"
    sibling = tmp_path / "other"
    sibling.mkdir()
    (tmp_path / path).write_bytes(b"Reviewed source.\n")
    (sibling / path).write_bytes(b"Different source.\n")
    git(tmp_path, "add", "--", ".")
    git(tmp_path, "commit", "--quiet", "-m", "Store two source paths")
    commit = git(tmp_path, "rev-parse", "HEAD").decode("ascii").strip()

    scoped = provenance.GitCandidates(tmp_path, committed_paths={path})
    assert scoped.committed(path, commit) == b"Reviewed source.\n"
    with pytest.raises(provenance.ProvenanceError, match="supported path and a pinned commit"):
        scoped.committed(f"other/{path}", commit)
    with pytest.raises(provenance.ProvenanceError, match="supported path and a pinned commit"):
        provenance.GitCandidates(tmp_path).committed(path, commit)


@pytest.mark.parametrize("language", ["powershell", "terraform"])
def test_exact_checkout_conversion_and_committed_bytes(tmp_path: Path, language: str) -> None:
    """Use checkout path conversion, immutable commit bytes, and read-only verification."""
    origin, source, derivative = import_fixture(language)
    git(tmp_path, "init", "--quiet")
    (tmp_path / ".gitattributes").write_bytes(b"*.md text eol=lf\n")
    origins = tmp_path / provenance.ORIGIN_PATH
    origins.parent.mkdir(parents=True)
    origins.write_bytes(
        origin_with_local_note(LOCAL_DIFFERENCE_LABEL + b" \n" + LOCAL_DIFFERENCE_LABEL + b"\n")
    )
    guide = tmp_path / origin.destination
    guide.parent.mkdir(parents=True)
    guide.write_bytes(source)
    git(tmp_path, "add", "--", ".")
    git(tmp_path, "commit", "--quiet", "-m", "Record import")
    original_head = git(tmp_path, "rev-parse", "HEAD").strip()
    index = tmp_path / ".git" / "index"
    index_bytes = index.read_bytes()
    objects = tmp_path / ".git" / "objects"
    entries_before = set(objects.rglob("*"))

    crlf_import = source.replace(b"\n", b"\r\n")
    guide.write_bytes(crlf_import)
    assert crlf_import != source
    assert provenance.verify(tmp_path, language, None, False).status == "unchanged"
    assert provenance.verify(tmp_path, language, "HEAD", False).status == "unchanged"
    crlf_derivative = derivative.replace(b"\n", b"\r\n")
    guide.write_bytes(crlf_derivative)
    assert provenance.verify(tmp_path, language, None, True).status == "metadata-only"
    assert provenance.verify(tmp_path, language, "HEAD", True).status == "unchanged"
    assert guide.read_bytes() == crlf_derivative
    assert git(tmp_path, "rev-parse", "HEAD").strip() == original_head

    live_custom = crlf_derivative + BODY_CHANGE.replace(b"\n", b"\r\n")
    guide.write_bytes(live_custom)
    assert provenance.verify(tmp_path, language, None, True).status == "different"
    assert provenance.verify(tmp_path, language, "HEAD", True).status == "unchanged"
    assert guide.read_bytes() == live_custom
    assert index.read_bytes() == index_bytes
    assert set(objects.rglob("*")) == entries_before

    guide.write_bytes(derivative)
    git(tmp_path, "add", "--", origin.destination)
    git(tmp_path, "commit", "--quiet", "-m", "Store LF metadata-only derivative")
    derivative_revision = git(tmp_path, "rev-parse", "HEAD").decode("ascii").strip()
    assert git(tmp_path, "show", f"{derivative_revision}:{origin.destination}") == derivative
    committed_derivative = provenance.verify(tmp_path, language, derivative_revision, True)
    assert committed_derivative.status == "metadata-only"
    cli = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIRECTORY / "verify_vendored_style_guide.py"),
            language,
            "--repo-root",
            str(tmp_path),
            "--revision",
            derivative_revision,
            "--metadata-only",
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert cli.returncode == 0, cli.stdout + cli.stderr
    assert f" is metadata-only against import {origin.imported_blob}." in cli.stdout

    # Deliberately insert bytes Git would have normalized in an ordinary checkout.
    committed_custom = derivative.replace(b"\n", b"\r\n", 1)
    assert committed_custom != derivative
    candidate = (
        git(tmp_path, "hash-object", "-w", "--no-filters", "--stdin", data=committed_custom)
        .decode("ascii")
        .strip()
    )
    git(tmp_path, "update-index", "--cacheinfo", f"100644,{candidate},{origin.destination}")
    git(tmp_path, "commit", "--quiet", "-m", "Store one literal CRLF")
    assert git(tmp_path, "cat-file", "blob", candidate) == committed_custom
    actual = provenance.verify(tmp_path, language, "HEAD", True)
    assert actual.candidate_blob == candidate and actual.status == "different"


def _powershell_guide() -> str:
    """Read the actual consumer only when an upstream acceptance test executes."""
    return (ROOT / ".github/instructions/powershell.instructions.md").read_text(encoding="utf-8")


def _guide_between(document: str, first: str, following: str) -> str:
    """Isolate one unambiguous guide section rather than matching sibling examples."""
    assert document.count(first) == document.count(following) == 1
    section = document.split(first, 1)[1]
    assert following in section
    return section.split(following, 1)[0]


def _labelled_powershell(section: str, label: str) -> str:
    """Read the first complete PowerShell fence under an exact example label."""
    assert section.count(label) == 1
    example = section.split(label, 1)[1]
    matched = re.search(r"```powershell\n(.*?)\n```", example, re.DOTALL)
    assert matched is not None
    return matched.group(1)


def _check_analyzer_placement(document: str) -> None:
    """Keep two distinct rules between diagnostics and the CI Pester bullets."""
    quick = _guide_between(
        document, "\n## Quick Reference Checklist\n", "\n## Code Layout and Formatting\n"
    )
    link = "(#psscriptanalyzer-severity-filters-and-parse-errors)"
    bullets = [line for line in quick.splitlines() if link in line]
    assert len(bullets) == 2
    assert all(line.startswith("- **[All]** ") for line in bullets)
    assert (
        "**MUST** include `ParseError`, unless the gate separately parses every input and fails on parse errors"
        in bullets[0]
    )
    assert (
        "**MUST NOT** enable or configure a rule whose severity its `Severity` filter leaves out"
        in bullets[1]
    )
    assert quick.index("Ambiguous, missing, or contradictory host detection") < quick.index(
        bullets[0]
    )
    assert quick.index(bullets[1]) < quick.index("CI Pester discovery and execution")
    assert document.count("\n### PSScriptAnalyzer Severity Filters and Parse Errors\n") == 1
    assert (
        document.index("\n### PSScriptAnalyzer CI Diagnostic Output\n")
        < document.index("\n### PSScriptAnalyzer Severity Filters and Parse Errors\n")
        < document.index("\n### Running Pester Tests\n")
    )


def _severity_section(document: str) -> str:
    return _guide_between(
        document,
        "\n### PSScriptAnalyzer Severity Filters and Parse Errors\n",
        "\n### Running Pester Tests\n",
    )


def _check_parse_error_rule(document: str) -> None:
    """Preserve the CI rule, safe exception, recommendation and teaching labels."""
    section = _severity_section(document).split("Settings cannot change", 1)[0]
    assert "filters by severity **MUST** name `ParseError`" in section
    assert "unless the gate parses each input separately and fails on parse errors" in section
    assert "**SHOULD** have a test that reads the committed settings" in section
    assert "fails when the `Severity` filter leaves out `ParseError`" in section
    assert (
        _labelled_powershell(section, "**Compliant:**")
        == "Severity = @('Error', 'Warning', 'ParseError')"
    )
    assert _labelled_powershell(section, "**Non-Compliant**") == "Severity = @('Error', 'Warning')"


def _check_configured_severity_rule(document: str) -> None:
    """Check settings consistency independently of parser and execution policy."""
    full = _severity_section(document)
    assert "behavior in versions 1.24.0 and 1.25.0" in full
    assert "Settings cannot change a built-in rule's fixed severity." in full
    section = full.split("Settings cannot change", 1)[1]
    assert (
        "Every rule that a settings file enables or configures **MUST** have a severity" in section
    )
    assert "unless the settings file has no `Severity` filter" in section
    assert "including generated and uncommitted files" in section
    assert (
        "An entry in `Rules` configures the named rule even when it sets `Enable = $false`."
        in section
    )
    assert "**SHOULD** have a test that reads the committed settings" in section
    assert "with `Get-ScriptAnalyzerRule`" in section
    assert "fails when the filter leaves out that severity" in section
    good = _labelled_powershell(section, "**Compliant enabled-rule example:**")
    bad = _labelled_powershell(section, "**Non-compliant enabled-rule example**")
    assert (
        good
        == "Severity = @('Error', 'Warning', 'Information', 'ParseError')\nRules = @{\n    PSProvideCommentHelp = @{ Enable = $true }\n}"
    )
    assert (
        bad
        == "Severity = @('Error', 'Warning', 'ParseError')\nRules = @{\n    PSProvideCommentHelp = @{ Enable = $true }\n}"
    )
    assert "`PSProvideCommentHelp` has `Information` severity" in section
    assert (
        "Keep each settings file consistent even when a command-line severity value makes the rule eligible."
        in section
    )


def _check_pester_baseline(document: str) -> None:
    """Preserve the selected baseline, host alternatives and test lifecycle contracts."""
    baseline = _guide_between(
        document, "\n## Testing with Pester\n", "\n### Test File Dot-Sourcing Pattern\n"
    )
    for required in (
        "Tests **MUST** use Pester **6.2.0**",
        "Windows PowerShell **5.1 with .NET Framework 4.6.2 or later**, or PowerShell **7.4 or later**",
        "Scripts under test retain their own declared runtime targets.",
        "Install-Module Pester -RequiredVersion 6.2.0 -Scope CurrentUser",
        "Limit this exception to that known transition.",
        "A loaded prerelease or a different Pester version **MUST** cause a clear failure.",
        "Require numeric version `6.2.0` and a missing or empty `PrivateData.PSData.Prerelease` label.",
        "Fail clearly if a different release is already loaded or the verified stable module cannot be loaded.",
        "each test file has its own runtime state",
        "Put data needed during discovery in `BeforeDiscovery`",
        "Setup follows written registration order; teardown reverses the corresponding within-scope order",
        "deliberately retained multiple blocks require ordering checks",
    ):
        assert required in baseline, required
    dot_source = _guide_between(
        document,
        "\n### Test File Dot-Sourcing Pattern\n",
        "\n### Test Structure: Arrange-Act-Assert\n",
    )
    assert "**MUST** use the `Split-Path` + `Join-Path` two-step pattern" in dot_source
    assert "Join-Path -Path (Split-Path -Path $PSScriptRoot -Parent) -ChildPath 'src'" in dot_source
    mocking = _guide_between(
        document,
        "\n### Mocking External Dependencies\n",
        "\n### PSScriptAnalyzer CI Diagnostic Output\n",
    )
    for required in (
        "**MUST** use `Should -Invoke`",
        "or `Should -InvokeVerifiable`",
        "`-Times 0` means exactly zero calls",
        "Use `-Exactly` when the exact count is part of the contract",
        "does not automatically invoke the original command",
        "cache the real command before mocking if that fallback invokes it",
        "Should -Invoke Get-Item -Times 1 -Exactly",
        "Should -Invoke Get-Item -Times 2 -Exactly",
    ):
        assert required in mocking, required


def _check_pester_import(example: str) -> None:
    """Require explicit exact import and independently checked installed/loaded identities."""
    for required in (
        "if ($PesterModule.Version -ne [version]'6.2.0')",
        "$objPrivateData = $PesterModule.PrivateData",
        "if ($objPrivateData -isnot [System.Collections.IDictionary])",
        "$objGalleryData = $objPrivateData['PSData']",
        "if ($objGalleryData -isnot [System.Collections.IDictionary])",
        "$objPrerelease = $objGalleryData['Prerelease']",
        "return ($null -eq $objPrerelease -or ($objPrerelease -is [string] -and $objPrerelease.Length -eq 0))",
        "$boolPesterWasLoaded = $arrLoadedPesterModules.Count -gt 0",
        "Where-Object { -not (& $objTestStablePester $_) }",
        "if ($null -ne $objConflictingPester)",
        "Stable Pester 6.2.0 is required. The loaded copy reports {0} and does not match.",
        "Get-Module -Name Pester -ListAvailable |",
        "Where-Object { & $objTestStablePester $_ }",
        "if ($arrInstalledPesterModules.Count -eq 0)",
        "throw 'No installed Pester module has the stable 6.2.0 release identity.'",
        "if (-not $boolPesterWasLoaded)",
        "Import-Module -Name $arrInstalledPesterModules[0].Path -RequiredVersion 6.2.0 -ErrorAction Stop",
        "if ($arrLoadedPesterModules.Count -ne 1 -or -not (& $objTestStablePester $arrLoadedPesterModules[0]))",
        "throw 'Expected exactly one loaded module with the stable Pester 6.2.0 release identity.'",
        "$_.Guid -eq $objLoadedPester.Guid",
        "[string]::Equals($_.ModuleBase, $objLoadedPester.ModuleBase, [System.StringComparison]::Ordinal)",
        "if ($null -eq $objInstalledPester)",
        "throw 'The loaded Pester did not match an installed stable Pester 6.2.0 module.'",
        "if ($boolPesterWasLoaded)",
        "Import-Module -ModuleInfo $objLoadedPester -ErrorAction Stop",
    ):
        assert required in example, required


def _check_pester_local(document: str) -> None:
    """Check the interactive invocation separately from the CI execution example."""
    local = _guide_between(document, "\n### Running Pester Tests\n", "\nCI discovery **MUST** stay")
    _check_pester_import(local)
    assert "Invoke-Pester -Path tests/ -Output Detailed" in local


def _check_pester_ci(document: str) -> None:
    """Check exact owned inventory, truthful root decisions and CI failure propagation."""
    continuous_integration_example = _guide_between(
        document,
        "**Compliant** (single env-var-driven test root for discovery and execution):",
        "**Non-compliant** (repository-root discovery and execution):",
    )
    _check_pester_import(continuous_integration_example)
    assert continuous_integration_example.count("$arrPesterTestFiles = @(") == 1
    for required in (
        "PESTER_TEST_ROOT: tests",
        "[System.IO.Path]::IsPathRooted($strConfiguredRoot)",
        "@('.', '..', 'node_modules', '.git', '.svn', '.hg')",
        "[System.IO.File]::GetAttributes($strNextDirectory)",
        "Get-ChildItem -LiteralPath $strParentDirectory -Force -ErrorAction Stop",
        "if ($arrListedRootEntries.Count -ne 1 -or $objExcludedDirectoryNames.Contains($arrListedRootEntries[0].Name))",
        "if ($objCheckoutDirectory -isnot [System.IO.DirectoryInfo] -or ($objCheckoutDirectory.Attributes -band $objLinkAttribute))",
        "Get-ChildItem -LiteralPath $strDirectory -Force -ErrorAction Stop",
        "if ($boolIsDirectory -and $objExcludedDirectoryNames.Contains($strListedName))",
        "$strListedName.EndsWith('.Tests.ps1', [System.StringComparison]::Ordinal)",
        "if (($objEntry.Attributes -band $objLinkAttribute)",
        "[string]($objEntry.UnixStat.ItemType) -cne 'File'",
        "if ($arrPesterTestFiles.Count -eq 0)",
        "foreach ($objPesterTestFile in $arrPesterTestFiles)",
        "$objPesterTestContainer.Type = 'File'",
        "$objPesterTestContainer.Item = $objPesterTestFile",
        "$objPesterConfiguration.Run.Container = $arrPesterTestContainers",
        "$objPesterConfiguration.Run.Path = @()",
        "$objPesterConfiguration.Run.ScriptBlock = @()",
        "$objPesterConfiguration.Run.Parallel = $false",
        "$objPesterConfiguration.Run.Exit = $true",
        "Invoke-Pester -Configuration $objPesterConfiguration",
    ):
        assert required in continuous_integration_example, required
    # Only verified absence and the empty owned list skip.
    assert continuous_integration_example.count("exit 0") == 2
    assert (
        continuous_integration_example.count(
            "if ($objCheckoutDirectory -isnot [System.IO.DirectoryInfo] -or ($objCheckoutDirectory.Attributes -band $objLinkAttribute))"
        )
        == 1
    )
    assert (
        "if ($objListedDirectory -isnot [System.IO.DirectoryInfo] -or ($objListedDirectory.Attributes -band $objLinkAttribute))"
        in continuous_integration_example
    )
    for required in (
        "if ($boolWindowsPath -and $null -ne (& $objGetWindowsNameProblem -strName $objListedDirectory.Name))",
        "if ($boolWindowsPath -and $null -ne (& $objGetWindowsNameProblem -strName $strListedName))",
        "& $objGetWindowsNameProblem -strName $strRootSegment",
        "$strName.IndexOfAny($arrInvalidNameChars)",
        "$strName -cmatch '\\p{Cc}|[ .]\\z'",
        "$objWindowsDeviceNames.Contains($strDeviceStem)",
        "$strRelativeTestRoot = [System.IO.Path]::Combine($strRelativeTestRoot, $objListedDirectory.Name)",
        "$objDirectoryPaths.Push([System.IO.Path]::Combine($strRelativeDirectory, $strListedName))",
    ):
        assert required in continuous_integration_example, required
    running = document.split("\n### Running Pester Tests\n", 1)[1]
    assert (
        "An existing non-directory root, read or enumeration error, invalid configuration, discovery failure, or test failure **MUST** fail."
        in running
    )


SNAPSHOT_CHECKS: dict[str, Callable[[str], None]] = {
    "placement": _check_analyzer_placement,
    "parse-error": _check_parse_error_rule,
    "configured-rule": _check_configured_severity_rule,
    "baseline": _check_pester_baseline,
    "local": _check_pester_local,
    "ci": _check_pester_ci,
}


def _mutated_guide(document: str, region: str, old: str, new: str) -> str:
    """Change one known section while preserving other examples as negative-control decoys."""
    boundaries = {
        "placement": ("\n## Quick Reference Checklist\n", "\n## Code Layout and Formatting\n"),
        "parse-error": (
            "\n### PSScriptAnalyzer Severity Filters and Parse Errors\n",
            "Settings cannot change",
        ),
        "configured-rule": (
            "\n### PSScriptAnalyzer Severity Filters and Parse Errors\n",
            "\n### Running Pester Tests\n",
        ),
        "baseline": ("\n## Testing with Pester\n", "\n### PSScriptAnalyzer CI Diagnostic Output\n"),
        "local": ("\n### Running Pester Tests\n", "\nCI discovery **MUST** stay"),
        "ci": (
            "**Compliant** (single env-var-driven test root for discovery and execution):",
            "**Non-compliant** (repository-root discovery and execution):",
        ),
    }
    section = _guide_between(document, *boundaries[region])
    assert old in section
    changed = section.replace(old, new, 1)
    assert changed != section and document.count(section) == 1
    return document.replace(section, changed, 1)


@pytest.mark.parametrize("rule", tuple(SNAPSHOT_CHECKS))
def test_powershell_snapshot_rule_acceptance(rule: str) -> None:
    """The received snapshot independently satisfies each selected rule contract."""
    SNAPSHOT_CHECKS[rule](_powershell_guide())


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("filters by severity **MUST** name `ParseError`", ""),
        ("filters by severity **MUST**", "filters by severity **SHOULD**"),
        ("unless the gate parses each input separately and fails on parse errors", ""),
        ("**SHOULD** have a test that reads the committed settings", ""),
        ("**SHOULD** have a test", "**MAY** have a test"),
        ("@('Error', 'Warning', 'ParseError')", "@('Error', 'Warning')"),
        ("**Non-Compliant**", "**Compliant:**"),
    ],
)
def test_powershell_parser_document_controls_reject_regressions(old: str, new: str) -> None:
    """A separate parser-rule check must reject each deliberately weakened document."""
    document = _powershell_guide()
    _check_parse_error_rule(document)
    changed = _mutated_guide(document, "parse-error", old, new)
    with pytest.raises(AssertionError):
        _check_parse_error_rule(changed)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Every rule that a settings file enables or configures **MUST** have a severity", ""),
        ("configures **MUST** have a severity", "configures **SHOULD** have a severity"),
        ("unless the settings file has no `Severity` filter", ""),
        ("including generated and uncommitted files", ""),
        ("An entry in `Rules` configures the named rule even when it sets `Enable = $false`.", ""),
        ("Settings cannot change a built-in rule's fixed severity.", ""),
        ("**SHOULD** have a test that reads the committed settings, gets the severity", ""),
        ("with `Get-ScriptAnalyzerRule`", "with an unspecified rule list"),
        (
            "**SHOULD** have a test that reads the committed settings, gets the severity",
            "**MAY** have a test that reads the committed settings, gets the severity",
        ),
        ("'Warning', 'Information', 'ParseError'", "'Warning', 'ParseError'"),
        (
            "@('Error', 'Warning', 'Information', 'ParseError')",
            "@('Error', 'Warning', 'Information')",
        ),
        ("**Non-compliant enabled-rule example**", "**Compliant enabled-rule example:**"),
        ("behavior in versions 1.24.0 and 1.25.0", "behavior in all versions"),
        (
            "Keep each settings file consistent even when a command-line severity value makes the rule eligible.",
            "",
        ),
    ],
)
def test_powershell_configured_rule_document_controls_reject_regressions(
    old: str, new: str
) -> None:
    """Configured severity has its own removal, exception, label and Information controls."""
    document = _powershell_guide()
    _check_configured_severity_rule(document)
    changed = _mutated_guide(document, "configured-rule", old, new)
    with pytest.raises(AssertionError):
        _check_configured_severity_rule(changed)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("(#psscriptanalyzer-severity-filters-and-parse-errors)", ""),
        (
            "- **[All]** A PSScriptAnalyzer severity filter",
            "- **[Modern]** A PSScriptAnalyzer severity filter",
        ),
        ("**MUST** include `ParseError`", "**SHOULD** include `ParseError`"),
        ("**MUST NOT** enable or configure a rule", "**MAY** enable or configure a rule"),
    ],
)
def test_powershell_analyzer_quick_reference_controls(old: str, new: str) -> None:
    """Quick-reference labels, links and strength remain independently protected."""
    document = _powershell_guide()
    _check_analyzer_placement(document)
    changed = _mutated_guide(document, "placement", old, new)
    with pytest.raises(AssertionError):
        _check_analyzer_placement(changed)


@pytest.mark.parametrize(
    ("region", "old", "new"),
    [
        ("baseline", "Tests **MUST** use Pester **6.2.0**", "Tests **MAY** use Pester **6.2.0**"),
        ("baseline", "5.1 with .NET Framework 4.6.2 or later", "5.1"),
        (
            "baseline",
            "Install-Module Pester -RequiredVersion 6.2.0 -Scope CurrentUser",
            "Install-Module Pester",
        ),
        ("baseline", "Scripts under test retain their own declared runtime targets.", ""),
        ("baseline", "Put data needed during discovery in `BeforeDiscovery`", ""),
        (
            "baseline",
            "teardown reverses the corresponding within-scope order",
            "teardown follows registration order",
        ),
        ("baseline", "**MUST** use the `Split-Path` + `Join-Path` two-step pattern", ""),
        ("baseline", "`-Times 0` means exactly zero calls", "`-Times 0` means any count"),
        (
            "baseline",
            "does not automatically invoke the original command",
            "automatically invokes the original command",
        ),
        ("baseline", "A loaded prerelease or a different Pester version **MUST**", ""),
        (
            "ci",
            "if ($objListedDirectory -isnot [System.IO.DirectoryInfo] -or ($objListedDirectory.Attributes -band $objLinkAttribute))",
            "if ($false)",
        ),
        (
            "ci",
            "if ($objCheckoutDirectory -isnot [System.IO.DirectoryInfo] -or ($objCheckoutDirectory.Attributes -band $objLinkAttribute))",
            "if ($false)",
        ),
        ("ci", "[System.IO.File]::GetAttributes($strNextDirectory)", "0"),
        (
            "ci",
            "Get-ChildItem -LiteralPath $strDirectory -Force -ErrorAction Stop",
            "Get-ChildItem -LiteralPath $strDirectory",
        ),
        (
            "ci",
            "if ($boolIsDirectory -and $objExcludedDirectoryNames.Contains($strListedName))",
            "if ($false)",
        ),
        ("ci", "if ($arrPesterTestFiles.Count -eq 0)", "if ($true)"),
        (
            "ci",
            "foreach ($objPesterTestFile in $arrPesterTestFiles)",
            "foreach ($objPesterTestFile in @())",
        ),
        (
            "ci",
            "$objPesterConfiguration.Run.Exit = $true",
            "$objPesterConfiguration.Run.Exit = $false",
        ),
        (
            "ci",
            "if ($boolWindowsPath -and $null -ne (& $objGetWindowsNameProblem -strName $objListedDirectory.Name))",
            "if ($false)",
        ),
        (
            "ci",
            "if ($boolWindowsPath -and $null -ne (& $objGetWindowsNameProblem -strName $strListedName))",
            "if ($false)",
        ),
        ("ci", "& $objGetWindowsNameProblem -strName $strRootSegment", "$null"),
        ("ci", r"$strName -cmatch '\p{Cc}|[ .]\z'", "$false"),
    ],
)
def test_powershell_pester_document_controls_reject_regressions(
    region: str, old: str, new: str
) -> None:
    """Local and CI version checks and truthful discovery each have removal controls."""
    document = _powershell_guide()
    check_document = SNAPSHOT_CHECKS[region]
    check_document(document)
    changed = _mutated_guide(document, region, old, new)
    with pytest.raises(AssertionError):
        check_document(changed)


@pytest.mark.parametrize("region", ["local", "ci"])
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("$PesterModule.Version -ne [version]'6.2.0'", "$false"),
        ("$objGalleryData['Prerelease']", "$null"),
        ("$objPrerelease.Length -eq 0", "$true"),
        ("Where-Object { -not (& $objTestStablePester $_) }", "Where-Object { $false }"),
        ("if ($null -ne $objConflictingPester)", "if ($false)"),
        ("Where-Object { & $objTestStablePester $_ }", "Where-Object { $true }"),
        ("if ($arrInstalledPesterModules.Count -eq 0)", "if ($false)"),
        (
            "Import-Module -Name $arrInstalledPesterModules[0].Path -RequiredVersion 6.2.0 -ErrorAction Stop",
            "Import-Module Pester",
        ),
        ("$arrLoadedPesterModules.Count -ne 1", "$false"),
        ("-not (& $objTestStablePester $arrLoadedPesterModules[0])", "$false"),
        ("$_.Guid -eq $objLoadedPester.Guid", "$true"),
        ("[System.StringComparison]::Ordinal)", "[System.StringComparison]::OrdinalIgnoreCase)"),
        ("if ($null -eq $objInstalledPester)", "if ($false)"),
        ("Import-Module -ModuleInfo $objLoadedPester -ErrorAction Stop", "Import-Module Pester"),
    ],
)
def test_powershell_stable_release_controls(region: str, old: str, new: str) -> None:
    """Detect each weakened identity guard independently in both invocation examples."""
    document = _powershell_guide()
    check_document = SNAPSHOT_CHECKS[region]
    check_document(document)
    changed = _mutated_guide(document, region, old, new)
    with pytest.raises(AssertionError):
        check_document(changed)


def _check_cause_specific_catches(document: str) -> None:
    """Bind accurate results and safe diagnostics to the non-throwing exception."""
    modern = _guide_between(
        document,
        "\n### Modern `catch` Block Requirements\n",
        "\n### Set-StrictMode Considerations for `finally` Blocks\n",
    )
    cause = _guide_between(
        modern,
        "\n#### Cause-Specific Results in Non-Throwing Catches\n",
        "<!-- RATIONALE: cause-specific-results-in-non-throwing-catches -->",
    )
    rule = cause.split("**Non-Compliant**", 1)[0]
    for required in (
        "that cause **MUST** be supported by the caught error",
        "Check the exception type or a documented `FullyQualifiedErrorId` from the operation that failed",
        "The operation and item named by the result **MUST** match that failure",
        "Use a narrow `try` block when other calls can raise the same exception type for a different cause",
        "Avoid localized message text and a second query to guess the cause of the first failure",
        "Other errors **MUST** produce a truthful result under the documented contract",
        "They **MAY** share a generic failure result when the caller does not need a finer distinction",
        "Keep the default rethrow policy for code without a documented non-throwing contract",
        "Keep raw personal data, credentials, tokens, and sensitive identifiers out of diagnostics",
        "The returned cause must remain accurate when Debug output is disabled",
    ):
        assert required in rule, required
    bad = _labelled_powershell(cause, "**Non-Compliant**")
    helper = _labelled_powershell(cause, "**Compliant**")
    tests = _labelled_powershell(cause, "**Test pattern**")
    assert "} catch {\n    return 'MissingItem'" in bad
    assert "[void](Get-Item -LiteralPath $Path -ErrorAction Stop)" in helper
    assert re.findall(r"^\s+return '([^']+)'", helper, re.MULTILINE) == [
        "Available",
        "MissingItem",
        "ReadFailed",
        "ReadFailed",
        "Failed",
    ]
    for exception in (
        "System.Management.Automation.ItemNotFoundException",
        "System.UnauthorizedAccessException",
        "System.IO.IOException",
    ):
        assert f"}} catch [{exception}] {{" in helper
    assert "Write-Debug 'Get-Item failed with UnauthorizedAccessException.'" in helper
    assert "$_.Exception.GetType().FullName" in helper
    assert "$_.Exception.Message" not in helper
    assert tests.count("    It '") == 5
    assert "Mock Get-Item { throw [System.InvalidOperationException]::new('unexpected') }" in tests
    assert (
        "($arrRecords -join [Environment]::NewLine) | Should -Not -Match ([regex]::Escape($strSensitiveFixture))"
        in tests
    )
    default = _guide_between(
        modern, "\n#### Default Pattern: `Write-Debug` + `throw`\n", "\n#### Rethrow Anti-Pattern\n"
    )
    assert (
        "Use this pattern unless the function is a non-throwing wrapper with a documented contract"
        in default
    )
    assert "    } finally {\n        throw\n" in default


def test_powershell_cause_specific_contract_and_examples() -> None:
    """The actual receiver contains the complete rule and both distinct outcomes."""
    _check_cause_specific_catches(_powershell_guide())


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("that cause **MUST** be supported", "that cause **MAY** be supported"),
        (
            "Check the exception type or a documented `FullyQualifiedErrorId`",
            "Guess from the message",
        ),
        ("The operation and item named by the result **MUST** match", "The result **MAY** match"),
        ("Use a narrow `try` block when other calls", "Use any `try` block when other calls"),
        (
            "Avoid localized message text and a second query",
            "Use localized message text and a second query",
        ),
        (
            "Other errors **MUST** produce a truthful result",
            "Other errors **MAY** produce a truthful result",
        ),
        (
            "They **MAY** share a generic failure result",
            "They **MUST NOT** share a generic failure result",
        ),
        ("Keep the default rethrow policy", "Remove the default rethrow policy"),
        (
            "Keep raw personal data, credentials, tokens, and sensitive identifiers out of diagnostics",
            "Print raw diagnostics",
        ),
        (
            "The returned cause must remain accurate when Debug output is disabled",
            "The returned cause depends on Debug",
        ),
        ("catch [System.Management.Automation.ItemNotFoundException]", "catch"),
        ("catch [System.UnauthorizedAccessException]", "catch [System.Exception]"),
        ("catch [System.IO.IOException]", "catch [System.Exception]"),
        ("return 'ReadFailed'", "return 'MissingItem'"),
        ("return 'Failed'", "return 'MissingItem'"),
        ("Get-Item -LiteralPath $Path -ErrorAction Stop", "Get-Item -LiteralPath $Path"),
        (
            "Write-Debug 'Get-Item failed with UnauthorizedAccessException.'",
            "Write-Debug $_.Exception.Message",
        ),
        (
            "Should -Not -Match ([regex]::Escape($strSensitiveFixture))",
            "Should -Not -BeNullOrEmpty",
        ),
    ],
)
def test_powershell_cause_specific_controls_reject_regressions(old: str, new: str) -> None:
    """Reject weakened attribution, false absence, raw diagnostics and vacuous privacy checks."""
    document = _powershell_guide()
    _check_cause_specific_catches(document)
    heading = "\n#### Cause-Specific Results in Non-Throwing Catches\n"
    prefix, section = document.split(heading, 1)
    cause, following = section.split(
        "<!-- RATIONALE: cause-specific-results-in-non-throwing-catches -->", 1
    )
    assert old in cause and old != new
    changed = (
        prefix
        + heading
        + cause.replace(old, new)
        + "<!-- RATIONALE: cause-specific-results-in-non-throwing-catches -->"
        + following
    )
    with pytest.raises(AssertionError):
        _check_cause_specific_catches(changed)
