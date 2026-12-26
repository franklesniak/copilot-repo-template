"""Exercise first-adoption quality-debt report helpers."""

from __future__ import annotations

import errno
import hashlib
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

from tests._bounded_subprocess import run_test_command
from tests._pytest_compat import pytest

if TYPE_CHECKING:
    from pytest import CaptureFixture

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "first_adoption_quality_reports.py"
SCRIPT_DIR = SCRIPT_PATH.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

quality_reports = cast(Any, importlib.import_module("first_adoption_quality_reports"))


@pytest.fixture(autouse=True)
def _isolate_git_configuration(monkeypatch: Any) -> None:
    """Exclude host Git settings from fixture and report subprocesses."""
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    monkeypatch.delenv("GIT_CONFIG", raising=False)


def _checked_report_fixture(tmp_path: Path, host: str, mode: str) -> tuple[Path, str]:
    """Build an actual designated CI path and native junction where requested."""
    root = tmp_path / "repo"
    root.mkdir()
    relative = (
        ".github/workflows/powershell-ci.yml"
        if host == "github"
        else ".azuredevops/pipelines/powershell-ci.yml"
    )
    parts = Path(relative).parts
    if mode == "ordinary":
        data = root / parts[0]
    else:
        if sys.platform != "win32":
            pytest.skip("Windows directory junction qualification")
        data = (tmp_path if mode in {"outside", "dangling"} else root) / "data"
    if mode != "dangling":
        target = data.joinpath(*parts[1:])
        target.parent.mkdir(parents=True)
        target.write_bytes(b"\xef\xbb\xbfname: boundary\r\njobs: {}\r\n")
    if mode != "ordinary":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(root / parts[0]), str(data)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if result.returncode:
            pytest.skip(f"Directory junction unavailable: exit {result.returncode}")
        assert (root / parts[0]).is_junction()
    return root, relative


def _invoke_designated_report(root: Path, host: str) -> tuple[str, ...]:
    """Invoke the actual host-specific guidance route rather than a copied loader."""
    function = (
        quality_reports.github_actions_opt_in_guidance
        if host == "github"
        else quality_reports.azure_pipelines_opt_in_guidance
    )
    return cast(
        tuple[str, ...], function(root, recommend_first_adoption=True, has_blocking_findings=False)
    )


@pytest.mark.parametrize("host", ["github", "azure"])
@pytest.mark.parametrize("mode", ["ordinary", "contained", "outside", "dangling", "unverifiable"])
def test_designated_report_input_boundary(
    tmp_path: Path, monkeypatch: Any, host: str, mode: str
) -> None:
    """Both real production call sites enforce their own designated read boundary."""
    root, relative = _checked_report_fixture(tmp_path, host, mode)
    provider = quality_reports.installed_ci_input_provider()
    original_target = provider._contained_input_target
    original_loader = quality_reports.load_ci_yaml_mapping
    reached: list[str] = []
    observations: list[Any] = []

    def unverifiable(trusted: Path, path: Path) -> Path:
        if path.is_junction():
            reached.append("junction-proof")
            raise PermissionError("injected unverifiable target")
        return cast(Path, original_target(trusted, path))

    def observe(repo: Path, path: str, **kwargs: Any) -> Any:
        assert path == relative and kwargs["checked_fixed_input"] is True
        result = original_loader(repo, path, **kwargs)
        observations.append(result)
        return result

    if mode == "unverifiable":
        monkeypatch.setattr(provider, "_contained_input_target", unverifiable)
    if mode not in {"ordinary", "contained"}:

        def forbidden(*args: object, **kwargs: object) -> None:
            reached.append("read")
            raise AssertionError("Refused report input reached content acquisition")

        monkeypatch.setattr(provider.os, "fdopen", forbidden)
    monkeypatch.setattr(quality_reports, "load_ci_yaml_mapping", observe)
    _invoke_designated_report(root, host)
    assert len(observations) == 1
    document, notes = observations[0]
    if mode in {"ordinary", "contained"}:
        assert document == {"name": "boundary", "jobs": {}} and notes == ()
    else:
        assert document is None and len(notes) == 1
        assert relative in notes[0] and "manual review" in notes[0]
        assert str(tmp_path) not in notes[0]
        assert reached == (["junction-proof"] if mode == "unverifiable" else [])


@pytest.mark.parametrize("host", ["github", "azure"])
@pytest.mark.parametrize(
    "format_case", ["invalid-utf8", "malformed", "merge", "unsupported-merge", "absent"]
)
def test_designated_report_format_compatibility(
    tmp_path: Path, monkeypatch: Any, host: str, format_case: str
) -> None:
    """Both actual checked report routes preserve format and absence outcomes."""
    root, relative = _checked_report_fixture(tmp_path, host, "ordinary")
    path = root / relative
    merge = (
        "<<: {<<: [{jobs: {review: {runs-on: ubuntu-latest}}}, "
        "{jobs: {build: {runs-on: windows-latest}}}]}\n"
    )
    if format_case == "absent":
        path.unlink()
    else:
        data = {
            "invalid-utf8": b"\xff\xfe not valid utf-8",
            "malformed": b"[",
            "merge": merge.encode("utf-8"),
            "unsupported-merge": merge.encode("utf-8"),
        }
        path.write_bytes(data[format_case])
    if format_case == "unsupported-merge":
        monkeypatch.setattr(quality_reports.yaml, "__version__", "unverified")
    original_loader = quality_reports.load_ci_yaml_mapping
    observations: list[Any] = []

    def observe(repo: Path, selected: str, **kwargs: Any) -> Any:
        assert selected == relative and kwargs["checked_fixed_input"] is True
        result = original_loader(repo, selected, **kwargs)
        observations.append(result)
        return result

    monkeypatch.setattr(quality_reports, "load_ci_yaml_mapping", observe)
    _invoke_designated_report(root, host)
    assert len(observations) == 1
    document, notes = observations[0]
    if format_case == "absent":
        assert document is None and notes == ()
    elif format_case == "merge":
        assert document == {"jobs": {"review": {"runs-on": "ubuntu-latest"}}}
        assert notes == ()
    else:
        assert document is None and len(notes) == 1
        platform = "GitHub Actions" if host == "github" else "Azure Pipelines"
        if format_case == "unsupported-merge":
            assert "unsupported PyYAML" in notes[0]
            assert relative in notes[0] and "manual review" in notes[0]
        else:
            invalid_kind = "UTF-8" if format_case == "invalid-utf8" else "YAML"
            assert notes == (
                f"{platform}: {relative} is not valid {invalid_kind}; manual review is required.",
            )
        assert str(tmp_path) not in notes[0]


@pytest.mark.parametrize("host", ["github", "azure"])
def test_generic_report_loader_keeps_legacy_parent_junction_behavior(
    tmp_path: Path, monkeypatch: Any, host: str
) -> None:
    """A fixed filename alone does not select a new policy for generic calls."""
    root, relative = _checked_report_fixture(tmp_path, host, "contained")

    def forbidden() -> None:
        raise AssertionError("Legacy generic acquisition selected the checked provider")

    monkeypatch.setattr(quality_reports, "installed_ci_input_provider", forbidden)
    assert quality_reports.load_ci_yaml_mapping(root, relative, platform_name="Legacy") == (
        {"name": "boundary", "jobs": {}},
        (),
    )


def test_checked_report_route_refuses_undesignated_path(tmp_path: Path) -> None:
    """The explicit selector cannot designate another existing file."""
    (tmp_path / "other.yml").write_text("jobs: {}\n", encoding="utf-8")
    document, notes = quality_reports.load_ci_yaml_mapping(
        tmp_path, "other.yml", platform_name="Generic", checked_fixed_input=True
    )
    assert document is None and len(notes) == 1 and "Not a designated" in notes[0]
    assert quality_reports.load_ci_yaml_mapping(
        tmp_path, "absent.yml", platform_name="Generic"
    ) == (None, ())


@pytest.mark.parametrize("host", ["github", "azure"])
@pytest.mark.parametrize(
    "fault", ["identity", "unavailable-id", "outside-final", "unavailable-final"]
)
def test_designated_report_opened_proof_is_reached(
    tmp_path: Path, monkeypatch: Any, host: str, fault: str
) -> None:
    """Each production report path refuses opened-proof failure before reading."""
    root, relative = _checked_report_fixture(tmp_path, host, "ordinary")
    outside = tmp_path / "same-object.yml"
    os.link(root / relative, outside)
    provider = quality_reports.installed_ci_input_provider()
    native_fstat = os.fstat
    original_loader = quality_reports.load_ci_yaml_mapping
    observations: list[Any] = []
    reached: list[str] = []

    def changed_identity(descriptor: int) -> os.stat_result:
        reached.append("identity")
        values = list(native_fstat(descriptor))
        values[1] = 0 if fault == "unavailable-id" else values[1] + 1
        return os.stat_result(values)

    def final_path(descriptor: int) -> Path:
        reached.append("final")
        if fault == "unavailable-final":
            raise PermissionError("injected unavailable opened path")
        return outside

    def forbidden(*args: object, **kwargs: object) -> None:
        reached.append("read")
        raise AssertionError("Report content acquisition preceded opened proof")

    def observe(repo: Path, path: str, **kwargs: Any) -> Any:
        assert path == relative and kwargs["checked_fixed_input"] is True
        result = original_loader(repo, path, **kwargs)
        observations.append(result)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(provider.os, "fdopen", forbidden)
        patch.setattr(quality_reports, "load_ci_yaml_mapping", observe)
        if fault in {"identity", "unavailable-id"}:
            patch.setattr(provider.os, "fstat", changed_identity)
        else:
            patch.setattr(provider, "_opened_input_final_path", final_path)
        _invoke_designated_report(root, host)
    assert reached == (["identity"] if fault in {"identity", "unavailable-id"} else ["final"])
    assert len(observations) == 1
    document, notes = observations[0]
    assert document is None and len(notes) == 1
    assert relative in notes[0] and "manual review" in notes[0] and str(tmp_path) not in notes[0]


def _patch_report_child(
    monkeypatch: Any,
    executable: str,
    *,
    stdout: bytes,
    stderr: bytes = b"",
    status: int = 0,
) -> None:
    """Substitute a synthetic child while retaining the real byte-capture path."""
    run_capture_bytes = quality_reports._run_capture_bytes
    child = (
        "import sys; "
        "sys.stdout.buffer.write(bytes.fromhex(sys.argv[1])); "
        "sys.stderr.buffer.write(bytes.fromhex(sys.argv[2])); "
        "sys.exit(int(sys.argv[3]))"
    )

    def run_child(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if command[0] == executable:
            command = (sys.executable, "-c", child, stdout.hex(), stderr.hex(), str(status))
        return cast(
            subprocess.CompletedProcess[bytes],
            run_capture_bytes(command, repo_root, env=env, input=input),
        )

    monkeypatch.setattr(quality_reports, "_run_capture_bytes", run_child)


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


def _write_text(repo_root: Path, relative_path: str, text: str = "content\n") -> None:
    """Write a UTF-8 fixture file."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_bytes(repo_root: Path, relative_path: str, data: bytes) -> None:
    """Write a binary fixture file."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _init_repo(repo_root: Path) -> None:
    """Initialize a fixture Git repository."""
    _run_git(repo_root, "init")
    _run_git(repo_root, "config", "user.email", "test@example.invalid")
    _run_git(repo_root, "config", "user.name", "Test User")


def _write_powershell_report_prerequisites(repo_root: Path) -> None:
    """Write the helper files required before the report invokes the runner."""
    _write_text(repo_root, ".github/linting/PSScriptAnalyzerSettings.psd1", "@{}\n")
    _write_text(
        repo_root,
        "src/tools/Resolve-PSScriptAnalyzerCandidate.ps1",
        "function Resolve-PSScriptAnalyzerCandidate {}\n",
    )
    _write_text(
        repo_root,
        "src/tools/Resolve-PSScriptAnalyzerGate.ps1",
        "function Resolve-PSScriptAnalyzerGate {}\n",
    )


def _candidate_summary(
    repo_root: Path,
    *,
    selected: Sequence[Mapping[str, object]] | None = None,
    policy_excluded: Sequence[Mapping[str, object]] | None = None,
    unsafe: Sequence[Mapping[str, object]] | None = None,
) -> dict[str, object]:
    """Build a composite candidate summary payload."""
    selected_records = list(selected or [])
    policy_excluded_records = list(policy_excluded or [])
    unsafe_records = list(unsafe or [])
    if selected is None and not policy_excluded_records and not unsafe_records:
        selected_records = [
            {
                "CandidateFullName": str(repo_root / "src" / "sample.ps1"),
                "RepositoryRelativePath": "src/sample.ps1",
                "EscapedAnalyzerPath": str(repo_root / "src" / "sample.ps1"),
                "OutcomeCategory": "selected",
                "ReasonCode": "Selected",
            }
        ]
    return {
        "Selected": selected_records,
        "PolicyExcluded": policy_excluded_records,
        "Unsafe": unsafe_records,
        "SummaryCounts": {
            "Selected": len(selected_records),
            "PolicyExcluded": len(policy_excluded_records),
            "Unsafe": len(unsafe_records),
        },
    }


def _gate_payload(
    *,
    findings: Sequence[Mapping[str, object]] = (),
    should_fail: bool = False,
    recommended_mode: str = "strict",
) -> dict[str, object]:
    """Build a valid structured Gate payload."""
    return {
        "Status": "ok",
        "Mode": "first-adoption",
        "ShouldFail": should_fail,
        "RecommendedMode": recommended_mode,
        "SummaryLines": [
            "PSScriptAnalyzer gate mode: first-adoption.",
            "Result: pass.",
        ],
        "IssueReadyMarkdown": [
            "## PSScriptAnalyzer First-Adoption Debt Cleanup",
            "",
        ],
        "Findings": list(findings),
    }


def _write_retained_powershell_ci_surfaces(repo_root: Path) -> tuple[str, str]:
    """Write retained GitHub Actions and Azure Pipelines analyzer surfaces."""
    github_workflow = (
        "name: PowerShell CI\n"
        "on:\n"
        "  push:\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  powershell-lint:\n"
        "    runs-on: ubuntu-latest\n"
        "    env:\n"
        "      PSSCRIPTANALYZER_GATE_MODE: strict\n"
        "    steps:\n"
        "      - name: Run PSScriptAnalyzer\n"
        "        shell: pwsh\n"
        "        run: |\n"
        "          $gateResult = Resolve-PSScriptAnalyzerGate `\n"
        "            -Mode $env:PSSCRIPTANALYZER_GATE_MODE `\n"
        "            -AnalyzerFinding @()\n"
    )
    azure_pipeline = (
        "parameters:\n"
        "  - name: gateMode\n"
        "    type: string\n"
        '    default: "strict"\n'
        "jobs:\n"
        "  - job: lint\n"
        "    variables:\n"
        '      PSSCRIPTANALYZER_GATE_MODE: "${{ parameters.gateMode }}"\n'
        "    steps:\n"
        "      - task: PowerShell@2\n"
        "        inputs:\n"
        '          targetType: "inline"\n'
        "          script: |\n"
        "            $gateResult = Resolve-PSScriptAnalyzerGate `\n"
        "              -Mode $env:PSSCRIPTANALYZER_GATE_MODE `\n"
        "              -AnalyzerFinding @()\n"
    )
    _write_text(repo_root, ".github/workflows/powershell-ci.yml", github_workflow)
    _write_text(repo_root, ".azuredevops/pipelines/powershell-ci.yml", azure_pipeline)
    return github_workflow, azure_pipeline


def test_quality_file_discovery_supports_tracked_only_and_ignored_controls(
    tmp_path: Path,
) -> None:
    """Report discovery defaults to tracked plus untracked non-ignored files."""
    _init_repo(tmp_path)
    _write_text(tmp_path, ".gitignore", "ignored.txt\n")
    _write_text(tmp_path, "tracked.txt")
    _write_text(tmp_path, "untracked.txt")
    _write_text(tmp_path, "ignored.txt")
    _run_git(tmp_path, "add", ".gitignore", "tracked.txt")

    default_collection = quality_reports.collect_git_files(tmp_path)
    tracked_collection = quality_reports.collect_git_files(tmp_path, tracked_only=True)
    ignored_collection = quality_reports.collect_git_files(tmp_path, include_ignored=True)

    assert default_collection.files == (".gitignore", "tracked.txt", "untracked.txt")
    assert tracked_collection.files == (".gitignore", "tracked.txt")
    assert ignored_collection.files == (
        ".gitignore",
        "ignored.txt",
        "tracked.txt",
        "untracked.txt",
    )


def test_line_ending_report_inventories_endings_and_normalization_risk(
    tmp_path: Path,
) -> None:
    """Line-ending reports detect CRLF/LF/mixed files and LF-normalization risk."""
    _init_repo(tmp_path)
    _write_bytes(tmp_path, ".gitattributes", b"*.md text eol=lf\n")
    _write_bytes(tmp_path, "tracked-crlf.md", b"one\r\ntwo\r\n")
    _write_bytes(tmp_path, "untracked-lf.md", b"one\ntwo\n")
    _write_bytes(tmp_path, "mixed.md", b"one\r\ntwo\n")
    _run_git(tmp_path, "add", ".gitattributes", "tracked-crlf.md")

    report = quality_reports.build_line_ending_report(tmp_path)

    assert report.counts["crlf"] == 1
    assert report.counts["lf"] == 2
    assert report.counts["mixed"] == 1
    assert report.normalization_risk_paths == ("mixed.md", "tracked-crlf.md")


def test_path_reference_report_catches_case_mismatch(tmp_path: Path) -> None:
    """Path-reference reports catch mismatches hidden on case-insensitive file systems."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "CSV/data.csv")
    _write_text(tmp_path, "README.md", "See [data](Csv/data.csv).\n")

    report = quality_reports.build_path_reference_report(tmp_path)

    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.rule_id == quality_reports.PATH_REFERENCE_CASE_MISMATCH_RULE
    assert finding.literal == "Csv/data.csv"
    assert finding.matched_path == "CSV/data.csv"


def test_path_reference_report_scans_only_documented_surfaces(tmp_path: Path) -> None:
    """Files outside the documented surface set are not scanned."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "CSV/data.csv")
    _write_text(tmp_path, "notes.txt", "See Csv/data.csv.\n")

    report = quality_reports.build_path_reference_report(tmp_path)

    assert report.scanned_paths == ()
    assert report.findings == ()


def test_path_reference_report_applies_basename_rules_to_each_surface(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Real scan entry point recognizes exact basenames and workflow parent."""
    _init_repo(tmp_path)
    accepted = {
        "docs/..md",
        "docs/GUIDE.MD",
        ".cursor/rules/.local.Mdc",
        ".github/ISSUE_TEMPLATE/..yml",
        ".github/ISSUE_TEMPLATE/BUG.YAML",
        ".github/ISSUE_TEMPLATE/help.MD",
        ".github/workflows/..yml",
        ".github/workflows/CI.yaml",
        ".github/workflows/sub/guide.MD",
        ".pre-commit-config.yaml",
    }
    rejected = {
        "docs/.md",
        "docs/a.md.bak",
        ".github/ISSUE_TEMPLATE/.yml",
        ".github/workflows/CI.YML",
        ".github/workflows/.yml",
        ".github/workflows/sub/ci.yml",
        "other/config.yaml",
        "node_modules/docs/..md",
    }
    for path in accepted | rejected:
        _write_text(tmp_path, path)
    _run_git(tmp_path, "add", ".")

    calls: set[tuple[str, frozenset[str]]] = set()
    original = quality_reports.has_file_extension

    def capture(path: PurePosixPath, extensions: Sequence[str]) -> bool:
        calls.add((path.as_posix(), frozenset(extensions)))
        return bool(original(path, extensions))

    monkeypatch.setattr(quality_reports, "has_file_extension", capture)
    report = quality_reports.build_path_reference_report(tmp_path)

    assert set(report.scanned_paths) == accepted
    assert ("docs/..md", frozenset({".md", ".mdc"})) in calls
    assert (".github/ISSUE_TEMPLATE/..yml", frozenset({".md", ".yml", ".yaml"})) in calls
    assert (".github/workflows/..yml", frozenset({".yml", ".yaml"})) in calls


def test_path_reference_suppression_can_match_rule_path_glob_and_literal_pattern(
    tmp_path: Path,
) -> None:
    """Suppressions can target a rule, source-path glob, and literal regex."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "CSV/data.csv")
    _write_text(tmp_path, "README.md", "See [data](Csv/data.csv).\n")
    _write_text(
        tmp_path,
        ".template-sync/first-adoption/quality-suppressions.json",
        json.dumps(
            {
                "path-reference": {
                    "suppressions": [
                        {
                            "ruleId": "path-reference.case-mismatch",
                            "pathGlob": "*.md",
                            "literalPattern": "^Csv/",
                            "reason": "Fixture intentionally exercises suppression matching.",
                        }
                    ]
                }
            },
            indent=2,
        )
        + "\n",
    )

    report = quality_reports.build_path_reference_report(tmp_path)

    assert report.findings == ()
    assert report.suppressed_count == 1


def test_quality_suppressions_tolerate_leading_utf8_bom(tmp_path: Path) -> None:
    """Downstream-authored suppression files load even with a leading UTF-8 BOM."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "CSV/data.csv")
    _write_text(tmp_path, "README.md", "See [data](Csv/data.csv).\n")
    suppression_document = json.dumps(
        {
            "path-reference": {
                "suppressions": [
                    {
                        "ruleId": "path-reference.case-mismatch",
                        "pathGlob": "*.md",
                        "literalPattern": "^Csv/",
                        "reason": "Fixture exercises BOM-tolerant suppression loading.",
                    }
                ]
            }
        },
        indent=2,
    )
    _write_bytes(
        tmp_path,
        ".template-sync/first-adoption/quality-suppressions.json",
        b"\xef\xbb\xbf" + (suppression_document + "\n").encode("utf-8"),
    )

    report = quality_reports.build_path_reference_report(tmp_path)

    assert report.findings == ()
    assert report.suppressed_count == 1


def test_path_reference_suppression_rejects_unknown_rule_identifier(tmp_path: Path) -> None:
    """Malformed suppression files fail with actionable errors."""
    _init_repo(tmp_path)
    _write_text(
        tmp_path,
        ".template-sync/first-adoption/quality-suppressions.json",
        json.dumps(
            {
                "path-reference": {
                    "suppressions": [
                        {
                            "ruleId": "path-reference.not-real",
                            "reason": "Unknown rule must fail.",
                        }
                    ]
                }
            }
        )
        + "\n",
    )

    with pytest.raises(quality_reports.FirstAdoptionQualityError) as excinfo:
        quality_reports.load_quality_suppressions(
            tmp_path,
            ".template-sync/first-adoption/quality-suppressions.json",
        )

    assert "unknown ruleId" in str(excinfo.value)


def test_quality_suppressions_require_path_reference_section(tmp_path: Path) -> None:
    """Suppression files follow the same required sections as their schema."""
    _init_repo(tmp_path)
    _write_text(
        tmp_path,
        ".template-sync/first-adoption/quality-suppressions.json",
        "{}\n",
    )

    with pytest.raises(quality_reports.FirstAdoptionQualityError) as excinfo:
        quality_reports.load_quality_suppressions(
            tmp_path,
            ".template-sync/first-adoption/quality-suppressions.json",
        )

    assert "path-reference" in str(excinfo.value)


def test_path_reference_suppression_requires_a_selector(tmp_path: Path) -> None:
    """Suppressions cannot accidentally match every path-reference finding."""
    _init_repo(tmp_path)
    _write_text(
        tmp_path,
        ".template-sync/first-adoption/quality-suppressions.json",
        json.dumps(
            {
                "path-reference": {
                    "suppressions": [
                        {
                            "reason": "Reason-only suppressions are too broad.",
                        }
                    ]
                }
            }
        )
        + "\n",
    )

    with pytest.raises(quality_reports.FirstAdoptionQualityError) as excinfo:
        quality_reports.load_quality_suppressions(
            tmp_path,
            ".template-sync/first-adoption/quality-suppressions.json",
        )

    assert "at least one selector" in str(excinfo.value)


def test_markdownlint_report_reports_missing_npm_without_silent_skip(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Missing optional Markdown tooling produces an unavailable state."""
    _write_text(tmp_path, "package.json", '{"scripts":{"lint:md":"markdownlint-cli2 ."}}\n')

    def missing_executable(_name: str) -> None:
        return None

    monkeypatch.setattr(quality_reports.shutil, "which", missing_executable)

    report = quality_reports.build_markdownlint_report(tmp_path)

    assert report.available is False
    assert "npm was not found" in report.message


def test_capture_renders_diagnostics_and_preserves_native_stdin(tmp_path: Path) -> None:
    """A real child preserves stream roles, status, and the prior stdin wire format."""
    child = (
        "import sys; print(sys.stdin.buffer.read().hex(), flush=True); "
        "sys.stdout.buffer.write(bytes.fromhex(sys.argv[1])); "
        "sys.stderr.buffer.write(bytes.fromhex(sys.argv[2])); sys.exit(7)"
    )
    stdin = "café\nsecond\r\nthird\rfourth"
    diagnostic = bytes((0x84, 0x94, 0x81))
    stdout = "entrée ".encode() + diagnostic + b"\r\nnext\rlast"
    stderr = b"avant " + diagnostic + " après\r\n".encode()
    result = quality_reports.run_capture(
        (sys.executable, "-c", child, stdout.hex(), stderr.hex()), tmp_path, input=stdin
    )

    expected_stdin = (
        b"caf\xc3\xa9\r\nsecond\r\r\nthird\rfourth"
        if sys.platform == "win32"
        else b"caf\xc3\xa9\nsecond\r\nthird\rfourth"
    )
    assert result.returncode == 7
    visible = r"\x84\x94\x81"
    assert result.stdout == f"{expected_stdin.hex()}\nentrée {visible}\nnext\nlast"
    assert result.stderr == f"avant {visible} après\n"


def test_capture_reports_missing_child(tmp_path: Path) -> None:
    """A process launch failure remains a controlled report error."""
    missing = str(tmp_path / "missing-report-child")
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="Unable to run"):
        quality_reports.run_capture((missing,), tmp_path)


def test_markdownlint_default_capture_keeps_valid_findings(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The default parser separates valid findings from mixed child output."""
    package = '{"scripts":{"lint:md":"markdownlint-cli2 ."}}\n'
    _write_text(tmp_path, "package.json", package)
    monkeypatch.setattr(quality_reports, "npm_executable", lambda: "synthetic-markdownlint")
    _patch_report_child(
        monkeypatch,
        "synthetic-markdownlint",
        stdout="docs/café.md:1 MD013/line-length First finding\r\n".encode(),
        stderr=(
            b"Unmatched tool output\r\n"
            b"docs/ignored.md:2 MD013/line-length Damaged line \xff\r"
            b"docs/guide.md:3 MD032/blanks-around-lists Second finding\n"
        ),
        status=3,
    )

    report = quality_reports.build_markdownlint_report(tmp_path)

    assert report.return_code == 3
    assert [(finding.path, finding.rule) for finding in report.findings] == [
        ("docs/café.md", "MD013/line-length"),
        ("docs/guide.md", "MD032/blanks-around-lists"),
    ]
    assert report.changed_files == ()
    assert (tmp_path / "package.json").read_text(encoding="utf-8") == package


def test_git_capture_preserves_machine_record_bytes(tmp_path: Path, monkeypatch: Any) -> None:
    """Non-ASCII paths and embedded newlines retain their machine record identity."""
    record = "docs/café\r\nnotes.md\0docs/second.md\0"
    raw_record = record.encode("utf-8")
    _patch_report_child(monkeypatch, "git", stdout=raw_record, stderr=b"diagnostic \xff")

    args = ("ls-files", "-z")
    assert quality_reports.git_capture_bytes(tmp_path, args) == raw_record
    assert quality_reports.git_capture(tmp_path, args) == record


def test_git_text_capture_rejects_non_utf8_records(tmp_path: Path, monkeypatch: Any) -> None:
    """Malformed input fails before the machine record reaches a text consumer."""
    _patch_report_child(monkeypatch, "git", stdout=b"notes/\xff.md\0")
    with pytest.raises(
        quality_reports.FirstAdoptionQualityError, match="not valid UTF-8"
    ) as caught:
        quality_reports.git_capture(tmp_path, ("ls-files", "-z"))
    assert isinstance(caught.value.__cause__, UnicodeDecodeError)


@pytest.mark.parametrize("stream", ["stderr", "stdout"])
def test_git_capture_preserves_failed_child_diagnostics(
    tmp_path: Path, monkeypatch: Any, stream: str
) -> None:
    """A failed command prefers stderr and accepts stdout as its diagnostic fallback."""
    diagnostic = b"child diagnostic \x84"
    stdout = diagnostic if stream == "stdout" else b"secondary diagnostic"
    stderr = diagnostic if stream == "stderr" else b""
    _patch_report_child(monkeypatch, "git", stdout=stdout, stderr=stderr, status=1)
    with pytest.raises(quality_reports.FirstAdoptionQualityError) as caught:
        quality_reports.git_capture_bytes(tmp_path, ("ls-files", "-z"))
    assert str(caught.value) == r"Unable to inspect repository with git: child diagnostic \x84"


def test_git_capture_reports_launch_failure(tmp_path: Path, monkeypatch: Any) -> None:
    """An unavailable Git child reaches the existing domain error boundary."""

    def unavailable(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("synthetic Git launcher unavailable")

    monkeypatch.setattr(quality_reports.subprocess, "run", unavailable)
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="Unable to run.*git"):
        quality_reports.git_capture_bytes(tmp_path, ("ls-files", "-z"))


def test_markdownlint_output_parser_records_rule_and_file_counts() -> None:
    """Markdownlint text output is parsed into reportable findings."""
    output = "\n".join(
        [
            "README.md:10:81 MD013/line-length Line length [Expected: 80]",
            "docs/guide.md:3 MD032/blanks-around-lists Lists should be surrounded by blank lines",
            "docs/café.md:3:17 error MD047/single-trailing-newline Missing final newline",
            "notes.md:12 warning MD013/line-length Line length",
            "ignored.md:1 info MD013/line-length Unrecognized tool text",
            "",
        ]
    )

    findings = quality_reports.parse_markdownlint_findings(output)

    assert [finding.rule for finding in findings] == [
        "MD013/line-length",
        "MD032/blanks-around-lists",
        "MD047/single-trailing-newline",
        "MD013/line-length",
    ]
    assert [finding.path for finding in findings] == [
        "README.md",
        "docs/guide.md",
        "docs/café.md",
        "notes.md",
    ]


def test_markdownlint_fixer_reports_changed_files(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Markdown fixer mode reports files changed after the fixer command."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "package.json", '{"scripts":{"lint:md":"markdownlint-cli2 ."}}\n')
    _write_text(tmp_path, "README.md", "# Title\n")
    _run_git(tmp_path, "add", "package.json", "README.md")
    _run_git(tmp_path, "commit", "-m", "initial")
    monkeypatch.setattr(quality_reports, "npm_executable", lambda: "npm")

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del env
        (repo_root / "README.md").write_text("# Title\n\nBody\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    report = quality_reports.build_markdownlint_report(
        tmp_path,
        fix=True,
        runner=fake_runner,
    )

    assert report.available is True
    assert report.changed_files == ("README.md",)


def test_decode_git_nul_paths_preserves_crlf_inside_record() -> None:
    """Raw Git path decoding preserves valid CR/LF bytes inside path records."""
    output = b"src/line\r\nbreak.ps1\0"

    paths = quality_reports.decode_git_nul_paths(output)

    assert paths == ("src/line\r\nbreak.ps1",)


def test_decode_git_nul_paths_rejects_undecodable_record() -> None:
    """Undecodable Git path bytes fail with a manual-review diagnostic."""
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="not valid UTF-8"):
        quality_reports.decode_git_nul_paths(b"src/bad-\xff.ps1\0")


def test_decode_git_nul_paths_rejects_empty_record() -> None:
    """Empty NUL-delimited records fail closed instead of being silently skipped."""
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="empty NUL-delimited"):
        quality_reports.decode_git_nul_paths(b"src/a.ps1\0\0src/b.ps1\0")


def test_collect_powershell_candidate_paths_uses_analyzer_suffixes_case_insensitively(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PowerShell report discovery uses the same analyzer input suffix family."""
    _init_repo(tmp_path)
    _write_text(tmp_path, ".github/linting/PSScriptAnalyzerSettings.psd1")
    _write_text(tmp_path, "src/Script.PS1")
    _write_text(tmp_path, "src/Module.PSM1")
    _write_text(tmp_path, "src/Data.PSD1")
    _write_text(tmp_path, "src/readme.txt")
    _write_text(tmp_path, "scripts/..ps1")
    _write_text(tmp_path, "scripts/A.PSM1")
    _write_text(tmp_path, "scripts/.psd1")
    calls: set[str] = set()
    original = quality_reports.has_file_extension

    def capture(path: PurePosixPath, extensions: Sequence[str]) -> bool:
        calls.add(path.as_posix())
        return bool(original(path, extensions))

    monkeypatch.setattr(quality_reports, "has_file_extension", capture)

    candidates = quality_reports.collect_powershell_candidate_paths(tmp_path)

    assert set(candidates) == {
        ".github/linting/PSScriptAnalyzerSettings.psd1",
        "src/Script.PS1",
        "src/Module.PSM1",
        "src/Data.PSD1",
        "scripts/..ps1",
        "scripts/A.PSM1",
    }
    assert quality_reports.powershell_files((r"scripts\..ps1",)) == (r"scripts\..ps1",)
    assert {"scripts/..ps1", "scripts/A.PSM1", "scripts/.psd1"} <= calls


@pytest.mark.upstream_template_only
def test_report_suffix_policy_matches_shared_helper() -> None:
    """The Python report and PowerShell helper expose the same analyzer suffix set."""
    executable = quality_reports.powershell_executable()
    if not isinstance(executable, str):
        pytest.skip("PowerShell is not available")

    result = subprocess.run(
        [
            executable,
            "-NoProfile",
            "-Command",
            (
                "$ErrorActionPreference = 'Stop'; "
                ". './src/tools/Resolve-PSScriptAnalyzerCandidate.ps1'; "
                "Get-PSScriptAnalyzerCandidateAllowedExtension | ConvertTo-Json -Compress"
            ),
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr

    helper_suffixes = json.loads(result.stdout)
    assert set(helper_suffixes) == quality_reports.PSSCRIPTANALYZER_CANDIDATE_SUFFIXES


def test_candidate_summary_lines_escape_human_facing_crlf() -> None:
    """Candidate summaries preserve structure but render paths on one line."""
    lines = quality_reports.candidate_summary_lines(
        {
            "Selected": [],
            "PolicyExcluded": [
                {
                    "CandidateFullName": "/repo/.github/linting/PSScriptAnalyzerSettings.psd1",
                    "RepositoryRelativePath": ".github/linting/PSScriptAnalyzerSettings.psd1",
                    "OutcomeCategory": "policy-excluded",
                    "ReasonCode": "AnalyzerSettingsFile",
                },
                {
                    "CandidateFullName": "/repo/node_modules/.bin/tool.ps1",
                    "RepositoryRelativePath": "node_modules/.bin/tool.ps1",
                    "OutcomeCategory": "policy-excluded",
                    "ReasonCode": "NodeModulesSegment",
                },
            ],
            "Unsafe": [
                {
                    "CandidateFullName": "/repo/src/line\r\nbreak.ps1",
                    "RepositoryRelativePath": "src/line\r\nbreak.ps1",
                    "OutcomeCategory": "unsafe",
                    "ReasonCode": "MissingTarget",
                }
            ],
            "SummaryCounts": {
                "Selected": 0,
                "PolicyExcluded": 2,
                "Unsafe": 1,
            },
        }
    )

    assert "node_modules/.bin/tool.ps1" in "\n".join(lines)
    assert (
        "Policy-excluded reason counts: AnalyzerSettingsFile (1); NodeModulesSegment (1)." in lines
    )
    assert "src/line\\r\\nbreak.ps1" in "\n".join(lines)
    assert all("\r" not in line and "\n" not in line for line in lines)


def test_powershell_report_parses_injected_runner_output(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """The PowerShell report sends stdin candidates and parses composite JSON."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/café.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    captured_input = ""

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal captured_input
        assert env is None
        captured_input = input or ""
        payload = json.dumps(
            {
                "Gate": _gate_payload(),
                "Candidates": {
                    "Selected": [
                        {
                            "CandidateFullName": str(repo_root / "src" / "café.ps1"),
                            "RepositoryRelativePath": "src/café.ps1",
                            "EscapedAnalyzerPath": str(repo_root / "src" / "café.ps1"),
                            "OutcomeCategory": "selected",
                            "ReasonCode": "Selected",
                        }
                    ],
                    "PolicyExcluded": [],
                    "Unsafe": [],
                    "SummaryCounts": {
                        "Selected": 1,
                        "PolicyExcluded": 0,
                        "Unsafe": 0,
                    },
                },
            }
        )
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    report = quality_reports.build_powershell_report(tmp_path, runner=fake_runner)

    assert report.available is True
    assert report.summary_lines == (
        "PSScriptAnalyzer gate mode: first-adoption.",
        "Result: pass.",
    )
    assert report.issue_ready_markdown == (
        "## PSScriptAnalyzer First-Adoption Debt Cleanup",
        "",
    )
    assert report.candidate_summary_lines == (
        "PSScriptAnalyzer candidates: 1 selected; 0 policy-excluded; 0 unsafe.",
    )
    assert report.analyzer_debt_records == ()
    assert report.opt_in_guidance_lines == ()
    assert "café" in captured_input
    assert "\\u00e9" not in captured_input
    assert {"RepositoryRelativePath": "src/café.ps1"} in json.loads(captured_input)


def test_powershell_report_surfaces_settings_policy_exclusion(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """The report sends the settings file to the helper and renders its exclusion reason."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/module.psm1", "function Get-Sample {}\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    captured_input = ""

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal captured_input
        del env
        captured_input = input or ""
        payload = json.dumps(
            {
                "Gate": _gate_payload(),
                "Candidates": _candidate_summary(
                    repo_root,
                    selected=[
                        {
                            "CandidateFullName": str(repo_root / "src" / "module.psm1"),
                            "RepositoryRelativePath": "src/module.psm1",
                            "EscapedAnalyzerPath": str(repo_root / "src" / "module.psm1"),
                            "OutcomeCategory": "selected",
                            "ReasonCode": "Selected",
                        }
                    ],
                    policy_excluded=[
                        {
                            "CandidateFullName": str(
                                repo_root / ".github" / "linting" / "PSScriptAnalyzerSettings.psd1"
                            ),
                            "RepositoryRelativePath": (
                                ".github/linting/PSScriptAnalyzerSettings.psd1"
                            ),
                            "OutcomeCategory": "policy-excluded",
                            "ReasonCode": "AnalyzerSettingsFile",
                        }
                    ],
                ),
            }
        )
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    report = quality_reports.build_powershell_report(tmp_path, runner=fake_runner)

    assert {"RepositoryRelativePath": "src/module.psm1"} in json.loads(captured_input)
    assert {
        "RepositoryRelativePath": ".github/linting/PSScriptAnalyzerSettings.psd1"
    } in json.loads(captured_input)
    assert report.candidate_summary_lines == (
        "PSScriptAnalyzer candidates: 1 selected; 1 policy-excluded; 0 unsafe.",
        "Policy-excluded reason counts: AnalyzerSettingsFile (1).",
        (
            "Policy-excluded candidates: 1 (examples: "
            ".github/linting/PSScriptAnalyzerSettings.psd1)."
        ),
    )


def test_powershell_report_emits_debt_records_and_opt_in_guidance(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Warning-only first adoption findings produce debt records and manual guidance."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    github_workflow, azure_pipeline = _write_retained_powershell_ci_surfaces(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    finding = {
        "Severity": "Warning",
        "RuleName": "PSAvoidUsingWriteHost",
        "Message": "Avoid Write-Host.",
        "ScriptPath": "src/sample.ps1",
        "Line": 7,
        "Column": 5,
        "TrackedDebt": True,
    }

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del env, input
        payload = json.dumps(
            {
                "Gate": _gate_payload(
                    findings=[finding],
                    recommended_mode="first-adoption",
                ),
                "Candidates": _candidate_summary(repo_root),
            }
        )
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    report = quality_reports.build_powershell_report(tmp_path, runner=fake_runner)
    stdout = io.StringIO()
    quality_reports.print_powershell_report(report, stdout=stdout)

    output = stdout.getvalue()
    assert report.analyzer_debt_records == (
        quality_reports.PowerShellAnalyzerDebtRecord(
            rule_name="PSAvoidUsingWriteHost",
            severity="Warning",
            normalized_path="src/sample.ps1",
            line=7,
            column=5,
            message="Avoid Write-Host.",
        ),
    )
    assert "Analyzer debt records for manual tracking" in output
    assert "Owner: <owner>; expected removal date: <YYYY-MM-DD>" in output
    assert "src/sample.ps1:7:5 [Warning] PSAvoidUsingWriteHost" in output
    assert "Non-mutating first-adoption opt-in guidance" in output
    assert ".github/workflows/powershell-ci.yml `jobs.powershell-lint.env" in output
    assert ".azuredevops/pipelines/powershell-ci.yml `parameters[gateMode].default`" in output
    assert "manually set .github/workflows/powershell-ci.yml" in output
    assert "manually set .azuredevops/pipelines/powershell-ci.yml" in output
    assert "runtime overrides" in output
    assert "queued-run parameters" in output
    assert "Resolve-PSScriptAnalyzerGate -Mode $env:PSSCRIPTANALYZER_GATE_MODE" in output
    assert (tmp_path / ".github/workflows/powershell-ci.yml").read_text(
        encoding="utf-8"
    ) == github_workflow
    assert (tmp_path / ".azuredevops/pipelines/powershell-ci.yml").read_text(
        encoding="utf-8"
    ) == azure_pipeline


def test_powershell_report_keeps_debt_records_separate_from_blocking_errors(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Error findings remain blocking while tracked Warning debt is still recorded."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    _write_retained_powershell_ci_surfaces(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    findings = [
        {
            "Severity": "Error",
            "RuleName": "PSParserError",
            "Message": "A parser error remains blocking.",
            "ScriptPath": "src/sample.ps1",
            "Line": 1,
            "Column": 1,
            "TrackedDebt": False,
        },
        {
            "Severity": "Warning",
            "RuleName": "PSAvoidUsingWriteHost",
            "Message": "Avoid Write-Host.",
            "ScriptPath": "src/sample.ps1",
            "Line": 8,
            "Column": 3,
            "TrackedDebt": True,
        },
    ]

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del env, input
        payload = json.dumps(
            {
                "Gate": _gate_payload(
                    findings=findings,
                    should_fail=True,
                    recommended_mode="strict",
                ),
                "Candidates": _candidate_summary(repo_root),
            }
        )
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    report = quality_reports.build_powershell_report(tmp_path, runner=fake_runner)

    assert [record.rule_name for record in report.analyzer_debt_records] == [
        "PSAvoidUsingWriteHost"
    ]
    assert "PSParserError" not in "\n".join(
        quality_reports.format_analyzer_debt_record(record)
        for record in report.analyzer_debt_records
    )
    assert any("blocking findings are present" in line for line in report.opt_in_guidance_lines)


def test_powershell_report_unavailable_gate_preserves_candidate_summary(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Unavailable analyzer state emits manual-review output without debt records."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del env, input
        payload = json.dumps(
            {
                "Gate": {
                    "Status": "unavailable",
                    "Message": "PSScriptAnalyzer report unavailable.",
                    "SummaryLines": [],
                    "IssueReadyMarkdown": [],
                },
                "Candidates": _candidate_summary(repo_root),
            }
        )
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    report = quality_reports.build_powershell_report(tmp_path, runner=fake_runner)

    assert report.available is False
    assert report.candidate_summary_lines == (
        "PSScriptAnalyzer candidates: 1 selected; 0 policy-excluded; 0 unsafe.",
    )
    assert report.analyzer_debt_records == ()
    assert report.opt_in_guidance_lines == ()


def test_powershell_report_malformed_gate_status_is_manual_review(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Missing Gate.Status is non-fatal and emits no debt or opt-in instructions."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del env, input
        payload = json.dumps(
            {
                "Gate": {
                    "SummaryLines": ["PSScriptAnalyzer gate mode: first-adoption."],
                    "IssueReadyMarkdown": [],
                    "Findings": [],
                },
                "Candidates": _candidate_summary(repo_root),
            }
        )
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    report = quality_reports.build_powershell_report(tmp_path, runner=fake_runner)

    assert report.available is False
    assert "Gate.Status" in report.message
    assert "manual review" in "\n".join(report.summary_lines).lower()
    assert report.analyzer_debt_records == ()
    assert report.opt_in_guidance_lines == ()


def test_powershell_report_malformed_gate_findings_are_manual_review(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Malformed structured findings avoid debt output instead of scraping text."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del env, input
        payload = json.dumps(
            {
                "Gate": _gate_payload(
                    findings=[
                        {
                            "Severity": "Warning",
                            "RuleName": "PSRule",
                            "Message": "Malformed tracked flag.",
                            "ScriptPath": "src/sample.ps1",
                            "Line": 1,
                            "Column": 1,
                            "TrackedDebt": "true",
                        }
                    ],
                    recommended_mode="first-adoption",
                ),
                "Candidates": _candidate_summary(repo_root),
            }
        )
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    report = quality_reports.build_powershell_report(tmp_path, runner=fake_runner)

    assert "required Gate fields" in report.message
    assert report.analyzer_debt_records == ()
    assert report.opt_in_guidance_lines == ()


def test_powershell_report_unsafe_candidates_take_precedence_over_unavailable_gate(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Unsafe candidates keep their reserved exit precedence with valid JSON."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    unsafe_candidate = {
        "CandidateFullName": str(tmp_path / "src" / "sample.ps1"),
        "RepositoryRelativePath": "src/sample.ps1",
        "OutcomeCategory": "unsafe",
        "ReasonCode": "TargetOutsideRepository",
    }

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del env, input
        payload = json.dumps(
            {
                "Gate": {
                    "Status": "unavailable",
                    "Message": "Analyzer was not run because unsafe candidates were found.",
                },
                "Candidates": _candidate_summary(
                    repo_root,
                    selected=[],
                    unsafe=[unsafe_candidate],
                ),
            }
        )
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    report = quality_reports.build_powershell_report(tmp_path, runner=fake_runner)
    stdout = io.StringIO()
    monkeypatch.setattr(quality_reports, "build_powershell_report", lambda *args, **kwargs: report)
    args = quality_reports.parse_args(["--repo-root", str(tmp_path), "powershell"])

    result = quality_reports.run_report(args, stdout=stdout)

    assert result == quality_reports.UNSAFE_CANDIDATE_EXIT_CODE
    assert report.unsafe_candidate_count == 1
    assert "Unsafe candidate: src/sample.ps1" in stdout.getvalue()


def test_powershell_default_capture_parses_utf8_with_undecodable_stderr(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Valid JSON survives unrelated diagnostics and preserves literal escape text."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "synthetic-powershell")
    escaped_looking_text = "café " + r"\x84"
    gate = _gate_payload()
    gate["SummaryLines"] = [escaped_looking_text]
    payload = json.dumps(
        {"Gate": gate, "Candidates": _candidate_summary(tmp_path)}, ensure_ascii=False
    )
    _patch_report_child(
        monkeypatch,
        "synthetic-powershell",
        stdout=payload.encode("utf-8"),
        stderr=b"independent diagnostic \xff",
    )

    report = quality_reports.build_powershell_report(tmp_path)

    assert report.available is True
    assert report.summary_lines == (escaped_looking_text,)


@pytest.mark.parametrize(
    "stdout",
    [
        pytest.param(b"\xff", id="invalid-leading-byte"),
        pytest.param(b"\x80", id="orphan-continuation"),
        pytest.param(b"\xe2\x82", id="truncated-sequence"),
        pytest.param(b"sample \xc3", id="trailing-lead"),
        *(
            pytest.param(
                b'{"message":"' + bytes((0x5C,)) * count + bytes((0x84,)) + b'"}',
                id=f"json-with-{count}-preceding-backslashes",
            )
            for count in range(4)
        ),
    ],
)
def test_powershell_default_capture_rejects_invalid_utf8_before_parsing(
    tmp_path: Path, monkeypatch: Any, stdout: bytes
) -> None:
    """Malformed encoding reaches the report error before any JSON parsing."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "synthetic-powershell")
    _patch_report_child(
        monkeypatch,
        "synthetic-powershell",
        stdout=stdout,
        stderr="diagnostic café ".encode() + b"\xff\r\nsecond line",
    )

    def unexpected_parse(*args: object, **kwargs: object) -> None:
        pytest.fail("Malformed UTF-8 reached the JSON parser")

    monkeypatch.setattr(quality_reports.json, "loads", unexpected_parse)
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="not valid UTF-8") as error:
        quality_reports.build_powershell_report(tmp_path)

    assert r"diagnostic café \xff\nsecond line" in str(error.value)
    assert isinstance(error.value.__cause__, UnicodeDecodeError)


@pytest.mark.parametrize(
    ("stdout", "status", "error_message"),
    [
        (b"{", 0, "non-JSON"),
        (b"\xef\xbb\xbf{}", 0, "non-JSON"),
        (b"\xff", 2, r"failed before structured output.*independent diagnostic \\xff"),
        (b"", 1, r"failed before structured output.*independent diagnostic \\xff"),
    ],
    ids=["malformed-json", "utf8-bom", "failed-child-invalid-stdout", "failed-child-empty-stdout"],
)
def test_powershell_default_capture_preserves_report_errors(
    tmp_path: Path,
    monkeypatch: Any,
    stdout: bytes,
    status: int,
    error_message: str,
) -> None:
    """JSON syntax, BOM handling, and failed-child diagnostics remain distinct."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "synthetic-powershell")
    _patch_report_child(
        monkeypatch,
        "synthetic-powershell",
        stdout=stdout,
        stderr=b"independent diagnostic \xff",
        status=status,
    )

    with pytest.raises(quality_reports.FirstAdoptionQualityError, match=error_message) as error:
        quality_reports.build_powershell_report(tmp_path)

    expected_cause = UnicodeDecodeError if status == 2 else json.JSONDecodeError
    assert isinstance(error.value.__cause__, expected_cause)


def test_powershell_report_non_json_stdout_is_fatal(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Non-JSON runner stdout keeps the existing fatal report error."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "src/sample.ps1", "Write-Output 'sample'\n")
    _write_powershell_report_prerequisites(tmp_path)
    monkeypatch.setattr(quality_reports, "powershell_executable", lambda: "pwsh")

    def fake_runner(
        command: Sequence[str],
        repo_root: Path,
        *,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del env, input, repo_root
        return subprocess.CompletedProcess(command, 0, stdout="not json")

    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="non-JSON"):
        quality_reports.build_powershell_report(tmp_path, runner=fake_runner)


def test_gate_mode_static_value_reports_yaml_boolean_scalars_as_manual_review() -> None:
    """PyYAML 1.1 truthy scalars are not treated as gate-mode strings."""
    for scalar in ("on", "off", "yes", "no", "true", "false", "True", "False"):
        loaded = quality_reports.yaml.safe_load(f"value: {scalar}\n")["value"]

        normalized = quality_reports.normalize_gate_mode_static_value(loaded)

        assert isinstance(loaded, bool)
        assert normalized.manual_review is True
        assert normalized.recognized_mode is None
        assert "YAML boolean" in normalized.display_value


def test_github_actions_gate_mode_detection_covers_env_specificity() -> None:
    """Workflow, job, and step env values are detected with specificity labels."""
    document = quality_reports.yaml.safe_load(
        "env:\n"
        "  PSSCRIPTANALYZER_GATE_MODE: strict\n"
        "jobs:\n"
        "  powershell-lint:\n"
        "    env:\n"
        "      PSSCRIPTANALYZER_GATE_MODE: first-adoption\n"
        "    steps:\n"
        "      - name: Run PSScriptAnalyzer\n"
        "        env:\n"
        "          PSSCRIPTANALYZER_GATE_MODE: on\n"
        "        run: |\n"
        "          Resolve-PSScriptAnalyzerGate `\n"
        "            -Mode $env:PSSCRIPTANALYZER_GATE_MODE\n"
    )

    settings, notes, retained = quality_reports.github_actions_gate_mode_settings(
        document,
        path=".github/workflows/powershell-ci.yml",
    )

    assert notes == ()
    assert retained is True
    assert [setting.specificity for setting in settings] == [
        "workflow env",
        "job env",
        "step env",
    ]
    assert settings[2].value.manual_review is True


def test_github_actions_gate_mode_settings_preserves_notes_when_jobs_missing() -> None:
    """A workflow-level env note survives the missing/non-mapping ``jobs`` early return."""
    document = quality_reports.yaml.safe_load(
        "env: malformed-workflow-env\n"
        "jobs: |\n"
        "  Resolve-PSScriptAnalyzerGate `\n"
        "    -Mode $env:PSSCRIPTANALYZER_GATE_MODE\n"
    )

    settings, notes, retained = quality_reports.github_actions_gate_mode_settings(
        document,
        path=".github/workflows/powershell-ci.yml",
    )

    assert retained is True
    assert settings == ()
    assert notes == (
        (
            "GitHub Actions: .github/workflows/powershell-ci.yml `env` env is not a mapping; "
            "manual review is required."
        ),
        "GitHub Actions: jobs is missing or not a mapping; manual review is required.",
    )


def test_azure_pipelines_gate_mode_detection_resolves_mapping_variables() -> None:
    """Azure mapping variables resolve the parameter expression to its default."""
    document = quality_reports.yaml.safe_load(
        "parameters:\n"
        "  - name: gateMode\n"
        "    type: string\n"
        '    default: "strict"\n'
        "jobs:\n"
        "  - job: lint\n"
        "    variables:\n"
        '      PSSCRIPTANALYZER_GATE_MODE: "${{ parameters.gateMode }}"\n'
        "    steps:\n"
        "      - task: PowerShell@2\n"
        "        inputs:\n"
        "          script: |\n"
        "            Resolve-PSScriptAnalyzerGate `\n"
        "              -Mode $env:PSSCRIPTANALYZER_GATE_MODE\n"
    )

    parameter, variables, notes, retained = quality_reports.azure_pipelines_gate_mode_settings(
        document,
        path=".azuredevops/pipelines/powershell-ci.yml",
    )

    assert notes == ()
    assert retained is True
    assert parameter is not None
    assert parameter.value.recognized_mode == "strict"
    assert variables[0].value.display_value == "${{ parameters.gateMode }}"
    assert variables[0].effective_value is not None
    assert variables[0].effective_value.recognized_mode == "strict"


def test_azure_pipelines_gate_mode_detection_supports_sequence_variables() -> None:
    """Azure sequence variables are detected for the gate-mode variable."""
    document = quality_reports.yaml.safe_load(
        "parameters:\n"
        "  gateMode:\n"
        '    default: "first-adoption"\n'
        "jobs:\n"
        "  lint:\n"
        "    variables:\n"
        "      - name: PSSCRIPTANALYZER_GATE_MODE\n"
        '        value: "${{ parameters.gateMode }}"\n'
        "    steps:\n"
        "      - powershell: |\n"
        "          Resolve-PSScriptAnalyzerGate `\n"
        "            -Mode $env:PSSCRIPTANALYZER_GATE_MODE\n"
    )

    parameter, variables, notes, retained = quality_reports.azure_pipelines_gate_mode_settings(
        document,
        path=".azuredevops/pipelines/powershell-ci.yml",
    )

    assert notes == ()
    assert retained is True
    assert parameter is not None
    assert parameter.value.recognized_mode == "first-adoption"
    assert variables[0].location == "jobs[lint].variables[PSSCRIPTANALYZER_GATE_MODE].value"
    assert variables[0].effective_value is not None
    assert variables[0].effective_value.recognized_mode == "first-adoption"


def test_azure_parameter_default_flags_missing_default_in_sequence_form() -> None:
    """A sequence-form gateMode parameter without a default requires manual review."""
    document = quality_reports.yaml.safe_load("parameters:\n  - name: gateMode\n    type: string\n")

    setting, notes = quality_reports.azure_parameter_default_setting(
        document,
        path=".azuredevops/pipelines/powershell-ci.yml",
    )

    assert setting is None
    assert notes == (
        (
            "Azure Pipelines: .azuredevops/pipelines/powershell-ci.yml "
            "`parameters[gateMode].default` has no static default; the value must be supplied "
            "when the pipeline runs, so manual review is required."
        ),
    )


def test_azure_parameter_default_flags_missing_default_in_mapping_form() -> None:
    """A mapping-form gateMode parameter without a default requires manual review."""
    document = quality_reports.yaml.safe_load("parameters:\n  gateMode:\n    type: string\n")

    setting, notes = quality_reports.azure_parameter_default_setting(
        document,
        path=".azuredevops/pipelines/powershell-ci.yml",
    )

    assert setting is None
    assert notes == (
        (
            "Azure Pipelines: .azuredevops/pipelines/powershell-ci.yml "
            "`parameters.gateMode.default` has no static default; the value must be supplied "
            "when the pipeline runs, so manual review is required."
        ),
    )


@pytest.mark.upstream_template_only
def test_real_powershell_ci_surfaces_retain_gate_mode_and_force_visible_discovery() -> None:
    """Checked-in PowerShell CI surfaces keep gate-mode and candidate discovery shape.

    This test reads the upstream template's PowerShell CI surfaces for both
    hosts (``.github/workflows/powershell-ci.yml`` and
    ``.azuredevops/pipelines/powershell-ci.yml``) and asserts their
    template-authored content. Downstream materializations that exclude the
    ``powershell``, ``github-actions``, or ``azure-pipelines`` module do not
    retain those files, so the downstream pytest gate
    (``-m "not upstream_template_only"``) must not select this test.
    """
    github_document, github_load_notes = quality_reports.load_ci_yaml_mapping(
        REPO_ROOT,
        quality_reports.GITHUB_ACTIONS_POWERSHELL_CI,
        platform_name="GitHub Actions",
    )
    azure_document, azure_load_notes = quality_reports.load_ci_yaml_mapping(
        REPO_ROOT,
        quality_reports.AZURE_PIPELINES_POWERSHELL_CI,
        platform_name="Azure Pipelines",
    )
    assert github_load_notes == ()
    assert azure_load_notes == ()
    assert github_document is not None
    assert azure_document is not None

    github_settings, github_gate_notes, github_retained = (
        quality_reports.github_actions_gate_mode_settings(
            github_document,
            path=quality_reports.GITHUB_ACTIONS_POWERSHELL_CI,
        )
    )
    azure_parameter, azure_variables, azure_gate_notes, azure_retained = (
        quality_reports.azure_pipelines_gate_mode_settings(
            azure_document,
            path=quality_reports.AZURE_PIPELINES_POWERSHELL_CI,
        )
    )

    assert github_gate_notes == ()
    assert azure_gate_notes == ()
    assert github_retained is True
    assert azure_retained is True
    assert any(setting.value.recognized_mode == "strict" for setting in github_settings)
    assert azure_parameter is not None
    assert azure_parameter.value.recognized_mode == "strict"
    assert azure_variables[0].effective_value is not None
    assert azure_variables[0].effective_value.recognized_mode == "strict"

    github_text = (REPO_ROOT / quality_reports.GITHUB_ACTIONS_POWERSHELL_CI).read_text(
        encoding="utf-8"
    )
    azure_text = (REPO_ROOT / quality_reports.AZURE_PIPELINES_POWERSHELL_CI).read_text(
        encoding="utf-8"
    )
    assert (
        "Get-PSScriptAnalyzerCandidate -RepositoryRoot $env:GITHUB_WORKSPACE "
        "-DirectoryVisibility All"
    ) in " ".join(github_text.split())
    assert (
        "Get-PSScriptAnalyzerCandidate -RepositoryRoot $repositoryRoot -DirectoryVisibility All"
    ) in " ".join(azure_text.split())
    assert "Resolve-PSScriptAnalyzerGate ` -Mode $env:PSSCRIPTANALYZER_GATE_MODE" in " ".join(
        github_text.split()
    )
    assert "Resolve-PSScriptAnalyzerGate ` -Mode $env:PSSCRIPTANALYZER_GATE_MODE" in " ".join(
        azure_text.split()
    )


def test_powershell_report_unsafe_candidates_use_reserved_exit_code(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Unsafe analyzer candidates propagate the reserved report exit code."""
    report = quality_reports.PowerShellAnalyzerReport(
        available=True,
        message="Unsafe candidate path(s) were found.",
        candidate_summary_lines=(
            "Unsafe candidate: src/link.ps1; reason: TargetOutsideRepository",
        ),
        unsafe_candidate_count=1,
        summary_lines=(),
        issue_ready_markdown=(),
        analyzer_debt_records=(),
        opt_in_guidance_lines=(),
    )
    monkeypatch.setattr(quality_reports, "build_powershell_report", lambda *args, **kwargs: report)
    stdout = io.StringIO()
    args = quality_reports.parse_args(
        [
            "--repo-root",
            str(tmp_path),
            "powershell",
        ]
    )

    result = quality_reports.run_report(args, stdout=stdout)

    assert result == quality_reports.UNSAFE_CANDIDATE_EXIT_CODE
    assert "Unsafe candidate" in stdout.getvalue()


def test_host_setup_report_distinguishes_azure_service_tasks(tmp_path: Path) -> None:
    """Azure host setup reporting separates service tasks from file materialization."""
    _write_text(
        tmp_path,
        ".template-sync/marker.yml",
        (
            "template_sync:\n"
            "  source_repo: https://github.com/franklesniak/copilot-repo-template.git\n"
            "  included_modules:\n"
            "    - baseline\n"
            "    - azure-devops-platform\n"
            "  host_provider: azure-devops-services\n"
            "  azure_boards_policy: work-items\n"
            "  azure_repos_pr_template_policy: materialize\n"
            "  azure_branch_policy_reviewer_guidance: manual-follow-up\n"
            "  azure_security_intake_policy: manual-follow-up\n"
            "  azure_security_product_enablement: github-advanced-security\n"
            "  azure_dependency_update_policy: manual-follow-up\n"
        ),
    )
    stdout = io.StringIO()

    report = quality_reports.build_host_setup_report(tmp_path)
    quality_reports.print_host_setup_report(report, stdout=stdout)

    output = stdout.getvalue()
    assert report.azure_modules_retained is True
    assert "Azure DevOps Services service setup tasks" in output
    assert "Azure Boards intake policy: work-items" in output
    assert "Azure Repos pull request template policy: materialize" in output
    assert "Branch policy reviewer guidance: manual-follow-up" in output
    assert "not local file materialization failures" in output
    assert "not local file materialization failures or GitHub issue-template findings" in output


def test_load_marker_rejects_symlinked_marker(tmp_path: Path) -> None:
    """A symlinked marker (even a broken one) is rejected, not treated as absent."""
    marker_path = tmp_path / ".template-sync" / "marker.yml"
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        marker_path.symlink_to(tmp_path / "nonexistent-target.yml")
    except OSError, NotImplementedError:
        pytest.skip("Filesystem does not support symlink creation")

    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="Expected a regular file"):
        quality_reports.load_marker_template_sync(tmp_path)


def test_load_ci_yaml_mapping_flags_broken_symlink(tmp_path: Path) -> None:
    """A broken symlink at a CI YAML path is flagged for manual review, not ignored."""
    relative_path = ".github/workflows/example.yml"
    ci_path = tmp_path / relative_path
    ci_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        ci_path.symlink_to(tmp_path / "nonexistent-target.yml")
    except OSError, NotImplementedError:
        pytest.skip("Filesystem does not support symlink creation")

    document, notes = quality_reports.load_ci_yaml_mapping(
        tmp_path,
        relative_path,
        platform_name="GitHub Actions",
    )

    assert document is None
    assert notes == (
        (
            "GitHub Actions: .github/workflows/example.yml is not a regular YAML file; "
            "manual review is required."
        ),
    )


def test_load_ci_yaml_mapping_flags_non_utf8_file(tmp_path: Path) -> None:
    """A present-but-non-UTF-8 CI YAML file degrades to a manual-review note, not a crash."""
    relative_path = ".github/workflows/example.yml"
    ci_path = tmp_path / relative_path
    ci_path.parent.mkdir(parents=True, exist_ok=True)
    ci_path.write_bytes(b"\xff\xfe not valid utf-8")

    document, notes = quality_reports.load_ci_yaml_mapping(
        tmp_path,
        relative_path,
        platform_name="GitHub Actions",
    )

    assert document is None
    assert notes == (
        (
            "GitHub Actions: .github/workflows/example.yml is not valid UTF-8; "
            "manual review is required."
        ),
    )


def test_path_reference_cli_can_fail_on_findings(tmp_path: Path) -> None:
    """The CLI offers an explicit non-zero path-reference gate when selected."""
    _init_repo(tmp_path)
    _write_text(tmp_path, "CSV/data.csv")
    _write_text(tmp_path, "README.md", "See [data](Csv/data.csv).\n")
    stdout = io.StringIO()
    args = quality_reports.parse_args(
        [
            "--repo-root",
            str(tmp_path),
            "path-references",
            "--fail-on-findings",
        ]
    )

    result = quality_reports.run_report(args, stdout=stdout)

    assert result == 1
    assert "path-reference.case-mismatch" in stdout.getvalue()


def _copy_installed_quality_report(root: Path) -> Path:
    """Copy the support-owned report and its actual installed import closure."""
    for relative in (
        ".template-sync/scripts/first_adoption_quality_reports.py",
        ".template-sync/scripts/template_sync_materialization_helpers.py",
        ".github/scripts/instruction_contract_support.py",
    ):
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, destination)
    assert not (root / ".github/scripts/instruction_contract_core.py").exists()
    assert not (root / "pyproject.toml").exists()
    return root / ".template-sync/scripts/first_adoption_quality_reports.py"


@pytest.mark.parametrize(
    ("marker", "exit_code", "message"),
    [
        (None, 0, "not found; no host setup marker decisions"),
        ("template_sync: {included_modules: [github-actions]}\n", 0, "No Azure DevOps"),
        (
            (
                "template_sync:\n  included_modules: [azure-pipelines]\n"
                "  azure_dependency_update_policy: manual-follow-up\n"
            ),
            0,
            "manual-follow-up",
        ),
        (
            (
                "\ufeffbase: &base {included_modules: [github-actions]}\n"
                "template_sync:\n  <<: *base\n  included_modules: [azure-pipelines]\n"
                "  azure_dependency_update_policy: inherited-override\n"
            ),
            0,
            "inherited-override",
        ),
        (
            (
                "template_sync:\n  included_modules: [azure-pipelines]\n"
                "  included_modules: [github-actions]\n"
            ),
            1,
            "duplicate explicit mapping key",
        ),
        (
            (
                "template_sync: {included_modules: [azure-pipelines]}\n"
                "template_sync: {included_modules: [github-actions]}\n"
            ),
            1,
            "duplicate explicit mapping key",
        ),
        ("template_sync: [\n", 1, "Invalid YAML in .template-sync/marker.yml:"),
        ("[]\n", 1, "must contain a YAML mapping"),
        ("hello\n", 1, "must contain a YAML mapping"),
        ("null\n", 1, "must contain a YAML mapping"),
        ("template_sync: []\n", 1, "must contain template_sync mapping"),
    ],
)
def test_installed_host_report_uses_unambiguous_marker(
    tmp_path: Path, marker: str | None, exit_code: int, message: str
) -> None:
    """Direct installed CLI reports follow-ups only from unambiguous input."""
    script = _copy_installed_quality_report(tmp_path / "installed")
    target = tmp_path / "target"
    target.mkdir()
    if marker is not None:
        _write_text(target, ".template-sync/marker.yml", marker)
    result = subprocess.run(
        [sys.executable, "-B", str(script), "--repo-root", str(target), "host-setup"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == exit_code, result.stderr
    assert message in result.stdout + result.stderr
    if exit_code:
        assert result.stdout == ""
        assert result.stderr.count(".template-sync/marker.yml") == 1
        if message.startswith("must contain"):
            assert result.stderr == f"ERROR: .template-sync/marker.yml {message}.\n"
        else:
            assert result.stderr.startswith("ERROR: Invalid YAML in .template-sync/marker.yml:")
        assert "is not valid YAML" not in result.stderr


@pytest.mark.parametrize("marker", ["[]\n", "template_sync: [\n", "key: 1\nkey: 2\n"])
def test_host_report_preserves_marker_parser_cause(tmp_path: Path, marker: str) -> None:
    """Domain translation retains the parser's precise message and original cause."""
    _write_text(tmp_path, ".template-sync/marker.yml", marker)

    with pytest.raises(quality_reports.FirstAdoptionQualityError) as caught:
        quality_reports.load_marker_template_sync(tmp_path)

    cause = caught.value.__cause__
    assert isinstance(cause, quality_reports.TemplateSyncMaterializationError)
    assert str(caught.value) == str(cause)


def test_host_report_old_wrapper_fails_exact_shape_diagnostic(tmp_path: Path) -> None:
    """A fixed diagnostic oracle catches restoration of the misleading wrapper."""
    script = _copy_installed_quality_report(tmp_path / "installed")
    source = script.read_text(encoding="utf-8")
    translation = (
        "raise FirstAdoptionQualityError(str(error)) from error\n    except OSError as error:"
    )
    assert source.count(translation) == 1
    script.write_text(
        source.replace(
            translation,
            (
                'raise FirstAdoptionQualityError(f"{MARKER_PATH} is not valid YAML: {error}") from error\n'
                "    except OSError as error:"
            ),
        ),
        encoding="utf-8",
    )
    target = tmp_path / "target"
    _write_text(target, ".template-sync/marker.yml", "[]\n")
    result = subprocess.run(
        [sys.executable, "-B", str(script), "--repo-root", str(target), "host-setup"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 1, result.stderr
    assert result.stdout == ""
    assert "is not valid YAML" in result.stderr
    with pytest.raises(AssertionError):
        assert result.stderr == "ERROR: .template-sync/marker.yml must contain a YAML mapping.\n"


def test_host_report_duplicate_guard_removal_restores_false_no_tasks(
    tmp_path: Path,
) -> None:
    """An independent fixed expected-error oracle detects parser guard removal."""
    installed = tmp_path / "installed"
    script = _copy_installed_quality_report(installed)
    support = installed / ".github/scripts/instruction_contract_support.py"
    source = support.read_text(encoding="utf-8")
    guard = "InstructionProfileSafeLoader if instruction_profile else UniqueKeySafeLoader"
    without_marker_guard = (
        "InstructionProfileSafeLoader if instruction_profile else yaml.SafeLoader"
    )
    assert source.count(guard) == 1
    support.write_text(source.replace(guard, without_marker_guard), encoding="utf-8")
    target = tmp_path / "target"
    _write_text(
        target,
        ".template-sync/marker.yml",
        "template_sync:\n  included_modules: [azure-pipelines]\n"
        "  included_modules: [github-actions]\n"
        "  azure_dependency_update_policy: manual-follow-up\n",
    )
    result = subprocess.run(
        [sys.executable, "-B", str(script), "--repo-root", str(target), "host-setup"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "No Azure DevOps Services host setup tasks" in result.stdout
    with pytest.raises(AssertionError):
        assert result.returncode == 1


@pytest.mark.parametrize("escape", [False, True])
def test_host_report_preserves_marker_symlink_rejection(tmp_path: Path, escape: bool) -> None:
    """Shared parsing does not weaken the reader's lexical or containment checks."""
    target = tmp_path / "target"
    (target / ".template-sync").mkdir(parents=True)
    destination = (tmp_path if escape else target) / "actual.yml"
    destination.write_text("template_sync: {}\n", encoding="utf-8")
    (target / ".template-sync/marker.yml").symlink_to(destination)
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="escapes|regular file"):
        quality_reports.build_host_setup_report(target)


@pytest.mark.parametrize("route", ["generic", "github", "azure"])
@pytest.mark.parametrize(
    "state", ["complete", "missing-int", "missing-loader", "missing-resolver", "unexpected"]
)
def test_ci_yaml_required_features_use_report_domain_errors(
    tmp_path: Path, monkeypatch: Any, state: str, route: str
) -> None:
    """Feature failures use the report boundary; unrelated failures still propagate."""
    support = cast(Any, importlib.import_module("instruction_contract_support"))
    loader: Any = type(
        "FeatureLoader",
        (quality_reports.yaml.SafeLoader,),
        {"yaml_constructors": dict(quality_reports.yaml.SafeLoader.yaml_constructors)},
    )
    constructor = MagicMock(wraps=loader.yaml_constructors["tag:yaml.org,2002:int"])
    loader.yaml_constructors["tag:yaml.org,2002:int"] = constructor

    class YamlProxy:
        """Supply a local loader without changing the installed YAML registries."""

        SafeLoader = loader

        def __getattr__(self, name: str) -> Any:
            return getattr(quality_reports.yaml, name)

    proxy = YamlProxy()
    monkeypatch.setattr(support, "yaml", proxy)
    if route == "generic":
        root, relative = tmp_path, "workflow.yml"
    else:
        root, relative = _checked_report_fixture(tmp_path, route, "ordinary")
    _write_text(root, relative, "n: 61\n")

    platform_names = {"generic": "GitHub", "github": "GitHub Actions", "azure": "Azure Pipelines"}
    platform_name = platform_names[route]
    observed_loader = MagicMock(wraps=quality_reports.load_ci_yaml_mapping)
    monkeypatch.setattr(quality_reports, "load_ci_yaml_mapping", observed_loader)

    def invoke() -> object:
        if route == "generic":
            return quality_reports.load_ci_yaml_mapping(root, relative, platform_name=platform_name)
        return _invoke_designated_report(root, route)

    def assert_loader_route() -> None:
        if route == "generic":
            observed_loader.assert_called_once_with(root, relative, platform_name=platform_name)
        else:
            observed_loader.assert_called_once_with(
                root, relative, platform_name=platform_name, checked_fixed_input=True
            )

    expected = ({"n": 61}, ()) if route == "generic" else ()
    assert invoke() == expected
    assert_loader_route()
    constructor.assert_called_once()
    call = constructor.call_args
    assert call is not None and call.args[1].value == "61"
    if state == "complete":
        return
    observed_loader.reset_mock()
    if state == "missing-int":
        del loader.yaml_constructors["tag:yaml.org,2002:int"]
    elif state == "missing-loader":
        monkeypatch.setattr(proxy, "SafeLoader", None)
    elif state == "missing-resolver":
        loader.yaml_implicit_resolvers = None
    else:

        def unexpected_registration(*args: Any) -> None:
            raise RuntimeError("unexpected registration")

        loader.add_constructor = classmethod(unexpected_registration)
    if state == "unexpected":
        with pytest.raises(RuntimeError, match="unexpected registration"):
            invoke()
    else:
        feature = {
            "missing-int": "integer constructor table entry",
            "missing-loader": "SafeLoader class",
            "missing-resolver": "implicit resolver table get",
        }[state]
        with pytest.raises(quality_reports.FirstAdoptionQualityError, match=feature) as error:
            invoke()
        assert isinstance(error.value.__cause__, quality_reports.TemplateSyncMaterializationError)
        assert str(error.value) == str(error.value.__cause__)
        assert "running interpreter" in str(error.value)
        assert "PyYAML==6.0.4" in str(error.value)
        assert "In a managed environment, restore the caller's retained PyYAML requirement." in str(
            error.value
        )
    assert_loader_route()
    constructor.assert_called_once()


def test_ci_yaml_preserves_merges_and_reports_compatibility_errors(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Acyclic merges retain precedence and a refusal gives its own reason."""
    path = tmp_path / "workflow.yml"
    path.write_text(
        "<<: {<<: [{jobs: {review: {runs-on: ubuntu-latest}}}, "
        "{jobs: {build: {runs-on: windows-latest}}}]}\n",
        encoding="utf-8",
    )
    assert quality_reports.load_ci_yaml_mapping(tmp_path, path.name, platform_name="GitHub") == (
        {"jobs": {"review": {"runs-on": "ubuntu-latest"}}},
        (),
    )
    monkeypatch.setattr(quality_reports.yaml, "__version__", "unverified")
    document, notes = quality_reports.load_ci_yaml_mapping(
        tmp_path, path.name, platform_name="GitHub"
    )
    assert document is None
    assert len(notes) == 1
    assert "unsupported PyYAML" in notes[0] and "manual review" in notes[0]
    path.write_text("[", encoding="utf-8")
    assert quality_reports.load_ci_yaml_mapping(tmp_path, path.name, platform_name="GitHub") == (
        None,
        ("GitHub: workflow.yml is not valid YAML; manual review is required.",),
    )


@pytest.mark.upstream_template_only
def test_vendored_report_observes_local_candidate_independently_of_head(tmp_path: Path) -> None:
    """A stable commit or edited origin record cannot mask the live candidate's drift."""
    _init_repo(tmp_path)
    guide = ".github/instructions/powershell.instructions.md"
    record = "docs/upstream-style-guides.md"
    source = (REPO_ROOT / guide).read_bytes()
    origins = (REPO_ROOT / record).read_bytes()
    _write_bytes(tmp_path, guide, source)
    _write_bytes(tmp_path, record, origins)
    _write_bytes(tmp_path, ".gitattributes", b"*.md text eol=lf\n")
    _run_git(tmp_path, "add", "--", ".")
    _run_git(tmp_path, "-c", "commit.gpgsign=false", "commit", "-m", "Retain the original")
    head = _run_git(tmp_path, "rev-parse", "HEAD")

    def report(*flags: str) -> str:
        args = quality_reports.parse_args(["--repo-root", str(tmp_path), "vendored-guides", *flags])
        output = io.StringIO()
        assert quality_reports.run_report(args, stdout=output) == 0
        return output.getvalue()

    flags = ("--retained-module", "agent-instructions", "--retained-module", "powershell")
    pending = report()
    assert "module selection pending" in pending
    assert "Verified unchanged retention" not in pending
    initial = report(*flags)
    assert "Verified unchanged retention" in initial
    assert "Matches the source pin built into this report." in initial
    assert "Excluded, destination absent, no removal established" in initial

    claimed_difference = "Retain a local addition."
    _write_bytes(tmp_path, record, _vendored_difference(origins, claimed_difference))
    inconsistent = report(*flags)
    assert (
        "Retained bytes match the import, but the recorded local difference disagrees"
        in inconsistent
    )
    assert f"Recorded local difference: {claimed_difference}" in inconsistent
    assert "Verified unchanged retention" not in inconsistent
    _write_bytes(tmp_path, record, origins)
    _write_bytes(tmp_path, guide, source + b"\nDeliberate live change.\n")
    index = (tmp_path / ".git/index").read_bytes()
    changed = report(*flags)
    assert "Unexplained drift, exact-path fork decision needed" in changed
    assert "Verified unchanged retention" not in changed
    assert (tmp_path / guide).read_bytes() == source + b"\nDeliberate live change.\n"
    assert _run_git(tmp_path, "rev-parse", "HEAD") == head
    assert (tmp_path / ".git/index").read_bytes() == index

    _write_bytes(tmp_path, guide, source)
    changed_origin = origins.replace(b"franklesniak/PSStyleGuide", b"someone-else/PSStyleGuide")
    assert origins != changed_origin
    _write_bytes(tmp_path, record, changed_origin)
    unverified = report(*flags)
    assert "Retained, origin unverified" in unverified
    assert "Candidate origin differs from the reviewed pin." in unverified
    assert "Observed Git storage blob: c608f7036ad031b93434b41716f8f49eae062bb5" in unverified
    assert "Verified unchanged retention" not in unverified
    assert (tmp_path / record).read_bytes() == changed_origin
    assert _run_git(tmp_path, "rev-parse", "HEAD") == head

    missing_blob = origins.replace(
        b"- **Imported consumer Git blob:** `c608f7036ad031b93434b41716f8f49eae062bb5`.\n",
        b"",
        1,
    )
    assert missing_blob != origins
    _write_bytes(tmp_path, record, missing_blob)
    without_expected_blob = report(*flags)
    assert "Retained, origin unverified" in without_expected_blob
    assert (
        "The origin must have one valid Imported consumer Git blob field." in without_expected_blob
    )
    assert "Observed Git storage blob: c608f7036ad031b93434b41716f8f49eae062bb5" in (
        without_expected_blob
    )
    assert "Verified unchanged retention" not in without_expected_blob
    assert "Unexplained drift" not in without_expected_blob
    assert (tmp_path / record).read_bytes() == missing_blob
    assert (tmp_path / guide).read_bytes() == source
    assert (tmp_path / ".git/index").read_bytes() == index
    assert _run_git(tmp_path, "rev-parse", "HEAD") == head

    (tmp_path / record).unlink()
    without_origin = report(*flags)
    assert "Retained, origin unverified" in without_origin
    assert "Observed Git storage blob: c608f7036ad031b93434b41716f8f49eae062bb5" in without_origin
    assert "Verified unchanged retention" not in without_origin


VENDORED_GUIDE_PATH = ".github/instructions/powershell.instructions.md"
VENDORED_ORIGIN_PATH = "docs/upstream-style-guides.md"
VENDORED_IMPORT = "c608f7036ad031b93434b41716f8f49eae062bb5"
POWERSHELL_PRIOR_IMPORT = "534762988c0634d34c01059c9acb310e14c24371"
POWERSHELL_ARCHIVED_IMPORTS = (
    (
        "PRIOR_POWERSHELL_IMPORT",
        "986a78cfad02abe9698ee258735d8451abeb9249",
        POWERSHELL_PRIOR_IMPORT,
        "2.23.20260726.0",
        "2026-07-26",
    ),
    (
        "PREVIOUS_POWERSHELL_IMPORT",
        "c2299be7a84c42b1217b84f2a326cad910a87cc5",
        "ced1d71e702b7d41a906a7afb16fecf673ffdba9",
        "2.28.20261127.0",
        "2026-11-27",
    ),
)
VENDORED_TASK = "first-adoption-test"
VENDORED_MODULES = ("--retained-module", "agent-instructions", "--retained-module", "powershell")
TERRAFORM_GUIDE_PATH = ".github/instructions/terraform.instructions.md"
TERRAFORM_IMPORT = "df24a7ec737ee085e8880d55a0e7fc7cfaaf8489"
TERRAFORM_PRIOR_IMPORT = "e81f68e38b49eebdb9669eb406c918f64f0e35fd"
TERRAFORM_MODULES = ("--retained-module", "agent-instructions", "--retained-module", "terraform")


def _vendored_blob(content: bytes) -> str:
    """Compute the expected Git storage digest of the LF bytes used in fixtures."""
    return hashlib.sha1(
        f"blob {len(content)}\0".encode() + content, usedforsecurity=False
    ).hexdigest()


def _without_import_metadata(origin: bytes, *fields: bytes) -> bytes:
    """Omit selected optional fields from a pre-metadata origin fixture."""
    prefixes = tuple(b"- **Imported " + field + b":** " for field in fields)
    return b"".join(
        line for line in origin.splitlines(keepends=True) if not line.startswith(prefixes)
    )


def _vendored_checkout(
    tmp_path: Path,
    *,
    guide_path: str = VENDORED_GUIDE_PATH,
    imported_blob: str = VENDORED_IMPORT,
) -> tuple[Path, Path, bytes, bytes]:
    """Start from actual verified shipped bytes in a separate candidate checkout."""
    root = tmp_path / "candidate"
    root.mkdir()
    _init_repo(root)
    source = (REPO_ROOT / guide_path).read_bytes()
    origin = (REPO_ROOT / VENDORED_ORIGIN_PATH).read_bytes()
    assert _vendored_blob(source) == imported_blob
    _write_bytes(root, guide_path, source)
    _write_bytes(root, VENDORED_ORIGIN_PATH, origin)
    _write_bytes(root, ".gitattributes", b"*.md text eol=lf\n")
    _run_git(root, "add", "--", ".")
    _run_git(root, "-c", "commit.gpgsign=false", "commit", "-m", "Initial adoption")
    return root, tmp_path / "reviewed.json", source, origin


def _vendored_action(
    root: Path,
    action: str,
    before: str,
    after: str | None,
    *,
    path: str = VENDORED_GUIDE_PATH,
    prior_import: str = VENDORED_IMPORT,
) -> dict[str, Any]:
    """Build separate policy, permission, and observation records for an exact path."""
    checkout = root.resolve().as_posix()
    scope = {
        "task": VENDORED_TASK,
        "checkout": checkout,
        "path": path,
        "action": action,
    }
    return {
        "path": path,
        "action": action,
        "decision": {
            **scope,
            "id": "owner-policy",
            "status": "approved",
            "actor": "Maintainer",
            "reference": "Independent owner policy record",
            "prior_import": prior_import,
            "policy": "Maintain the local guide",
        },
        "grant": {
            **scope,
            "id": "owner-grant",
            "status": "approved",
            "actor": "Maintainer",
            "reference": "Current task permission",
            "prior_import": prior_import,
            "before": before,
            "after": after,
        },
        "receipt": {
            **scope,
            "id": "effect",
            "actor": "Operator",
            "reference": "Observed result",
            "grant_id": "owner-grant",
            "decision_id": "owner-policy",
            "before": before,
            "before_reference": "Pre-action worktree observation",
            "after": after,
        },
    }


def _vendored_report(
    root: Path,
    evidence: Path,
    actions: list[dict[str, Any]],
    *,
    modules: tuple[str, ...] = VENDORED_MODULES,
    history: tuple[dict[str, Any], ...] = (),
    corroborate_fixture: bool = True,
    uppercase_digest: bool = False,
) -> str:
    """Run the read-only report with evidence reviewed by this synthetic fixture."""
    evidence.write_text(
        json.dumps(
            {
                "task": VENDORED_TASK,
                "checkout": root.resolve().as_posix(),
                "actions": actions,
                "history": history,
            }
        ),
        encoding="utf-8",
    )
    expected_digest = hashlib.sha256(evidence.read_bytes()).hexdigest()
    if uppercase_digest:
        expected_digest = expected_digest.upper()
    args = quality_reports.parse_args(
        [
            "--repo-root",
            str(root),
            "vendored-guides",
            *modules,
            "--guide-evidence",
            str(evidence),
            "--guide-task",
            VENDORED_TASK,
            *(
                (
                    "--expected-guide-evidence-sha256",
                    expected_digest,
                )
                if corroborate_fixture
                else ()
            ),
        ]
    )
    output = io.StringIO()
    assert quality_reports.run_report(args, stdout=output) == 0
    return output.getvalue()


def _vendored_difference(
    origin: bytes, description: str, *, heading: bytes = b"PowerShell"
) -> bytes:
    """Record an exact description in the selected origin entry."""
    prefix = b"- **Deliberate local content differences:** "
    entry = origin.index(b"\n## " + heading + b"\n")
    start = origin.index(prefix, entry) + len(prefix)
    end = origin.index(b"\n", start)
    return origin[:start] + description.encode() + origin[end:]


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    "defect",
    [
        "policy-only",
        "grant-only",
        "declined",
        "stale",
        "path",
        "action",
        "content",
        "receipt",
        "same-id",
        "wrong-policy",
        "wrong-receipt",
        "wrong-origin-difference",
        "no-effective-difference",
        "blank-origin-note",
        "legacy-origin",
        "uncorroborated",
    ],
)
def test_first_vendored_fork_needs_exact_grant_policy_and_effect(
    tmp_path: Path,
    defect: str,
) -> None:
    """Module selection, partial records and stale authority cannot establish a fork."""
    root, evidence, source, origin = _vendored_checkout(tmp_path)
    candidate = source + b"\nLocal fork body.\n"
    action = _vendored_action(root, "fork", VENDORED_IMPORT, _vendored_blob(candidate))
    difference = "Keep the local fork's body."
    action["grant"]["effective_difference"] = difference
    action["receipt"]["effective_difference"] = difference
    pending = _vendored_report(root, evidence, [action])
    assert "Verified unchanged retention" in pending
    assert "Verified deliberate fork" not in pending
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == source

    # Prove the exact live effect first so a content mismatch cannot mask the
    # subsequent single authority or evidence defect.
    _write_bytes(root, VENDORED_GUIDE_PATH, candidate)
    _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(origin, difference))
    head = _run_git(root, "rev-parse", "HEAD")
    index = (root / ".git/index").read_bytes()
    accepted = _vendored_report(root, evidence, [action])
    assert "Verified deliberate fork" in accepted and difference in accepted
    verification_rule = "The report verifies a current action result only when"
    assert verification_rule in pending and verification_rule in accepted
    if defect == "uncorroborated":
        report = _vendored_report(root, evidence, [action], corroborate_fixture=False)
        assert "Evidence records are uncorroborated" in report
        assert "Recorded grant" in report
        assert "Verified deliberate fork" not in report
        assert "Unexplained drift" in report
        return
    if defect == "policy-only":
        action.pop("grant")
    elif defect == "grant-only":
        action.pop("decision")
    elif defect == "declined":
        action["decision"]["status"] = "declined"
    elif defect == "stale":
        action["grant"]["task"] = "previous-task"
    elif defect == "path":
        action["grant"]["path"] = "copied/powershell.instructions.md"
    elif defect == "action":
        action["grant"]["action"] = "refresh"
    elif defect == "content":
        action["grant"]["after"] = "f" * 40
    elif defect == "receipt":
        action["receipt"].pop("before_reference")
    elif defect == "same-id":
        action["decision"]["id"] = action["grant"]["id"]
        action["receipt"]["decision_id"] = action["grant"]["id"]
    elif defect == "wrong-policy":
        action["decision"]["path"] = "copied/powershell.instructions.md"
    elif defect == "wrong-receipt":
        action["receipt"]["grant_id"] = "unrelated grant"
    elif defect == "no-effective-difference":
        action["grant"]["effective_difference"] = "None."
        action["receipt"]["effective_difference"] = "None."
        _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(origin, "None."))
    elif defect == "blank-origin-note":
        _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(origin, ""))
    elif defect == "legacy-origin":
        legacy_origin = _without_import_metadata(origin, b"Version", b"Last Updated")
        _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(legacy_origin, difference))
    else:
        _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(origin, "Different policy."))
    origin_before = (root / VENDORED_ORIGIN_PATH).read_bytes()
    report = _vendored_report(root, evidence, [action])
    assert "Verified deliberate fork" not in report
    assert "Unexplained drift" in report
    if defect in {"blank-origin-note", "wrong-origin-difference"}:
        assert "The effective difference must match the grant, receipt, and origin entry." in report
    if defect == "no-effective-difference":
        assert "The deliberate fork receipt must record a valid effective difference." in report
    if defect == "legacy-origin":
        assert "Matches the required fields of the built-in source pin." in report
        assert "Original imported source unverified." in report
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == candidate
    assert (root / VENDORED_ORIGIN_PATH).read_bytes() == origin_before
    assert (root / ".git/index").read_bytes() == index
    assert _run_git(root, "rev-parse", "HEAD") == head


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("problem", "diagnostic"),
    [
        ("changed-bytes", "differ from the supplied SHA-256"),
        ("invalid-digest", "64-digit SHA-256"),
        ("duplicate-field", "evidence field is repeated"),
        ("wrong-task", "does not match the current task and checkout"),
        ("inside-checkout", "outside the inspected checkout"),
    ],
)
def test_vendored_evidence_rejects_invalid_review_input(
    tmp_path: Path, problem: str, diagnostic: str
) -> None:
    """A matching scope and the exact externally reviewed bytes are required."""
    root, evidence, source, _ = _vendored_checkout(tmp_path)
    _vendored_report(root, evidence, [])
    reviewed = evidence.read_bytes()
    digest = hashlib.sha256(reviewed).hexdigest()
    task = VENDORED_TASK
    if problem == "changed-bytes":
        evidence.write_bytes(reviewed + b"\n")
    elif problem == "invalid-digest":
        digest = "short"
    elif problem == "duplicate-field":
        malformed = reviewed[:-1] + b', "history": []}'
        evidence.write_bytes(malformed)
        digest = hashlib.sha256(malformed).hexdigest()
    elif problem == "wrong-task":
        task = "different-task"
    else:
        evidence = root / "reviewed.json"
        evidence.write_bytes(reviewed)
    args = quality_reports.parse_args(
        [
            "--repo-root",
            str(root),
            "vendored-guides",
            *VENDORED_MODULES,
            "--guide-evidence",
            str(evidence),
            "--guide-task",
            task,
            "--expected-guide-evidence-sha256",
            digest,
        ]
    )
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match=diagnostic):
        quality_reports.run_report(args, stdout=io.StringIO())
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == source


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("entry_point", ["runner", "report"])
@pytest.mark.parametrize(
    ("flags", "diagnostic"),
    [
        (("--guide-evidence", "missing.json"), "Select both --guide-evidence and --guide-task."),
        (("--guide-task", "test-task"), "Select both --guide-evidence and --guide-task."),
        (
            ("--expected-guide-evidence-sha256", "a" * 64),
            "An expected guide evidence digest needs an evidence file and task.",
        ),
    ],
)
def test_vendored_evidence_cli_rejects_incomplete_arguments(
    tmp_path: Path, entry_point: str, flags: tuple[str, ...], diagnostic: str
) -> None:
    """Both native entry points reject incomplete evidence before opening a file."""
    _init_repo(tmp_path)
    entry = {
        "runner": (str(SCRIPT_DIR / "run_first_adoption_checks.py"), "--plan-only"),
        "report": (str(SCRIPT_PATH), "vendored-guides"),
    }[entry_point]
    result = subprocess.run(
        [sys.executable, "-B", *entry, *flags],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert diagnostic in result.stderr
    assert not (tmp_path / "missing.json").exists()


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("missing", "unrelated"),
    [
        (None, False),
        ("vendored_guide_adoption_report.py", False),
        ("vendored_guide_adoption_evidence.py", False),
        (None, True),
    ],
)
def test_vendored_report_identifies_missing_installed_helpers(
    tmp_path: Path, missing: str | None, unrelated: bool
) -> None:
    """Only missing report helpers get the incomplete-installation diagnostic."""
    root, _, _, _ = _vendored_checkout(tmp_path)
    installed_root = tmp_path / "installed"
    installed = installed_root / ".template-sync" / "scripts"
    shutil.copytree(SCRIPT_DIR, installed, ignore=shutil.ignore_patterns("__pycache__"))
    shared_scripts = installed_root / ".github" / "scripts"
    shared_scripts.mkdir(parents=True)
    for name in ("instruction_contract_support.py", "verify_vendored_style_guide.py"):
        shutil.copyfile(REPO_ROOT / ".github" / "scripts" / name, shared_scripts / name)
    if missing is not None:
        (installed / missing).unlink()
    if unrelated:
        path = installed / "vendored_guide_adoption_report.py"
        with path.open("a", encoding="utf-8") as stream:
            stream.write(
                '\nraise ModuleNotFoundError("missing fixture module", name="fixture_dependency")\n'
            )
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(installed / SCRIPT_PATH.name),
            "--repo-root",
            str(root),
            "vendored-guides",
            *VENDORED_MODULES,
        ],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if missing is not None:
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Vendored guide report installation is incomplete." in result.stderr
    elif unrelated:
        assert result.returncode != 0
        assert "missing fixture module" in result.stderr
        assert "installation is incomplete" not in result.stderr
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Vendored instruction guides" in result.stdout


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("uppercase", [False, True])
def test_vendored_report_identifies_supplied_digest_equality(
    tmp_path: Path, uppercase: bool
) -> None:
    """A matching digest establishes byte equality and keeps authority checks separate."""
    root, evidence, _, _ = _vendored_checkout(tmp_path)
    report = _vendored_report(root, evidence, [], uppercase_digest=uppercase)
    assert "Evidence file SHA-256 matches the supplied digest." in report
    evidence_summary = next(
        line for line in report.splitlines() if line.startswith("Evidence file SHA-256")
    )
    assert (
        "The report verifies a current action result only when the supplied records and "
        "observed local effects agree." in evidence_summary
    )
    assert "Actor authority and upstream attribution depend on the independent review." in report
    assert "Disposition: Verified unchanged retention" in _powershell_vendored_report_lines(report)


@pytest.mark.upstream_template_only
def test_vendored_evidence_normalizes_decoder_value_error(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """The loader and command report a symbolic decoder failure through the same boundary."""
    loader = importlib.import_module("vendored_guide_adoption_evidence")
    root, evidence, _, _ = _vendored_checkout(tmp_path)
    _vendored_report(root, evidence, [])
    content = evidence.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    error = ValueError("Symbolic decoder failure")
    original_loads = loader.json.loads

    def decode(document: str | bytes | bytearray, *args: Any, **kwargs: Any) -> Any:
        if document == content:
            raise error
        return original_loads(document, *args, **kwargs)

    message = "Unable to read the selected vendored guide evidence."
    with monkeypatch.context() as patch:
        patch.setattr(loader.json, "loads", decode)
        with pytest.raises(loader.GuideEvidenceError, match=message) as rejected:
            loader.load_evidence(
                evidence,
                root,
                VENDORED_TASK,
                {VENDORED_GUIDE_PATH},
                expected_sha256=digest,
            )
        assert rejected.value.__cause__ is error

        stdout = io.StringIO()
        patch.setattr(
            quality_reports, "run_report", partial(quality_reports.run_report, stdout=stdout)
        )
        with pytest.raises(SystemExit) as exited:
            quality_reports.main(
                [
                    "--repo-root",
                    str(root),
                    "vendored-guides",
                    *VENDORED_MODULES,
                    "--guide-evidence",
                    str(evidence),
                    "--guide-task",
                    VENDORED_TASK,
                    "--expected-guide-evidence-sha256",
                    digest,
                ]
            )
        assert exited.value.code == 1
    assert (
        stdout.getvalue() == "Vendored instruction guides, module selection from explicit flags.\n"
    )
    assert capsys.readouterr().err == f"ERROR: Vendored guide evidence rejected. {message}\n"


@pytest.mark.upstream_template_only
def test_vendored_evidence_limits_read_size_and_reports_oversize(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The bounded read and the native threshold diagnostic test distinct properties."""
    loader = importlib.import_module("vendored_guide_adoption_evidence")
    root, evidence, _, _ = _vendored_checkout(tmp_path)
    _vendored_report(root, evidence, [])
    payload = evidence.read_bytes()
    cap = 64 * 1024
    valid = payload.ljust(cap, b" ")
    evidence.write_bytes(valid)
    actual_open = Path.open
    read_counts: list[int] = []

    def observe_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        stream = actual_open(path, *args, **kwargs)
        if path != evidence:
            return stream
        wrapper = MagicMock()
        wrapper.__enter__.return_value = wrapper
        wrapper.__exit__.side_effect = stream.__exit__

        def read(size: int) -> bytes:
            read_counts.append(size)
            data = stream.read(size)
            assert isinstance(data, bytes)
            return data

        wrapper.read.side_effect = read
        return wrapper

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", observe_open)
        loaded = loader.load_evidence(
            evidence,
            root,
            VENDORED_TASK,
            {VENDORED_GUIDE_PATH},
            expected_sha256=hashlib.sha256(valid).hexdigest(),
        )
        assert loaded.corroborated
        with actual_open(evidence, "wb") as stream:
            stream.write(valid + b" ")
        with pytest.raises(loader.GuideEvidenceError, match="exceeds its byte limit"):
            loader.load_evidence(evidence, root, VENDORED_TASK, {VENDORED_GUIDE_PATH})
    assert read_counts == [cap + 1, cap + 1]
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPT_PATH),
            "--repo-root",
            str(root),
            "vendored-guides",
            "--guide-evidence",
            str(evidence),
            "--guide-task",
            VENDORED_TASK,
        ],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "The vendored guide evidence exceeds its byte limit." in result.stderr


@pytest.mark.upstream_template_only
def test_vendored_evidence_refuses_external_symlink_before_open(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A matching digest does not allow a file alias to be opened as evidence."""
    loader = importlib.import_module("vendored_guide_adoption_evidence")
    root, evidence, _, _ = _vendored_checkout(tmp_path)
    _vendored_report(root, evidence, [])
    expected = hashlib.sha256(evidence.read_bytes()).hexdigest()
    alias = evidence.with_name("alias.json")
    original_open = Path.open
    original_resolve = Path.resolve
    try:
        alias.symlink_to(evidence)
    except OSError:
        # Some Windows hosts cannot create symlinks. Model only the resolver result.
        def resolve(path: Path, *args: Any, **kwargs: Any) -> Path:
            return evidence if path == alias else original_resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", resolve)

    def open_without_alias(path: Path, *args: Any, **kwargs: Any) -> Any:
        assert path != alias, "Rejected evidence alias was opened"
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_without_alias)
    assert loader.load_evidence(
        evidence, root, VENDORED_TASK, {VENDORED_GUIDE_PATH}, expected_sha256=expected
    ).corroborated
    with pytest.raises(loader.GuideEvidenceError, match="ordinary evidence file"):
        loader.load_evidence(
            alias, root, VENDORED_TASK, {VENDORED_GUIDE_PATH}, expected_sha256=expected
        )


@pytest.mark.upstream_template_only
def test_vendored_metadata_failure_preserves_independently_documented_fork(tmp_path: Path) -> None:
    """Validate exact metadata reconstruction and report a subsequent authorized body fork."""
    root, evidence, source, origin = _vendored_checkout(tmp_path)
    derivative = source.replace(b"2.47.20261206.0", b"2.47.20261208.0", 1).replace(
        b"- **Last Updated:** 2026-12-06", b"- **Last Updated:** 2026-12-08", 1
    )
    assert derivative != source
    first = _vendored_action(root, "metadata-only", VENDORED_IMPORT, _vendored_blob(derivative))
    _write_bytes(root, VENDORED_GUIDE_PATH, derivative)
    assert "Verified authorized metadata-only divergence" in _vendored_report(
        root, evidence, [first]
    )
    receipt = first.pop("receipt")
    unobserved = _vendored_report(root, evidence, [first])
    assert "Metadata-only candidate lacks a matching action receipt" in unobserved
    assert "Verified authorized metadata-only divergence" not in unobserved
    first["receipt"] = receipt
    head = _run_git(root, "rev-parse", "HEAD")
    actual = derivative + b"\nAuthorized local fork note.\n"
    description = "Preserve the local fork note."
    fork = _vendored_action(root, "fork", _vendored_blob(derivative), _vendored_blob(actual))
    fork["grant"]["effective_difference"] = description
    fork["receipt"]["effective_difference"] = description
    _write_bytes(root, VENDORED_GUIDE_PATH, actual)
    _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(origin, description))
    report = _vendored_report(root, evidence, [first, fork])
    assert "Metadata-only reconstruction did not reproduce the complete imported blob." in report
    assert "Verified deliberate fork" in report
    assert "Maintain the local guide (Maintainer, Independent owner policy record)" in report
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == actual
    assert _run_git(root, "rev-parse", "HEAD") == head


def _powershell_vendored_report_lines(report: str) -> list[str]:
    """Read the fields belonging to the PowerShell guide."""
    _, heading, fields = report.partition(f"  {VENDORED_GUIDE_PATH} (powershell)\n")
    assert heading
    lines = []
    for line in fields.splitlines():
        if not line.startswith("    "):
            break
        lines.append(line.strip())
    return lines


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("field", "wrong"),
    [
        ("task", "previous-task"),
        ("checkout", "/another-checkout"),
        ("path", ".github/instructions/terraform.instructions.md"),
        ("action", "fork"),
        ("prior_import", "a" * 40),
        ("before", "b" * 40),
    ],
)
def test_excluded_removal_checks_each_grant_binding(tmp_path: Path, field: str, wrong: str) -> None:
    """Each altered grant is refused even when independently recorded absence is valid."""
    root, evidence, _, _ = _vendored_checkout(tmp_path)
    action = _vendored_action(root, "remove", VENDORED_IMPORT, None)
    excluded = ("--retained-module", "agent-instructions")
    (root / VENDORED_GUIDE_PATH).unlink()
    valid = _powershell_vendored_report_lines(
        _vendored_report(root, evidence, [action], modules=excluded)
    )
    assert any(line.startswith("Disposition: Verified authorized removal") for line in valid)
    action["grant"][field] = wrong
    rejected = _powershell_vendored_report_lines(
        _vendored_report(root, evidence, [action], modules=excluded)
    )
    assert "Disposition: Excluded, destination absent, no removal established" in rejected
    assert not any("Verified authorized removal" in line for line in rejected)
    assert not (root / VENDORED_GUIDE_PATH).exists()


@pytest.mark.upstream_template_only
def test_excluded_vendored_removal_needs_attributable_observed_absence(tmp_path: Path) -> None:
    """Recorded or planned deletion remains distinct from an observed effect."""
    root, evidence, source, _ = _vendored_checkout(tmp_path)
    action = _vendored_action(root, "remove", VENDORED_IMPORT, None)
    excluded = ("--retained-module", "agent-instructions")
    first = _vendored_report(root, evidence, [action], modules=excluded)
    assert "Protected removal planned or effect unverified" in first
    assert "Verified unchanged retention" not in first
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == source
    action["decision"]["status"] = "declined"
    declined = _vendored_report(root, evidence, [action], modules=excluded)
    assert "Declined protected remove." in declined
    assert "Verified authorized removal" not in declined
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == source
    action["decision"]["status"] = "approved"
    marker = (
        "template_sync:\n"
        "  included_modules: [agent-instructions]\n"
        "  protected_file_decisions:\n"
        f"    - path: {VENDORED_GUIDE_PATH}\n"
        "      decision: REMOVE-LOCAL\n"
    )
    _write_text(root, ".template-sync/marker.yml", marker)
    present = _powershell_vendored_report_lines(
        _vendored_report(root, evidence, [action], modules=excluded)
    )
    assert "Disposition: Excluded, removal decision recorded, applied removal unverified" in present
    assert "Recorded protected decision: REMOVE-LOCAL" in present
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == source
    (root / VENDORED_GUIDE_PATH).unlink()
    receipt = action.pop("receipt")
    missing_receipt = _vendored_report(root, evidence, [action], modules=excluded)
    assert "Disposition: Excluded, destination absent, no removal established" in (
        _powershell_vendored_report_lines(missing_receipt)
    )
    action["receipt"] = receipt
    observed = _vendored_report(root, root / ".." / evidence.name, [action], modules=excluded)
    assert "Verified authorized removal" in observed
    assert "Verified unchanged retention" not in observed
    assert not (root / VENDORED_GUIDE_PATH).exists()


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("present", "expected"),
    [
        pytest.param(
            True,
            "Excluded, recorded decision to keep the local destination",
            id="present",
        ),
        pytest.param(False, "Excluded, destination absent, no removal established", id="absent"),
    ],
)
def test_excluded_vendored_skip_preserves_the_recorded_disposition(
    tmp_path: Path, present: bool, expected: str
) -> None:
    """A recorded skip keeps a present guide and leaves any removal unverified."""
    root, evidence, source, _ = _vendored_checkout(tmp_path)
    marker = (
        "template_sync:\n"
        "  included_modules: [agent-instructions]\n"
        "  protected_file_decisions:\n"
        f"    - path: {VENDORED_GUIDE_PATH}\n"
        "      decision: SKIP\n"
    ).encode()
    _write_bytes(root, ".template-sync/marker.yml", marker)
    target = root / VENDORED_GUIDE_PATH
    if not present:
        target.unlink()
    head = _run_git(root, "rev-parse", "HEAD")
    index = (root / ".git/index").read_bytes()

    report = _vendored_report(root, evidence, [])

    assert "module selection from the repository marker" in report
    lines = _powershell_vendored_report_lines(report)
    dispositions = [line for line in lines if line.startswith("Disposition: ")]
    assert dispositions == [f"Disposition: {expected}"]
    assert "Recorded protected decision: SKIP" in lines
    if present:
        assert target.read_bytes() == source
    else:
        assert not target.exists()
    assert (root / ".template-sync/marker.yml").read_bytes() == marker
    assert _run_git(root, "rev-parse", "HEAD") == head
    assert (root / ".git/index").read_bytes() == index


@pytest.mark.upstream_template_only
def test_vendored_refresh_binds_new_pin_origin_and_worktree(tmp_path: Path) -> None:
    """Report the refreshed working guide only when exact new source and effect agree."""
    root, evidence, source, origin = _vendored_checkout(tmp_path)
    head = _run_git(root, "rev-parse", "HEAD")
    git_index = (root / ".git/index").read_bytes()
    upstream = tmp_path / "selected-upstream"
    upstream.mkdir()
    _init_repo(upstream)
    upstream_path = "powershell.instructions.md"
    origin_url = "https://github.com/franklesniak/PSStyleGuide.git"
    _run_git(upstream, "remote", "add", "origin", origin_url)
    _write_bytes(upstream, ".gitattributes", b"*.md text eol=lf\n")
    fresh_source = source.replace(b"2.47.20261206.0", b"2.48.20261207.0", 1).replace(
        b"2026-12-06", b"2026-12-07", 1
    )
    _write_bytes(upstream, upstream_path, fresh_source)
    _run_git(upstream, "add", "--", ".")
    _run_git(upstream, "-c", "commit.gpgsign=false", "commit", "-m", "Reviewed refresh")
    new_commit = _run_git(upstream, "rev-parse", "HEAD")
    fresh_blob = _vendored_blob(fresh_source)
    new_origin = (
        origin.replace(b"5de80f8d52028efa666042ffa9733dd63ef19534", new_commit.encode())
        .replace(VENDORED_IMPORT.encode(), fresh_blob.encode(), 1)
        .replace(b"2.47.20261206.0", b"2.48.20261207.0", 1)
        .replace(b"2026-12-06", b"2026-12-07", 1)
    )
    local_note = b"\nPreviously authorized local difference.\n"
    before, after = source + local_note, fresh_source + local_note
    description = "Preserve the same local note across the refresh."
    _write_bytes(root, VENDORED_GUIDE_PATH, before)
    before_blob = _run_git(root, "hash-object", "-w", "--", VENDORED_GUIDE_PATH)
    assert before_blob == _vendored_blob(before)
    action = _vendored_action(root, "refresh", before_blob, _vendored_blob(after))
    action["reviewed_source"] = {
        "id": "external-source",
        "actor": "Source reviewer",
        "status": "verified",
        "reference": "Reviewed exact immutable commit and source path bytes",
        "repository": "franklesniak/PSStyleGuide",
        "revision": new_commit,
        "source_path": upstream_path,
        "destination": VENDORED_GUIDE_PATH,
        "checkout": upstream.as_posix(),
        "blob": fresh_blob,
        "imported_version": "2.48.20261207.0",
        "imported_date": "2026-12-07",
    }
    action["decision"]["reviewed_source_id"] = "external-source"
    action["grant"]["reviewed_source_id"] = "external-source"
    action["grant"]["preserved_difference"] = description
    action["receipt"]["preserved_difference"] = description
    assert "Verified authorized refresh" not in _vendored_report(root, evidence, [action])
    _write_bytes(root, VENDORED_GUIDE_PATH, after)
    _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(new_origin, description))
    approved = _vendored_report(root, evidence, [action])
    assert "Verified authorized refresh" in approved and fresh_blob in approved
    assert _run_git(root, "rev-parse", "HEAD") == head
    assert (root / ".git/index").read_bytes() == git_index

    _run_git(root, "add", "--", VENDORED_GUIDE_PATH, VENDORED_ORIGIN_PATH)
    _run_git(root, "-c", "commit.gpgsign=false", "commit", "-m", "Record the approved refresh")
    head = _run_git(root, "rev-parse", "HEAD")
    git_index = (root / ".git/index").read_bytes()
    assert _run_git(root, "rev-parse", f"HEAD:{VENDORED_GUIDE_PATH}") == _vendored_blob(after)
    live_change = after + b"\nOnly the working guide changed.\n"
    _write_bytes(root, VENDORED_GUIDE_PATH, live_change)
    live_rejected = _powershell_vendored_report_lines(_vendored_report(root, evidence, [action]))
    assert any(
        "The live candidate does not establish the authorized refresh effect." in line
        for line in live_rejected
    ), live_rejected
    assert not any("Verified authorized refresh" in line for line in live_rejected)
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == live_change
    assert (root / ".git/index").read_bytes() == git_index
    assert _run_git(root, "rev-parse", "HEAD") == head
    _write_bytes(root, VENDORED_GUIDE_PATH, after)
    _write_bytes(upstream, upstream_path, b"Unreviewed upstream working tree edit.\n")
    assert "Verified authorized refresh" in _vendored_report(root, evidence, [action])
    grant = action.pop("grant")
    assert "Verified authorized refresh" not in _vendored_report(root, evidence, [action])
    action["grant"] = grant
    excluded = _vendored_report(
        root, evidence, [action], modules=("--retained-module", "agent-instructions")
    )
    assert "Action requires the retained module selection" in excluded
    assert "Verified authorized refresh" not in excluded

    absent_revision = "b" * 40
    action["reviewed_source"]["revision"] = absent_revision
    wrong_revision = _vendored_report(root, evidence, [action])
    assert "working origin record does not match" in wrong_revision
    assert "Verified authorized refresh" not in wrong_revision
    _write_bytes(
        root,
        VENDORED_ORIGIN_PATH,
        _vendored_difference(
            new_origin.replace(new_commit.encode(), absent_revision.encode()), description
        ),
    )
    coherent_fake_pin = _vendored_report(root, evidence, [action])
    assert "exact source commit and guide bytes could not be verified" in coherent_fake_pin
    assert "Verified authorized refresh" not in coherent_fake_pin
    action["reviewed_source"]["revision"] = new_commit
    _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(new_origin, description))

    _run_git(upstream, "remote", "set-url", "origin", "https://github.com/other/PSStyleGuide.git")
    assert "Verified authorized refresh" not in _vendored_report(root, evidence, [action])
    _run_git(upstream, "remote", "set-url", "origin", origin_url)
    action["grant"]["before"] = action["receipt"]["before"] = "c" * 40
    missing_before = _vendored_report(root, evidence, [action])
    assert "captured pre-refresh guide bytes are unavailable" in missing_before
    assert "Verified authorized refresh" not in missing_before
    action["grant"]["before"] = action["receipt"]["before"] = before_blob

    _write_bytes(root, VENDORED_GUIDE_PATH, fresh_source)
    action["grant"]["after"] = action["receipt"]["after"] = fresh_blob
    lost_note = _vendored_report(root, evidence, [action])
    assert "prior local change replayed" in lost_note
    assert "Verified authorized refresh" not in lost_note
    _write_bytes(root, VENDORED_GUIDE_PATH, after)
    action["grant"]["after"] = action["receipt"]["after"] = _vendored_blob(after)
    assert "Verified authorized refresh" in _vendored_report(root, evidence, [action])

    _write_bytes(root, VENDORED_GUIDE_PATH, fresh_source)
    for record in (action["grant"], action["receipt"]):
        record.update(before=VENDORED_IMPORT, after=fresh_blob)
        record.pop("preserved_difference")
    false_origin = _vendored_report(root, evidence, [action])
    assert "origin records a local difference absent" in false_origin
    assert "Verified authorized refresh" not in false_origin
    _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(new_origin, "None."))
    assert "Verified authorized refresh" in _vendored_report(root, evidence, [action])
    action["grant"]["preserved_difference"] = description
    bad_grant = _vendored_report(root, evidence, [action])
    assert "no local change to preserve" in bad_grant
    assert "Verified authorized refresh" not in bad_grant

    _write_bytes(root, VENDORED_GUIDE_PATH, after)
    _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(new_origin, description))
    for record in (action["grant"], action["receipt"]):
        record.update(
            before=before_blob, after=_vendored_blob(after), preserved_difference=description
        )
    action["reviewed_source"]["destination"] = "another/powershell.instructions.md"
    assert "Verified authorized refresh" not in _vendored_report(root, evidence, [action])
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == after and _run_git(
        root, "rev-parse", "HEAD"
    ) == head
    assert (root / ".git/index").read_bytes() == git_index

    conflict = fresh_source + b"\nCompeting upstream change to the same tail.\n"
    _write_bytes(upstream, upstream_path, conflict)
    _run_git(upstream, "add", "--", upstream_path)
    _run_git(upstream, "-c", "commit.gpgsign=false", "commit", "-m", "Overlapping refresh")
    conflict_commit = _run_git(upstream, "rev-parse", "HEAD")
    conflict_blob = _vendored_blob(conflict)
    action["reviewed_source"].update(
        destination=VENDORED_GUIDE_PATH, revision=conflict_commit, blob=conflict_blob
    )
    conflict_origin = new_origin.replace(new_commit.encode(), conflict_commit.encode()).replace(
        fresh_blob.encode(), conflict_blob.encode()
    )
    _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(conflict_origin, description))
    unresolved = _vendored_report(root, evidence, [action])
    assert "local change could not be replayed cleanly" in unresolved
    assert "Verified authorized refresh" not in unresolved


@pytest.mark.upstream_template_only
def test_vendored_refresh_history_establishes_later_import(tmp_path: Path) -> None:
    """Archive exact source changes without treating earlier grants as current authority."""
    root, evidence, initial, initial_origin = _vendored_checkout(tmp_path)
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _init_repo(upstream)
    source_path = "powershell.instructions.md"
    repository = "franklesniak/PSStyleGuide"
    _run_git(upstream, "remote", "add", "origin", f"https://github.com/{repository}.git")
    _write_bytes(upstream, ".gitattributes", b"*.md text eol=lf\n")
    _run_git(upstream, "add", "--", ".gitattributes")
    note = b"\nLocal policy to preserve.\n"
    difference = "Keep the separately authorized local policy."
    original_revision = b"5de80f8d52028efa666042ffa9733dd63ef19534"
    before = initial + note

    def store(content: bytes) -> str:
        """Save exact fixture bytes in the candidate Git object database."""
        result = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=root,
            input=content,
            check=True,
            capture_output=True,
        )
        saved = result.stdout.decode("ascii").strip()
        assert saved == _vendored_blob(content)
        return saved

    def install_refresh(
        version: str, date: str, prior: str, before: bytes
    ) -> tuple[dict[str, Any], bytes, str]:
        """Give the selected upstream a real commit and write the exact working result."""
        imported = initial.replace(b"2.47.20261206.0", version.encode(), 1).replace(
            b"2026-12-06", date.encode(), 1
        )
        _write_bytes(upstream, source_path, imported)
        _run_git(upstream, "add", "--", source_path)
        _run_git(upstream, "-c", "commit.gpgsign=false", "commit", "-m", version)
        revision = _run_git(upstream, "rev-parse", "HEAD")
        pinned_blob = store(imported)
        installed = imported + note
        origin = (
            initial_origin.replace(original_revision, revision.encode())
            .replace(VENDORED_IMPORT.encode(), pinned_blob.encode(), 1)
            .replace(b"2.47.20261206.0", version.encode(), 1)
            .replace(b"2026-12-06", date.encode(), 1)
        )
        origin = _vendored_difference(origin, difference)
        _write_bytes(root, VENDORED_GUIDE_PATH, installed)
        _write_bytes(root, VENDORED_ORIGIN_PATH, origin)
        action = _vendored_action(root, "refresh", store(before), store(installed))
        action["reviewed_source"] = {
            "id": f"review-{version}",
            "actor": "Source reviewer",
            "reference": f"Reviewed upstream source {revision}",
            "status": "verified",
            "repository": repository,
            "revision": revision,
            "source_path": source_path,
            "destination": VENDORED_GUIDE_PATH,
            "checkout": upstream.as_posix(),
            "blob": pinned_blob,
            "imported_version": version,
            "imported_date": date,
        }
        for record in (action["decision"], action["grant"]):
            record.update(prior_import=prior, reviewed_source_id=f"review-{version}")
        action["receipt"]["origin_blob"] = store(origin)
        action["receipt"]["preserved_difference"] = difference
        action["grant"]["preserved_difference"] = difference
        return action, installed, pinned_blob

    old_fork = _vendored_action(root, "fork", VENDORED_IMPORT, store(before))
    for record in (old_fork["grant"], old_fork["receipt"]):
        record.update(task="fork-adoption", effective_difference=difference)
    first, first_result, first_import = install_refresh(
        "2.48.20261207.0", "2026-12-07", VENDORED_IMPORT, before
    )
    fresh = _vendored_report(root, evidence, [first], history=(old_fork,))
    assert "Verified authorized refresh" in fresh
    assert f"Expected imported Git blob: {first_import}" in fresh
    assert (
        "Original import:" in fresh
        and "Candidate origin differs from the reviewed pin" not in fresh
    )
    for record in (first["grant"], first["receipt"]):
        record["task"] = "first-refresh-adoption"

    archived = _vendored_report(root, evidence, [], history=(old_fork, first))
    assert "The archived outcome matches the live guide" in archived
    assert "Historical deliberate fork recorded" in archived
    assert f"Expected imported Git blob: {first_import}" in archived
    assert "Local Git objects match the supplied archived refresh source record." in archived
    assert "Current-task" not in archived

    candidate_paths = (VENDORED_GUIDE_PATH, VENDORED_ORIGIN_PATH, ".git/HEAD", ".git/index")
    candidate_before = tuple((root / path).read_bytes() for path in candidate_paths)
    without_digest = _vendored_report(
        root, evidence, [], history=(old_fork, first), corroborate_fixture=False
    )
    assert "Evidence records are uncorroborated. No expected digest was supplied." in without_digest
    assert f"Expected imported Git blob: {VENDORED_IMPORT}" in without_digest
    assert f"Expected imported Git blob: {first_import}" not in without_digest
    assert "Original import:" not in without_digest
    assert "Verified historical refresh" not in without_digest
    assert "Historical deliberate fork" not in without_digest
    assert "The archived outcome matches the live guide" not in without_digest
    assert tuple((root / path).read_bytes() for path in candidate_paths) == candidate_before

    recorded_origin = (root / VENDORED_ORIGIN_PATH).read_bytes()
    legacy_origin = _without_import_metadata(recorded_origin, b"Version", b"Last Updated")
    _write_bytes(root, VENDORED_ORIGIN_PATH, legacy_origin)
    live_without_metadata = _vendored_report(root, evidence, [], history=(old_fork, first))
    assert "The archived outcome matches the live guide" not in live_without_metadata
    assert "Imported version is missing." in live_without_metadata
    assert "Imported last-updated date is missing." in live_without_metadata
    incomplete_archive = deepcopy(first)
    incomplete_archive["receipt"]["origin_blob"] = store(legacy_origin)
    archive_without_metadata = _vendored_report(
        root, evidence, [], history=(old_fork, incomplete_archive)
    )
    assert "Historical refresh chain unverified" in archive_without_metadata
    assert "Verified historical refresh" not in archive_without_metadata
    _write_bytes(root, VENDORED_ORIGIN_PATH, recorded_origin)
    second, second_result, second_import = install_refresh(
        "2.49.20261208.0", "2026-12-08", first_import, first_result
    )
    latest = _vendored_report(root, evidence, [second], history=(old_fork, first))
    assert f"Verified authorized refresh, prior import {first_import}" in latest
    assert f"Expected imported Git blob: {second_import}" in latest
    assert "Original import:" in latest and "Historical deliberate fork recorded" in latest
    assert "The archived outcome matches the live guide" not in latest
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == second_result

    missing_history = _vendored_report(root, evidence, [second])
    assert "Current-task protected grant unverified" in missing_history
    assert "Verified authorized refresh" not in missing_history
    origin_blob = first["receipt"].pop("origin_blob")
    bad_history = _vendored_report(root, evidence, [second], history=(old_fork, first))
    assert "Historical refresh chain unverified" in bad_history
    assert "Verified authorized refresh" not in bad_history
    first["receipt"]["origin_blob"] = "e" * 40
    missing_origin = _vendored_report(root, evidence, [second], history=(old_fork, first))
    assert "archived origin or result is unavailable" in missing_origin
    assert "Verified authorized refresh" not in missing_origin
    first["receipt"]["origin_blob"] = origin_blob
    later_without_grant = _vendored_report(root, evidence, [first], history=(old_fork, first))
    assert "Current-task protected grant unverified" in later_without_grant
    assert "Verified authorized refresh" not in later_without_grant
    for record in (second["grant"], second["receipt"]):
        record["task"] = "second-refresh-adoption"
    archived_latest = _vendored_report(root, evidence, [], history=(old_fork, first, second))
    assert archived_latest.count("refresh result: Verified historical refresh.") == 2
    assert "The archived outcome matches the live guide" in archived_latest
    assert f"Expected imported Git blob: {second_import}" in archived_latest


@pytest.mark.upstream_template_only
def test_historical_vendored_fork_survives_later_task_and_drift(tmp_path: Path) -> None:
    """A past fork stays visible when a new task has no current permission."""
    root, evidence, source, origin = _vendored_checkout(tmp_path)
    body = source + b"\nPreviously approved local text.\n"
    difference = "Retain the previously approved local text."
    historical = _vendored_action(root, "fork", VENDORED_IMPORT, _vendored_blob(body))
    historical["grant"]["effective_difference"] = difference
    historical["receipt"]["effective_difference"] = difference
    historical["grant"]["task"] = "initial-adoption"
    historical["receipt"]["task"] = "initial-adoption"
    _write_bytes(root, VENDORED_GUIDE_PATH, body)
    _write_bytes(root, VENDORED_ORIGIN_PATH, _vendored_difference(origin, difference))
    actual = _vendored_report(root, evidence, [historical], history=(historical,))
    assert "Historical deliberate fork matches the current candidate" in actual
    assert difference in actual
    assert "Historical grant for task initial-adoption" in actual
    assert "Current-task protected grant unverified" in actual
    assert "Verified deliberate fork" not in actual
    assert "Git storage bytes first differ at offset" in actual

    live_drift = body + b"\nLater unapproved edit.\n"
    _write_bytes(root, VENDORED_GUIDE_PATH, live_drift)
    changed = _vendored_report(root, evidence, [], history=(historical,))
    assert "Unexplained drift" in changed
    assert (
        "Historical deliberate fork recorded; current effect differs or is unverified." in changed
    )
    assert difference in changed
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == live_drift


def _terraform_report_section(report: str) -> str:
    """Isolate the Terraform observations from the other guide's observations."""
    _, heading, section = report.partition(f"  {TERRAFORM_GUIDE_PATH} (terraform)\n")
    assert heading
    return section


def _powershell_report_section(report: str) -> str:
    """Isolate PowerShell fields so Terraform cannot satisfy a history assertion."""
    return "\n".join(_powershell_vendored_report_lines(report))


def _prior_powershell_origin(
    origin: bytes, archived: tuple[str, str, str, str, str] = POWERSHELL_ARCHIVED_IMPORTS[0]
) -> bytes:
    """Build the former exact PowerShell identity without changing Terraform."""
    header, heading, rest = origin.partition(b"\n## PowerShell\n")
    assert heading
    entry, ending, suffix = rest.partition(b"<!-- template-sync: end powershell-reference-only -->")
    assert ending
    for current, previous in (
        (b"5de80f8d52028efa666042ffa9733dd63ef19534", archived[1].encode()),
        (VENDORED_IMPORT.encode(), archived[2].encode()),
        (b"2.47.20261206.0", archived[3].encode()),
        (b"2026-12-06", archived[4].encode()),
    ):
        assert current in entry
        entry = entry.replace(current, previous)
    return header + heading + entry + ending + suffix


def _prior_terraform_origin(origin: bytes) -> bytes:
    """Build the former exact Terraform origin identity in the candidate record."""
    header, heading, entry = origin.partition(b"\n## Terraform\n")
    assert heading
    return (
        header
        + heading
        + (
            entry.replace(
                b"757059637ad94854c31d64eca35436a0c36c9a1c",
                b"71202772d69689ffc0336bd3532e711b27e633bf",
            )
            .replace(TERRAFORM_IMPORT.encode(), TERRAFORM_PRIOR_IMPORT.encode())
            .replace(b"2.8.20261122.0", b"2.6.20260726.0")
            .replace(b"2026-11-22", b"2026-07-26")
        )
    )


@pytest.mark.upstream_template_only
def test_vendored_terraform_retention_requires_the_current_reviewed_import(tmp_path: Path) -> None:
    """A coherent candidate origin cannot replace the pinned Terraform producer."""
    root, evidence, source, origin = _vendored_checkout(
        tmp_path, guide_path=TERRAFORM_GUIDE_PATH, imported_blob=TERRAFORM_IMPORT
    )

    def report() -> str:
        return _terraform_report_section(
            _vendored_report(root, evidence, [], modules=TERRAFORM_MODULES)
        )

    initial = report()
    assert "Disposition: Verified unchanged retention" in initial
    assert f"Expected imported Git blob: {TERRAFORM_IMPORT}" in initial
    assert f"Observed Git storage blob: {TERRAFORM_IMPORT}" in initial
    assert (root / TERRAFORM_GUIDE_PATH).read_bytes() == source
    assert (root / VENDORED_ORIGIN_PATH).read_bytes() == origin

    for omitted in ((b"Version",), (b"Last Updated",), (b"Version", b"Last Updated")):
        _write_bytes(root, VENDORED_ORIGIN_PATH, _without_import_metadata(origin, *omitted))
        legacy = report()
        assert "Disposition: Verified unchanged retention" in legacy
        assert "Matches the required fields of the built-in source pin." in legacy
    for original_value, different_value, label in (
        (b"2.8.20261122.0", b"2.8.20261123.0", "Imported version"),
        (b"2026-11-22", b"2026-11-23", "Imported last-updated date"),
    ):
        _write_bytes(root, VENDORED_ORIGIN_PATH, origin.replace(original_value, different_value))
        bad_metadata = report()
        assert "Disposition: Retained, origin unverified" in bad_metadata
        assert f"{label} differs from the reviewed pin." in bad_metadata

    foreign = source + b"\nCandidate-authored guide content.\n"
    foreign_blob = _vendored_blob(foreign)
    foreign_origin = origin.replace(
        b"franklesniak/TerraformStyleGuide", b"another-owner/TerraformStyleGuide"
    ).replace(TERRAFORM_IMPORT.encode(), foreign_blob.encode())
    _write_bytes(root, TERRAFORM_GUIDE_PATH, foreign)
    _write_bytes(root, VENDORED_ORIGIN_PATH, foreign_origin)
    mismatch = report()
    assert "Disposition: Retained, origin unverified" in mismatch
    assert "Candidate origin differs from the reviewed pin" in mismatch
    assert f"Expected imported Git blob: {TERRAFORM_IMPORT}" in mismatch
    assert f"Observed Git storage blob: {foreign_blob}" in mismatch
    assert (root / TERRAFORM_GUIDE_PATH).read_bytes() == foreign
    assert (root / VENDORED_ORIGIN_PATH).read_bytes() == foreign_origin


@pytest.mark.upstream_template_only
def test_vendored_terraform_prior_fork_can_match_as_history_only(tmp_path: Path) -> None:
    """Attribute a scoped old fork without substituting its source for today's import."""
    root, evidence, source, origin = _vendored_checkout(
        tmp_path, guide_path=TERRAFORM_GUIDE_PATH, imported_blob=TERRAFORM_IMPORT
    )
    forked = source + b"\nPreviously approved local fork body.\n"
    fork_blob = _vendored_blob(forked)
    difference = "Keep the earlier local fork."
    action = _vendored_action(
        root,
        "fork",
        TERRAFORM_PRIOR_IMPORT,
        fork_blob,
        path=TERRAFORM_GUIDE_PATH,
        prior_import=TERRAFORM_PRIOR_IMPORT,
    )
    for record in (action["grant"], action["receipt"]):
        record.update(task="earlier-terraform-adoption", effective_difference=difference)
    old_origin = _vendored_difference(
        _prior_terraform_origin(origin), difference, heading=b"Terraform"
    )
    _write_bytes(root, TERRAFORM_GUIDE_PATH, forked)
    _write_bytes(root, VENDORED_ORIGIN_PATH, old_origin)

    def report(*history: dict[str, Any]) -> str:
        return _terraform_report_section(
            _vendored_report(root, evidence, [action], modules=TERRAFORM_MODULES, history=history)
        )

    without_history = report()
    assert "Disposition: Retained, origin unverified" in without_history
    assert "Historical deliberate fork" not in without_history
    accepted = report(action)
    assert "Disposition: Historical deliberate fork matches the current candidate" in accepted
    assert f"Import at fork {TERRAFORM_PRIOR_IMPORT}, recorded result {fork_blob}" in accepted
    assert f"Expected imported Git blob: {TERRAFORM_IMPORT}" in accepted
    assert "Current-task protected grant unverified" in accepted
    assert "Verified deliberate fork" not in accepted

    legacy_origin = _without_import_metadata(old_origin, b"Version", b"Last Updated")
    _write_bytes(root, VENDORED_ORIGIN_PATH, legacy_origin)
    legacy_fork = report(action)
    assert "Disposition: Historical deliberate fork matches the current candidate" in legacy_fork
    assert "Current-task protected grant unverified" in legacy_fork
    assert "Verified deliberate fork" not in legacy_fork

    _write_bytes(
        root,
        VENDORED_ORIGIN_PATH,
        old_origin.replace(b"2.6.20260726.0", b"2.6.20260727.0"),
    )
    changed = report(action)
    assert "Disposition: Retained, origin unverified" in changed
    assert "Historical deliberate fork recorded; current effect differs or is unverified" in changed
    _write_bytes(root, VENDORED_ORIGIN_PATH, old_origin)
    for field, value in (
        ("checkout", "another-checkout"),
        ("path", ".other/terraform.instructions.md"),
        ("action", "refresh"),
        ("task", VENDORED_TASK),
        ("decision_id", "other-policy"),
        ("before_reference", None),
        ("effective_difference", "Unscoped change."),
    ):
        original = action["receipt"][field]
        action["receipt"][field] = value
        rejected = report(action)
        assert "Disposition: Retained, origin unverified" in rejected
        assert "Historical deliberate fork" not in rejected
        action["receipt"][field] = original
    assert (root / TERRAFORM_GUIDE_PATH).read_bytes() == forked
    assert (root / VENDORED_ORIGIN_PATH).read_bytes() == old_origin


@pytest.mark.upstream_template_only
def test_vendored_terraform_prior_refresh_requires_an_exact_archived_transition(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Prove the historical seed from scoped receipts and independently stored bytes."""
    reporter = cast(Any, importlib.import_module("vendored_guide_adoption_report"))
    # A small deterministic fixture exercises replay without fetching the old blob.
    old = b"# Old Terraform Guide\n"
    old_blob = _vendored_blob(old)
    monkeypatch.setattr(
        reporter,
        "PRIOR_TERRAFORM_IMPORT",
        replace(reporter.PRIOR_TERRAFORM_IMPORT, imported_blob=old_blob),
    )
    root, evidence, source, origin = _vendored_checkout(
        tmp_path, guide_path=TERRAFORM_GUIDE_PATH, imported_blob=TERRAFORM_IMPORT
    )
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _init_repo(upstream)
    upstream_path = "terraform.instructions.md"
    repository = "franklesniak/TerraformStyleGuide"
    _run_git(upstream, "remote", "add", "origin", f"https://github.com/{repository}.git")
    _write_bytes(upstream, upstream_path, source)
    _write_bytes(upstream, ".gitattributes", b"*.md text eol=lf\n")
    _run_git(upstream, "add", "--", ".")
    _run_git(upstream, "-c", "commit.gpgsign=false", "commit", "-m", "Publish fixture guide")
    revision = _run_git(upstream, "rev-parse", "HEAD")

    def report(*history: dict[str, Any]) -> str:
        return _terraform_report_section(
            _vendored_report(root, evidence, [], modules=TERRAFORM_MODULES, history=history)
        )

    old_origin = _prior_terraform_origin(origin).replace(
        TERRAFORM_PRIOR_IMPORT.encode(), old_blob.encode()
    )
    _write_bytes(root, TERRAFORM_GUIDE_PATH, old)
    _write_bytes(root, VENDORED_ORIGIN_PATH, old_origin)
    assert _run_git(root, "hash-object", "-w", "--", TERRAFORM_GUIDE_PATH) == old_blob
    old_pristine = report()
    assert "Disposition: Retained, origin unverified" in old_pristine
    assert f"Expected imported Git blob: {TERRAFORM_IMPORT}" in old_pristine
    assert f"Observed Git storage blob: {old_blob}" in old_pristine

    result_origin = origin.replace(b"757059637ad94854c31d64eca35436a0c36c9a1c", revision.encode())
    _write_bytes(root, TERRAFORM_GUIDE_PATH, source)
    _write_bytes(root, VENDORED_ORIGIN_PATH, result_origin)
    action = _vendored_action(
        root,
        "refresh",
        old_blob,
        TERRAFORM_IMPORT,
        path=TERRAFORM_GUIDE_PATH,
        prior_import=old_blob,
    )
    action["reviewed_source"] = {
        "id": "reviewed-terraform-source",
        "actor": "Source reviewer",
        "status": "verified",
        "reference": "Reviewed exact upstream object",
        "repository": repository,
        "revision": revision,
        "source_path": upstream_path,
        "destination": TERRAFORM_GUIDE_PATH,
        "checkout": upstream.as_posix(),
        "blob": TERRAFORM_IMPORT,
        "imported_version": "2.8.20261122.0",
        "imported_date": "2026-11-22",
    }
    for record in (action["decision"], action["grant"]):
        record["reviewed_source_id"] = "reviewed-terraform-source"
    for record in (action["grant"], action["receipt"]):
        record["task"] = "earlier-terraform-refresh"
    action["receipt"]["origin_blob"] = _run_git(
        root, "hash-object", "-w", "--", VENDORED_ORIGIN_PATH
    )

    accepted = report(action)
    assert "Disposition: Verified historical refresh" in accepted
    assert "The archived outcome matches the live guide" in accepted
    assert f"Origin: {repository}@{revision}:{upstream_path}" in accepted
    assert f"Expected imported Git blob: {TERRAFORM_IMPORT}" in accepted
    assert f"Original import: {repository}@71202772" in accepted
    assert f"blob {old_blob}" in accepted
    assert "Historical grant for task earlier-terraform-refresh." in accepted

    repeated = deepcopy(action)
    for record in (repeated["grant"], repeated["receipt"]):
        record["task"] = "later-terraform-refresh"
    ordered = report(action, repeated)
    assert ordered.count("refresh result: Verified historical refresh.") == 1
    assert "Historical refresh chain unverified" in ordered
    assert "The archived outcome matches the live guide" not in ordered

    # Even when the LIVE bytes and origin match the current static import, an invalid
    # historical claim must stay unverified instead of silently falling back to it.
    _write_bytes(root, VENDORED_ORIGIN_PATH, origin)
    for record, field, value in (
        ("decision", "prior_import", TERRAFORM_IMPORT),
        ("grant", "task", VENDORED_TASK),
        ("receipt", "origin_blob", None),
        ("receipt", "origin_blob", "f" * 40),
        ("receipt", "path", ".other/terraform.instructions.md"),
        ("receipt", "action", "fork"),
        ("reviewed_source", "repository", "another-owner/TerraformStyleGuide"),
    ):
        original = action[record][field]
        action[record][field] = value
        refused = report(action)
        assert "Disposition: Retained, origin unverified" in refused
        assert "Historical refresh chain unverified" in refused
        assert "Verified historical refresh" not in refused
        assert "Verified unchanged retention" not in refused
        action[record][field] = original
    assert (root / TERRAFORM_GUIDE_PATH).read_bytes() == source
    assert (root / VENDORED_ORIGIN_PATH).read_bytes() == origin


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("archived", POWERSHELL_ARCHIVED_IMPORTS, ids=["original", "receiver"])
def test_vendored_powershell_prior_fork_can_match_as_history_only(
    tmp_path: Path, archived: tuple[str, str, str, str, str]
) -> None:
    """Attribute a scoped old fork without substituting its source for today's import."""
    root, evidence, source, origin = _vendored_checkout(
        tmp_path, guide_path=VENDORED_GUIDE_PATH, imported_blob=VENDORED_IMPORT
    )
    forked = source + b"\nPreviously approved local fork body.\n"
    fork_blob = _vendored_blob(forked)
    difference = "Keep the earlier local fork."
    action = _vendored_action(
        root,
        "fork",
        archived[2],
        fork_blob,
        path=VENDORED_GUIDE_PATH,
        prior_import=archived[2],
    )
    for record in (action["grant"], action["receipt"]):
        record.update(task="earlier-powershell-adoption", effective_difference=difference)
    old_origin = _vendored_difference(
        _prior_powershell_origin(origin, archived), difference, heading=b"PowerShell"
    )
    _write_bytes(root, VENDORED_GUIDE_PATH, forked)
    _write_bytes(root, VENDORED_ORIGIN_PATH, old_origin)

    def report(*history: dict[str, Any]) -> str:
        return _powershell_report_section(
            _vendored_report(root, evidence, [action], modules=VENDORED_MODULES, history=history)
        )

    without_history = report()
    assert "Disposition: Retained, origin unverified" in without_history
    assert "Historical deliberate fork" not in without_history
    accepted = report(action)
    assert "Disposition: Historical deliberate fork matches the current candidate" in accepted
    assert f"Import at fork {archived[2]}, recorded result {fork_blob}" in accepted
    assert f"Expected imported Git blob: {VENDORED_IMPORT}" in accepted
    assert "Current-task protected grant unverified" in accepted
    assert "Verified deliberate fork" not in accepted

    legacy_origin = _without_import_metadata(old_origin, b"Version", b"Last Updated")
    _write_bytes(root, VENDORED_ORIGIN_PATH, legacy_origin)
    legacy_fork = report(action)
    assert "Disposition: Historical deliberate fork matches the current candidate" in legacy_fork
    assert "Current-task protected grant unverified" in legacy_fork
    assert "Verified deliberate fork" not in legacy_fork

    _write_bytes(
        root,
        VENDORED_ORIGIN_PATH,
        old_origin.replace(archived[3].encode(), b"9.99.20270101.0"),
    )
    changed = report(action)
    assert "Disposition: Retained, origin unverified" in changed
    assert "Historical deliberate fork recorded; current effect differs or is unverified" in changed
    _write_bytes(root, VENDORED_ORIGIN_PATH, old_origin)
    for field, value in (
        ("checkout", "another-checkout"),
        ("path", ".other/powershell.instructions.md"),
        ("action", "refresh"),
        ("task", VENDORED_TASK),
        ("decision_id", "other-policy"),
        ("before_reference", None),
        ("effective_difference", "Unscoped change."),
    ):
        original = action["receipt"][field]
        action["receipt"][field] = value
        rejected = report(action)
        assert "Disposition: Retained, origin unverified" in rejected
        assert "Historical deliberate fork" not in rejected
        action["receipt"][field] = original
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == forked
    assert (root / VENDORED_ORIGIN_PATH).read_bytes() == old_origin


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("archived", POWERSHELL_ARCHIVED_IMPORTS, ids=["original", "receiver"])
def test_vendored_powershell_prior_refresh_requires_an_exact_archived_transition(
    tmp_path: Path, monkeypatch: Any, archived: tuple[str, str, str, str, str]
) -> None:
    """Prove the historical seed from scoped receipts and independently stored bytes."""
    reporter = cast(Any, importlib.import_module("vendored_guide_adoption_report"))
    prior = getattr(reporter, archived[0])
    assert (
        prior.revision,
        prior.imported_blob,
        prior.imported_version,
        prior.imported_date,
    ) == archived[1:]
    # A small deterministic fixture exercises replay without fetching the old blob.
    old = b"# Old PowerShell Guide\n"
    old_blob = _vendored_blob(old)
    monkeypatch.setattr(
        reporter,
        archived[0],
        replace(prior, imported_blob=old_blob),
    )
    root, evidence, source, origin = _vendored_checkout(
        tmp_path, guide_path=VENDORED_GUIDE_PATH, imported_blob=VENDORED_IMPORT
    )
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _init_repo(upstream)
    upstream_path = "powershell.instructions.md"
    repository = "franklesniak/PSStyleGuide"
    _run_git(upstream, "remote", "add", "origin", f"https://github.com/{repository}.git")
    _write_bytes(upstream, upstream_path, source)
    _write_bytes(upstream, ".gitattributes", b"*.md text eol=lf\n")
    _run_git(upstream, "add", "--", ".")
    _run_git(upstream, "-c", "commit.gpgsign=false", "commit", "-m", "Publish fixture guide")
    revision = _run_git(upstream, "rev-parse", "HEAD")

    def report(*history: dict[str, Any]) -> str:
        return _powershell_report_section(
            _vendored_report(root, evidence, [], modules=VENDORED_MODULES, history=history)
        )

    old_origin = _prior_powershell_origin(origin, archived).replace(
        archived[2].encode(), old_blob.encode()
    )
    _write_bytes(root, VENDORED_GUIDE_PATH, old)
    _write_bytes(root, VENDORED_ORIGIN_PATH, old_origin)
    assert _run_git(root, "hash-object", "-w", "--", VENDORED_GUIDE_PATH) == old_blob
    old_pristine = report()
    assert "Disposition: Retained, origin unverified" in old_pristine
    assert f"Expected imported Git blob: {VENDORED_IMPORT}" in old_pristine
    assert f"Observed Git storage blob: {old_blob}" in old_pristine

    result_origin = origin.replace(b"5de80f8d52028efa666042ffa9733dd63ef19534", revision.encode())
    _write_bytes(root, VENDORED_GUIDE_PATH, source)
    _write_bytes(root, VENDORED_ORIGIN_PATH, result_origin)
    action = _vendored_action(
        root,
        "refresh",
        old_blob,
        VENDORED_IMPORT,
        path=VENDORED_GUIDE_PATH,
        prior_import=old_blob,
    )
    action["reviewed_source"] = {
        "id": "reviewed-powershell-source",
        "actor": "Source reviewer",
        "status": "verified",
        "reference": "Reviewed exact upstream object",
        "repository": repository,
        "revision": revision,
        "source_path": upstream_path,
        "destination": VENDORED_GUIDE_PATH,
        "checkout": upstream.as_posix(),
        "blob": VENDORED_IMPORT,
        "imported_version": "2.47.20261206.0",
        "imported_date": "2026-12-06",
    }
    for record in (action["decision"], action["grant"]):
        record["reviewed_source_id"] = "reviewed-powershell-source"
    for record in (action["grant"], action["receipt"]):
        record["task"] = "earlier-powershell-refresh"
    action["receipt"]["origin_blob"] = _run_git(
        root, "hash-object", "-w", "--", VENDORED_ORIGIN_PATH
    )

    accepted = report(action)
    assert "Disposition: Verified historical refresh" in accepted
    assert "The archived outcome matches the live guide" in accepted
    assert f"Origin: {repository}@{revision}:{upstream_path}" in accepted
    assert f"Expected imported Git blob: {VENDORED_IMPORT}" in accepted
    assert f"Original import: {repository}@{archived[1][:8]}" in accepted
    assert f"blob {old_blob}" in accepted
    assert "Historical grant for task earlier-powershell-refresh." in accepted

    repeated = deepcopy(action)
    for record in (repeated["grant"], repeated["receipt"]):
        record["task"] = "later-powershell-refresh"
    ordered = report(action, repeated)
    assert ordered.count("refresh result: Verified historical refresh.") == 1
    assert "Historical refresh chain unverified" in ordered
    assert "The archived outcome matches the live guide" not in ordered

    # Even when the LIVE bytes and origin match the current static import, an invalid
    # historical claim must stay unverified instead of silently falling back to it.
    _write_bytes(root, VENDORED_ORIGIN_PATH, origin)
    for record, field, value in (
        ("decision", "prior_import", VENDORED_IMPORT),
        ("grant", "task", VENDORED_TASK),
        ("receipt", "origin_blob", None),
        ("receipt", "origin_blob", "f" * 40),
        ("receipt", "path", ".other/powershell.instructions.md"),
        ("receipt", "action", "fork"),
        ("reviewed_source", "repository", "another-owner/PSStyleGuide"),
    ):
        original = action[record][field]
        action[record][field] = value
        refused = report(action)
        assert "Disposition: Retained, origin unverified" in refused
        assert "Historical refresh chain unverified" in refused
        assert "Verified historical refresh" not in refused
        assert "Verified unchanged retention" not in refused
        action[record][field] = original
    assert (root / VENDORED_GUIDE_PATH).read_bytes() == source
    assert (root / VENDORED_ORIGIN_PATH).read_bytes() == origin


def _write_npm_evidence_fixture(
    repo_root: Path, *, state: str, exit_status: int | None, report: object
) -> None:
    """Write a scope-bound npm capture and matching retained profile."""

    _write_text(
        repo_root, ".template-sync/marker.yml", "template_sync:\n  included_modules: [markdown]\n"
    )
    dependencies = {"example-cli": "1.0.0", "glob": "13.0.6"}
    manifest = json.dumps({"devDependencies": dependencies}).encode()
    lock = json.dumps(
        {
            "lockfileVersion": 3,
            "packages": {
                "": {"devDependencies": dependencies},
                "node_modules/example-cli": {
                    "version": "1.0.0",
                    "dependencies": {"example-parser": "1.0.0", "glob": "10.5.0"},
                },
                "node_modules/example-cli/node_modules/example-parser": {"version": "1.0.0"},
                "node_modules/example-cli/node_modules/glob": {
                    "version": "10.5.0",
                    "deprecated": "Example package deprecation declaration.",
                },
                "node_modules/glob": {"version": "13.0.6"},
            },
        }
    ).encode()
    _write_bytes(repo_root, "package.json", manifest)
    _write_bytes(repo_root, "package-lock.json", lock)
    capture = {
        "observed_date": "2026-12-04",
        "dependency_scope": ["prod", "dev"],
        "node_version": "v26.14.0",
        "npm_version": "11.7.0",
        "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
        "lock_sha256": hashlib.sha256(lock).hexdigest(),
        "threshold": "moderate",
        "capture_state": state,
        "exit_status": exit_status,
        "report": report,
    }
    _write_text(repo_root, "npm-evidence.json", json.dumps(capture))


@pytest.mark.parametrize(
    ("missing_helper", "expected_error"),
    (
        (None, None),
        ("first_adoption_state.py", "Install the first-adoption state helper"),
        ("first_adoption_checklist.py", "Install the first-adoption checklist helper"),
    ),
)
def test_installed_npm_preview_keeps_a_cold_checkout_unchanged(
    tmp_path: Path, monkeypatch: Any, missing_helper: str | None, expected_error: str | None
) -> None:
    """Report a preview or an installation error without changing the checkout."""

    root = tmp_path / "installed"
    script = _copy_installed_quality_report(root)
    for helper in (
        "first_adoption_checklist.py",
        "first_adoption_npm_evidence.py",
        "first_adoption_state.py",
    ):
        if helper != missing_helper:
            shutil.copyfile(SCRIPT_DIR / helper, script.parent / helper)
    _write_npm_evidence_fixture(root, state="unavailable", exit_status=None, report=None)
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)

    before = {
        path.relative_to(root): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }
    result = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(script),
            "--repo-root",
            str(root),
            "npm-dependencies",
            "--checklist-preview",
        ],
        cwd=root,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if expected_error is None:
        assert result.returncode == 0, result.stderr
        assert "Proposed follow-ups" in result.stdout
    else:
        assert result.returncode == 1
        assert expected_error in result.stderr
        assert "Traceback" not in result.stderr
        assert "Proposed follow-ups" not in result.stdout
    after = {
        path.relative_to(root): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_npm_report_propagates_an_unrelated_missing_module(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Keep an unrelated import failure distinct from the known setup errors."""
    missing = ModuleNotFoundError(name="unrelated_adoption_extension")

    def fail_import(*_args: object, **_kwargs: object) -> None:
        raise missing

    monkeypatch.setattr(quality_reports, "run_npm_dependency_evidence", fail_import)
    args = quality_reports.parse_args(["--repo-root", str(tmp_path), "npm-dependencies"])

    with pytest.raises(ModuleNotFoundError) as caught:
        quality_reports.run_report(args, stdout=io.StringIO())

    assert caught.value is missing


def _npm_audit_payload(severity: str | None) -> dict[str, object]:
    """Return a small npm v2 fixture with an optional reported package."""

    counts: dict[str, int] = dict.fromkeys(("info", "low", "moderate", "high", "critical"), 0)
    counts["total"] = int(severity is not None)
    findings: dict[str, object] = {}
    if severity is not None:
        counts[severity] = 1
        findings["example-parser"] = {
            "name": "example-parser",
            "severity": severity,
            "nodes": ["node_modules/example-cli/node_modules/example-parser"],
            "via": ["example-dependency"],
        }
    return {
        "auditReportVersion": 2,
        "vulnerabilities": findings,
        "metadata": {"vulnerabilities": counts},
    }


@pytest.mark.parametrize("observed_date", ("20261204", "2099-12-31"))
def test_npm_audit_rejects_noncanonical_and_future_dates(
    tmp_path: Path, observed_date: str
) -> None:
    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=0, report=_npm_audit_payload(None)
    )
    capture = tmp_path / "npm-evidence.json"
    evidence = json.loads(capture.read_text(encoding="utf-8"))
    evidence["observed_date"] = observed_date
    _write_text(tmp_path, "npm-evidence.json", json.dumps(evidence))
    report = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", "npm-evidence.json")
    assert "requires an ISO observed_date no later than today" in report
    assert "Audit coverage unknown" in report


def _render_npm_dependency_evidence(repo_root: Path, *options: str) -> str:
    """Run the public read-only npm evidence command in the fixture."""

    args = quality_reports.parse_args(["--repo-root", str(repo_root), "npm-dependencies", *options])
    output = io.StringIO()
    assert quality_reports.run_report(args, stdout=output) == 0
    return output.getvalue()


@pytest.mark.parametrize("path_form", ("backslash", "absolute", "traversal"))
def test_npm_evidence_reports_safe_path_requirements(tmp_path: Path, path_form: str) -> None:
    """Report the accepted spelling and containment rule without echoing the path."""
    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    paths = {
        "backslash": r"evidence\private-npm.json",
        "absolute": (tmp_path / "private-npm.json").as_posix(),
        "traversal": "../private-npm.json",
    }
    report = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", paths[path_form])

    assert "Use a repository-relative path with forward slashes for npm evidence." in report
    assert "The file must stay inside the repository." in report
    assert "private-npm.json" not in report


@pytest.mark.parametrize(
    ("report", "expected"),
    (
        (_npm_audit_payload("moderate"), "Usable audit report for the recorded scope."),
        ({"error": {"code": "ELOCAL", "summary": "private fixture detail"}}, "Coverage unknown."),
    ),
)
def test_npm_dependency_evidence_separates_same_exit_status(
    tmp_path: Path, report: object, expected: str
) -> None:
    """A nonzero audit return preserves usable evidence or unknown coverage."""

    _write_npm_evidence_fixture(tmp_path, state="captured", exit_status=1, report=report)
    baseline = {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}
    output = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", "npm-evidence.json")

    assert expected in output
    assert "npm audit exit status 1" in output
    assert "Configured severity threshold moderate" in output
    assert "Dependency scope prod, dev" in output
    assert "private fixture detail" not in output
    assert baseline == {
        path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()
    }
    if expected.startswith("Usable"):
        assert "moderate 1" in output
        assert "example-parser (moderate), advisory IDs unavailable" in output
        assert "node_modules/example-cli/node_modules/example-parser" in output
    else:
        assert "Reported findings" not in output


@pytest.mark.parametrize(
    ("expectation_case", "expected"),
    (
        ("matching", "expected"),
        ("none-expected", "unexpected"),
        ("different-advisory", "unexpected"),
        ("missing", "undetermined"),
        ("different-scope", "undetermined"),
        ("different-lock", "undetermined"),
        ("invalid-entry", "undetermined"),
        ("unverified-audit-location", "undetermined"),
    ),
)
def test_npm_dependency_evidence_qualifies_moderate_expectedness(
    tmp_path: Path, expectation_case: str, expected: str
) -> None:
    """A documented expectation classifies findings only within its scope."""

    location = "node_modules/example-cli/node_modules/example-parser"
    audit_payload = _npm_audit_payload("moderate")
    if expectation_case == "unverified-audit-location":
        audit_payload["vulnerabilities"] = {
            "example-parser": {
                "name": "example-parser",
                "severity": "moderate",
                "nodes": ["node_modules/example-parser"],
                "via": ["example-dependency"],
            }
        }
    _write_npm_evidence_fixture(tmp_path, state="captured", exit_status=1, report=audit_payload)
    capture = json.loads((tmp_path / "npm-evidence.json").read_text(encoding="utf-8"))
    expectation_rows = [
        {
            "package": "example-parser",
            "locations": ["../example-parser" if expectation_case == "invalid-entry" else location],
            "advisory_ids": ["12345"] if expectation_case == "different-advisory" else [],
        }
    ]
    expectation = {
        "manifest_sha256": capture["manifest_sha256"],
        "lock_sha256": (
            "0" * 64 if expectation_case == "different-lock" else capture["lock_sha256"]
        ),
        "dependency_scope": ["dev"] if expectation_case == "different-scope" else ["dev", "prod"],
        "expected_moderate": [] if expectation_case == "none-expected" else expectation_rows,
    }
    options = ["--audit-evidence", "npm-evidence.json"]
    if expectation_case != "missing":
        _write_text(tmp_path, "npm-expectation.json", json.dumps(expectation))
        options += ["--audit-expectation", "npm-expectation.json"]

    before = {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}
    output = _render_npm_dependency_evidence(tmp_path, *options)
    after = {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}

    assert f"Moderate expectedness {expected}." in output
    assert ("Documented moderate expectation" in output) == (expected != "undetermined")
    assert "Dependency scope prod, dev" in output
    assert "Configured severity threshold moderate" in output
    assert "npm audit exit status 1" in output
    assert "moderate 1" in output
    assert "example-parser (moderate), advisory IDs unavailable" in output
    assert before == after


@pytest.mark.parametrize("severity", (None, "low"))
def test_npm_dependency_evidence_preserves_counts_below_threshold(
    tmp_path: Path, severity: str | None
) -> None:
    """The recorded threshold leaves the reported findings intact."""

    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=0, report=_npm_audit_payload(severity)
    )
    output = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", "npm-evidence.json")

    assert "Usable audit report for the recorded scope." in output
    assert "Configured severity threshold moderate" in output
    assert f"low {int(severity == 'low')}" in output
    assert f"total {int(severity == 'low')}" in output


@pytest.mark.parametrize(("severity", "exit_status"), (("moderate", 0), (None, 1)))
def test_npm_audit_threshold_rejects_conflicting_exit_status(
    tmp_path: Path, severity: str | None, exit_status: int
) -> None:
    """Keep captured counts and status visible while conflicting coverage stays unknown."""

    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=exit_status, report=_npm_audit_payload(severity)
    )
    output = _render_npm_dependency_evidence(
        tmp_path, "--audit-evidence", "npm-evidence.json", "--checklist-preview"
    )
    assert f"npm audit exit status {exit_status}" in output
    assert f"moderate {int(severity == 'moderate')}" in output
    assert "disagrees with the findings at the configured threshold." in output
    assert "Audit coverage remains unknown." in output
    assert "Usable audit report for the recorded scope." not in output


@pytest.mark.parametrize(
    ("missing_kind", "nested_group"),
    (("dev", None), ("optional", "optionalDependencies"), ("peer", "peerDependencies")),
)
def test_npm_audit_keeps_narrow_capture_separate_from_adoption_coverage(
    tmp_path: Path, missing_kind: str, nested_group: str | None
) -> None:
    """A usable zero for a narrower scope cannot establish complete adoption coverage."""

    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=0, report=_npm_audit_payload(None)
    )
    audit_path = tmp_path / "npm-evidence.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    lock_path = tmp_path / "package-lock.json"
    if nested_group is None:
        audit["dependency_scope"] = ["prod"]
    else:
        lock = json.loads(lock_path.read_bytes())
        lock["packages"]["node_modules/example-cli"][nested_group] = {"fixture-extra": "1.0.0"}
        lock["packages"]["node_modules/fixture-extra"] = {"version": "1.0.0"}
        written = json.dumps(lock).encode()
        lock_path.write_bytes(written)
        audit["lock_sha256"] = hashlib.sha256(written).hexdigest()
    audit_path.write_text(json.dumps(audit), encoding="utf-8")

    report = _render_npm_dependency_evidence(
        tmp_path, "--audit-evidence", "npm-evidence.json", "--checklist-preview"
    )
    assert "Usable audit report for the recorded scope." in report
    assert "total 0" in report
    assert f"Dependency kinds absent from the audit scope: {missing_kind}." in report
    assert "Adoption audit coverage remains unknown." in report
    assert "- [ ] Obtain a usable, dated npm audit capture" in report


def test_npm_verify_checklist_fails_when_the_dependency_inventory_is_unavailable(
    tmp_path: Path,
) -> None:
    """An unsupported lock keeps path verification undetermined and exits nonzero."""

    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    _write_text(tmp_path, "package-lock.json", '{"lockfileVersion":2,"packages":{}}')
    initial = b"# Repository Initialization Checklist\n\n## Unresolved Settings\n\nNotes."
    _write_bytes(tmp_path, "_TODO-repo-init.md", initial)
    args = quality_reports.parse_args(
        ["--repo-root", str(tmp_path), "npm-dependencies", "--verify-checklist"]
    )
    stdout = io.StringIO()
    assert quality_reports.run_report(args, stdout=stdout) == 1
    assert "The lock inventory is unavailable." in stdout.getvalue()
    assert (tmp_path / "_TODO-repo-init.md").read_bytes() == initial


def test_npm_dependency_report_keeps_saved_evidence_when_lock_read_fails(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A local input access failure preserves saved observations and their limits."""

    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=1, report=_npm_audit_payload("moderate")
    )
    _write_npm_advisory_fixture(tmp_path)
    lock = tmp_path / "package-lock.json"
    original = Path.read_bytes

    def read_bytes(path: Path) -> bytes:
        if path == lock.resolve():
            raise PermissionError(13, "Permission denied")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    output = _render_npm_dependency_evidence(
        tmp_path,
        "--audit-evidence",
        "npm-evidence.json",
        "--advisory-evidence",
        "advisory-evidence.json",
        "--checklist-preview",
    )
    assert "Unable to read package-lock.json" in output
    assert "reported findings" in output.lower()
    assert "npm audit exit status 1" in output
    assert "Separate" in output
    assert "Current path applicability remains undetermined." in output
    assert "Audit coverage remains unknown." in output


@pytest.mark.parametrize("state", ("unavailable", "skipped"))
def test_npm_dependency_evidence_preserves_unrun_state(tmp_path: Path, state: str) -> None:
    """Unrun captures keep their distinct state and unknown coverage."""

    _write_npm_evidence_fixture(tmp_path, state=state, exit_status=None, report=None)
    capture_path = tmp_path / "npm-evidence.json"
    capture = json.loads(capture_path.read_text(encoding="utf-8"))
    capture["npm_version"] = None
    capture_path.write_text(json.dumps(capture), encoding="utf-8")
    output = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", "npm-evidence.json")

    assert f"Audit {state}. Coverage unknown." in output
    assert "npm unavailable" in output
    assert "npm audit exit status" not in output


def test_npm_dependency_evidence_does_not_apply_old_lock(tmp_path: Path) -> None:
    """A usable capture remains attributable when the checked-in lock changes."""

    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=1, report=_npm_audit_payload("moderate")
    )
    _write_text(tmp_path, "package-lock.json", '{"lockfileVersion": 3, "packages": {"": {}}}')
    output = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", "npm-evidence.json")

    assert "Audit capture is for different npm inputs. Current coverage unknown." in output
    assert "moderate 1" in output


def test_npm_dependency_evidence_requires_identified_applicability(tmp_path: Path) -> None:
    """The tool distinguishes an omitted feature from an unidentified profile."""

    assert "Applicability undetermined." in _render_npm_dependency_evidence(tmp_path)
    _write_text(
        tmp_path, ".template-sync/marker.yml", "template_sync:\n  included_modules: [yaml]\n"
    )
    assert "Nonapplicable." in _render_npm_dependency_evidence(tmp_path)
    _write_text(
        tmp_path, ".template-sync/marker.yml", "template_sync:\n  included_modules: [markdown]\n"
    )
    assert "Audit coverage unknown." in _render_npm_dependency_evidence(tmp_path)


@pytest.mark.parametrize(
    ("flag", "exit_code"), (("--checklist-preview", 0), ("--verify-checklist", 1))
)
def test_npm_checklist_reports_an_undecodable_marker_as_undetermined(
    tmp_path: Path, flag: str, exit_code: int
) -> None:
    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    _write_bytes(tmp_path, ".template-sync/marker.yml", b"\xff")
    args = quality_reports.parse_args(["--repo-root", str(tmp_path), "npm-dependencies", flag])
    output = io.StringIO()

    assert quality_reports.run_report(args, stdout=output) == exit_code
    assert "Applicability undetermined" in output.getvalue()
    assert (tmp_path / ".template-sync/marker.yml").read_bytes() == b"\xff"


def test_npm_dependency_evidence_rejects_inconsistent_bucket_count(tmp_path: Path) -> None:
    """Mismatched reported counts leave the audit evidence unverified."""

    report = _npm_audit_payload("moderate")
    report["metadata"] = {
        "vulnerabilities": {
            "info": 0,
            "low": 0,
            "moderate": 0,
            "high": 1,
            "critical": 0,
            "total": 1,
        }
    }
    _write_npm_evidence_fixture(tmp_path, state="captured", exit_status=1, report=report)
    output = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", "npm-evidence.json")

    assert "npm audit exit status 1" in output
    assert "Coverage unknown." in output
    assert "Reported findings" not in output


@pytest.mark.parametrize("capture_state", ("captured", "unavailable", "skipped"))
def test_npm_dependency_evidence_keeps_nested_deprecation(
    tmp_path: Path, capture_state: str
) -> None:
    """A nested declaration keeps its own path under clean or unknown audit coverage."""

    captured = capture_state == "captured"
    _write_npm_evidence_fixture(
        tmp_path,
        state=capture_state,
        exit_status=0 if captured else None,
        report=_npm_audit_payload(None) if captured else None,
    )
    output = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", "npm-evidence.json")
    inventory = output.split("Resolved npm paths from the local lockfile", 1)[1].split(
        "Observation date", 1
    )[0]

    nested = inventory.split("glob@10.5.0 at node_modules/example-cli/node_modules/glob", 1)[1]
    nested, direct = nested.split("glob@13.0.6 at node_modules/glob", 1)
    assert "Path example-cli > glob" in nested
    assert "marks this instance deprecated." in nested
    assert "marks this instance deprecated." not in direct
    if captured:
        assert "Reported findings info 0, low 0, moderate 0, high 0, critical 0, total 0" in output
    else:
        assert f"Audit {capture_state}. Coverage unknown." in output


def test_npm_dependency_evidence_retains_unmatched_audit_path(tmp_path: Path) -> None:
    """A usable payload is kept when its path fails the current-scope check."""

    report = _npm_audit_payload("moderate")
    report["vulnerabilities"] = {
        "example-parser": {
            "name": "example-parser",
            "severity": "moderate",
            "nodes": ["node_modules/example-parser"],
            "via": ["example-dependency"],
        }
    }
    _write_npm_evidence_fixture(tmp_path, state="captured", exit_status=1, report=report)
    output = _render_npm_dependency_evidence(tmp_path, "--audit-evidence", "npm-evidence.json")

    assert "Audit locations could not be verified in the current lock. Coverage unknown." in output
    assert "npm audit exit status 1" in output
    assert "moderate 1" in output


@pytest.mark.parametrize(
    ("source", "problem"),
    (
        ("audit", "unreadable"),
        ("audit", "different-lock"),
        ("audit", "unbound-location"),
        ("audit", "rejected-report"),
        ("advisory", "unreadable"),
        ("advisory", "different-lock"),
        ("advisory", "unbound-location"),
    ),
)
def test_npm_checklist_verification_keeps_unbound_evidence_undetermined(
    tmp_path: Path, source: str, problem: str
) -> None:
    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=1, report=_npm_audit_payload("moderate")
    )
    lock_path = tmp_path / "package-lock.json"
    lock = json.loads(lock_path.read_bytes())
    lock["packages"]["node_modules/example-cli/node_modules/glob"].pop("deprecated")
    written = json.dumps(lock).encode()
    lock_path.write_bytes(written)
    if source == "audit":
        path = tmp_path / "npm-evidence.json"
        evidence = json.loads(path.read_text(encoding="utf-8"))
        evidence["lock_sha256"] = hashlib.sha256(written).hexdigest()
        if problem == "unbound-location":
            evidence["report"]["vulnerabilities"]["example-parser"]["nodes"] = [
                "node_modules/example-parser"
            ]
        elif problem == "rejected-report":
            evidence["report"]["metadata"]["vulnerabilities"]["total"] += 1
    else:
        _write_npm_advisory_fixture(tmp_path)
        path = tmp_path / "advisory-evidence.json"
        evidence = json.loads(path.read_text(encoding="utf-8"))
        if problem == "unbound-location":
            evidence["observations"][0]["location"] = "node_modules/example-parser"
    if problem == "different-lock":
        evidence["lock_sha256"] = "0" * 64
    _write_text(tmp_path, path.name, "{" if problem == "unreadable" else json.dumps(evidence))
    args = quality_reports.parse_args(
        [
            "--repo-root",
            str(tmp_path),
            "npm-dependencies",
            f"--{source}-evidence",
            path.name,
            "--verify-checklist",
        ]
    )
    output = io.StringIO()
    assert quality_reports.run_report(args, stdout=output) == 1
    assert "Dependency path verification is undetermined for supplied evidence" in output.getvalue()
    assert "no known paths to compare" not in output.getvalue()


def _write_npm_advisory_fixture(
    repo_root: Path,
    *,
    source_url: str = "https://advisories.example.invalid/items/fixture",
    version: str = "1.0.0",
    stale: bool = False,
) -> None:
    """Write a separately dated observation for an ordinary nested package."""

    evidence = {
        "manifest_sha256": hashlib.sha256((repo_root / "package.json").read_bytes()).hexdigest(),
        "lock_sha256": (
            "0" * 64
            if stale
            else hashlib.sha256((repo_root / "package-lock.json").read_bytes()).hexdigest()
        ),
        "observations": [
            {
                "observed_date": "2026-12-03",
                "package": "example-parser",
                "version": version,
                "location": "node_modules/example-cli/node_modules/example-parser",
                "severity": "moderate",
                "advisory_id": None,
                "source_url": source_url,
            }
        ],
    }
    _write_text(repo_root, "advisory-evidence.json", json.dumps(evidence))


def test_npm_dependency_evidence_keeps_audit_zero_and_independent_finding(tmp_path: Path) -> None:
    """A zero audit and independently recorded path both remain attributable."""

    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=0, report=_npm_audit_payload(None)
    )
    _write_npm_advisory_fixture(tmp_path)
    output = _render_npm_dependency_evidence(
        tmp_path,
        "--audit-evidence",
        "npm-evidence.json",
        "--advisory-evidence",
        "advisory-evidence.json",
    )
    independent, audit = output.split("Observation date 2026-12-04", 1)
    independent = independent.split("Separately recorded npm advisory observations", 1)[1]
    assert (
        "example-parser@1.0.0 at node_modules/example-cli/node_modules/example-parser (moderate)"
        in independent
    )
    assert "Observed 2026-12-03 at https://advisories.example.invalid/items/fixture" in independent
    assert "Advisory ID unavailable" in independent
    assert "Path example-cli > example-parser" in independent
    assert "This finding remains open on the current lock." in independent
    assert "Reported findings info 0, low 0, moderate 0, high 0, critical 0, total 0" in audit
    assert "Separate findings on this lock remain open." in audit


def test_npm_dependency_evidence_keeps_observation_when_audit_is_unavailable(
    tmp_path: Path,
) -> None:
    """A separately observed path remains visible without a usable audit."""

    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    _write_npm_advisory_fixture(tmp_path)
    output = _render_npm_dependency_evidence(
        tmp_path,
        "--audit-evidence",
        "npm-evidence.json",
        "--advisory-evidence",
        "advisory-evidence.json",
    )
    assert "This finding remains open on the current lock." in output
    assert "Audit unavailable. Coverage unknown." in output


@pytest.mark.parametrize(("version", "stale"), (("1.0.0", True), ("2.0.0", False)))
def test_npm_dependency_evidence_does_not_rebind_observation(
    tmp_path: Path, version: str, stale: bool
) -> None:
    """Historical observations keep their original lock and package version."""

    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    _write_npm_advisory_fixture(tmp_path, version=version, stale=stale)
    output = _render_npm_dependency_evidence(
        tmp_path, "--advisory-evidence", "advisory-evidence.json"
    )
    assert f"example-parser@{version}" in output
    assert "Current path applicability remains undetermined." in output
    assert "This finding remains open on the current lock." not in output


def test_npm_dependency_evidence_preserves_lock_when_observation_is_invalid(tmp_path: Path) -> None:
    """An unusable separate capture leaves checked-in deprecation visible."""

    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    _write_npm_advisory_fixture(
        tmp_path, source_url="http://advisories.example.invalid/items/fixture"
    )
    output = _render_npm_dependency_evidence(
        tmp_path, "--advisory-evidence", "advisory-evidence.json"
    )
    assert "Unable to read the separate npm advisory observations." in output
    assert "marks this instance deprecated." in output
    assert "http://advisories.example.invalid" not in output


@pytest.mark.parametrize("audit_result", ("zero", "low", "failed", "unavailable", "skipped"))
def test_npm_dependency_checklist_routes_each_known_path(tmp_path: Path, audit_result: str) -> None:
    """Audit uncertainty and independently documented paths keep separate items."""

    known_audit = audit_result in {"zero", "low"}
    captured = known_audit or audit_result == "failed"
    report = None
    if known_audit:
        report = _npm_audit_payload("low" if audit_result == "low" else None)
    elif captured:
        report = {"error": {"code": "ELOCAL"}}
    _write_npm_evidence_fixture(
        tmp_path,
        state="captured" if captured else audit_result,
        exit_status=(0 if known_audit else 1) if captured else None,
        report=report,
    )
    _write_npm_advisory_fixture(tmp_path)
    checklist_bytes = b"# Owner notes\r\n\r\nPreserve these bytes  \n"
    _write_bytes(tmp_path, "_TODO-repo-init.md", checklist_bytes)
    output = _render_npm_dependency_evidence(
        tmp_path,
        "--audit-evidence",
        "npm-evidence.json",
        "--advisory-evidence",
        "advisory-evidence.json",
        "--checklist-preview",
    )

    preview = output.split("Proposed follow-ups for `_TODO-repo-init.md`", 1)[1]
    advisory = (
        "- [ ] Review `example-parser@1.0.0` at "
        "`node_modules/example-cli/node_modules/example-parser`"
        " via `example-cli > example-parser`."
    )
    deprecation = (
        "- [ ] Review `glob@10.5.0` at `node_modules/example-cli/node_modules/glob`"
        " via `example-cli > glob`."
    )
    assert preview.count(advisory) == preview.count(deprecation) == 1
    assert "glob@13.0.6" not in preview
    assert "Separate advisory observation on 2026-12-03" in preview
    assert "reported moderate, advisory ID unavailable." in preview
    assert "This install location has a deprecation declaration." in preview
    assert preview.count("Owner disposition pending.") == 2
    assert preview.count("Lock SHA-256") == 2
    assert "Known dependency paths shown in this preview: 2." in preview
    assert ("- [ ] Obtain a usable, dated npm audit capture" in preview) == (not known_audit)
    assert ("Audit coverage remains unknown." in preview) == (not known_audit)
    assert ("reported low, advisory IDs unavailable (prod, dev)" in preview) == (
        audit_result == "low"
    )
    assert (tmp_path / "_TODO-repo-init.md").read_bytes() == checklist_bytes


def test_npm_dependency_checklist_only_previews_for_a_retained_profile(tmp_path: Path) -> None:
    """Omitted or unidentified applicability creates no follow-up item."""

    _write_text(tmp_path, ".template-sync/marker.yml", "template_sync:\n  included_modules: []\n")
    omitted = _render_npm_dependency_evidence(tmp_path, "--checklist-preview")
    assert "Nonapplicable." in omitted
    assert "- [ ] " not in omitted
    _write_text(tmp_path, ".template-sync/marker.yml", "template_sync: {}\n")
    unknown = _render_npm_dependency_evidence(tmp_path, "--checklist-preview")
    assert "Applicability undetermined." in unknown
    assert "- [ ] " not in unknown


def _npm_item_guidance(preview: str, digest: str) -> str:
    """Select the single rendered block for one exact checklist item."""
    marker = f"  Guidance for item `{digest}` via "
    assert preview.count(marker) == 1
    _, _, after_marker = preview.partition(marker)
    return re.split(
        r"\n(?:  Guidance for item |Maintenance observations |"
        r"Recorded dependency follow-ups|Checklist change scope)",
        after_marker,
        maxsplit=1,
    )[0]


def _npm_stable_preview_prefix(preview: str, started_on: date, finished_on: date) -> str:
    """Compare stable output while checking the real inventory date independently."""
    prefix, heading, _ = preview.partition("Read-only maintenance guidance")
    assert heading
    date_line = re.compile(r"(?m)^    Lockfile inspected (\d{4}-\d{2}-\d{2}) \(UTC\)$")
    dates = date_line.findall(prefix)
    assert len(dates) == 1
    assert started_on <= date.fromisoformat(dates[0]) <= finished_on
    return date_line.sub("    Lockfile inspected <observed UTC date> (UTC)", prefix)


def _npm_maintenance_fixture(
    root: Path, preview: str, *, direct: bool = False
) -> tuple[dict[str, object], dict[str, object]]:
    """Bind a supplied observation to one real item from the rendered preview."""

    location = "node_modules/glob" if direct else "node_modules/example-cli/node_modules/glob"
    chain = ["glob"] if direct else ["example-cli", "glob"]
    title = f"- [ ] Review `glob@10.5.0` at `{location}` via `{' > '.join(chain)}`."
    item = re.search(r"Item SHA-256 `([0-9a-f]{64})`\n" + re.escape(title), preview)
    assert item is not None
    note: dict[str, object] = {
        "package": "glob",
        "version": "10.5.0",
        "location": location,
        "chain": chain,
        "item_sha256": item[1],
        "observed_date": "2026-12-03",
        "source_url": "https://maintenance.example.invalid/issues/42",
        "observation": "Fixture scope includes the ordinary // marker.",
    }
    return (
        {
            "manifest_sha256": hashlib.sha256((root / "package.json").read_bytes()).hexdigest(),
            "lock_sha256": hashlib.sha256((root / "package-lock.json").read_bytes()).hexdigest(),
            "notes": [note],
        },
        note,
    )


def test_installed_npm_maintenance_guidance_preserves_old_plan_and_record(tmp_path: Path) -> None:
    """An attributed note changes the preview without changing a same-version route's identity."""

    script = _copy_installed_quality_report(tmp_path)
    for helper in (
        "first_adoption_checklist.py",
        "first_adoption_npm_evidence.py",
        "first_adoption_state.py",
    ):
        shutil.copyfile(SCRIPT_DIR / helper, script.parent / helper)
    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=0, report=_npm_audit_payload(None)
    )
    for name in ("package.json", "package-lock.json"):
        path = tmp_path / name
        path.write_bytes(path.read_bytes().replace(b"13.0.6", b"10.5.0"))
    identities = {
        "manifest_sha256": hashlib.sha256((tmp_path / "package.json").read_bytes()).hexdigest(),
        "lock_sha256": hashlib.sha256((tmp_path / "package-lock.json").read_bytes()).hexdigest(),
    }
    advisory = {
        "package": "glob",
        "version": "10.5.0",
        "location": "node_modules/glob",
        "severity": "low",
        "observed_date": "2026-12-03",
        "source_url": "https://advisories.example.invalid/items/glob",
        "patched_version_listing": "none-listed",
    }
    audit = json.loads((tmp_path / "npm-evidence.json").read_bytes())
    audit.update(identities)
    _write_text(
        tmp_path, "advisory-evidence.json", json.dumps({**identities, "observations": [advisory]})
    )
    _write_text(tmp_path, "npm-evidence.json", json.dumps(audit))

    def installed(*options: str) -> str:
        result = run_test_command(
            [
                sys.executable,
                "-X",
                "utf8",
                str(script),
                "npm-dependencies",
                "--audit-evidence",
                "npm-evidence.json",
                "--advisory-evidence",
                "advisory-evidence.json",
                "--lock-inspected-on",
                "2026-12-04",
                *options,
            ],
            cwd=tmp_path,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    # A clean audit and a separately established finding retain their own results.
    preview_started = datetime.now(UTC).date()
    baseline_preview = installed("--checklist-preview")
    baseline_prefix = _npm_stable_preview_prefix(
        baseline_preview, preview_started, datetime.now(UTC).date()
    )
    assert "The audit reported zero for its scope. Separate findings on this lock remain open." in (
        baseline_preview
    )
    assert "At least one recorded advisory lists no patched version." in baseline_preview
    assert "Obtain a usable, dated npm audit capture" not in baseline_preview
    assert "root dependency `glob`" in baseline_preview
    assert "root dependency `example-cli`" in baseline_preview
    assert baseline_preview.count("in a maintenance issue.") == 2
    assert baseline_preview.count("If this item still needs a decision") == 2
    evidence, note = _npm_maintenance_fixture(tmp_path, baseline_preview, direct=True)
    digest = note["item_sha256"]
    assert isinstance(digest, str)
    legacy_item_bytes = (
        "- [ ] Review `glob@10.5.0` at `node_modules/glob` via `glob`.\n"
        f"  - Lock SHA-256 `{identities['lock_sha256']}`.\n"
        "  - Separate advisory observation on 2026-12-03"
        " at `https://advisories.example.invalid/items/glob` reported low, advisory ID unavailable."
        " Runtime and tool versions unavailable for this observation."
        " The recorded advisory lists no patched version.\n"
        "  - A supported remedy for this path remains to be verified."
        " Check for an owning-package Dependabot update and validate the resulting lock,"
        " or track this path in a separate maintenance issue. Owner disposition pending.\n"
        "  - Owner follow-up state: `not yet asked`."
    ).encode()
    assert hashlib.sha256(legacy_item_bytes).hexdigest() == digest
    assert legacy_item_bytes.decode() in baseline_preview
    nested = re.search(
        r"Item SHA-256 `[0-9a-f]{64}`\n(- \[ \] Review `glob@10.5.0` at "
        r"`node_modules/example-cli/node_modules/glob`[^\n]+(?:\n  - [^\n]+)*)",
        baseline_preview,
    )
    assert nested is not None
    nested_digest = hashlib.sha256(nested[1].encode()).hexdigest()
    direct_guidance = _npm_item_guidance(baseline_preview, digest)
    nested_guidance = _npm_item_guidance(baseline_preview, nested_digest)
    no_patch_guidance = "At least one recorded advisory lists no patched version."
    assert "root dependency `glob`" in direct_guidance
    assert "root dependency `example-cli`" not in direct_guidance
    assert "at `node_modules/glob`" in direct_guidance
    assert no_patch_guidance in direct_guidance
    assert "root dependency `example-cli`" in nested_guidance
    assert "root dependency `glob`" not in nested_guidance
    assert "at `node_modules/example-cli/node_modules/glob`" in nested_guidance
    assert no_patch_guidance not in nested_guidance
    checklist = tmp_path / "_TODO-repo-init.md"
    before = b"# Repository Initialization Checklist\r\n\r\n## Unresolved Settings\r\n\r\n"
    after = b"\r\n\r\n## Resolution Evidence\r\nKeep the owner's text.  \r\n"
    checklist.write_bytes(before + after)
    plan = installed("--plan-checklist-item", digest)

    supplied = ("--maintenance-evidence", "maintenance.json")
    _write_text(tmp_path, "maintenance.json", json.dumps(evidence))
    annotated_started = datetime.now(UTC).date()
    with_note = installed("--checklist-preview", *supplied, "--plan-checklist-item", digest)
    annotated_prefix = _npm_stable_preview_prefix(
        with_note, annotated_started, datetime.now(UTC).date()
    )
    assert "Maintenance observations matched 1 of 2 known checklist items." in with_note
    direct_guidance = _npm_item_guidance(with_note, digest)
    nested_guidance = _npm_item_guidance(with_note, nested_digest)
    assert "Operator-supplied observation dated 2026-12-03" in direct_guidance
    assert "Fixture scope includes the ordinary // marker." in direct_guidance
    assert "(source and claim unverified)" in direct_guidance
    assert "Applies to this checklist item." in direct_guidance
    assert "Operator-supplied observation" not in nested_guidance
    assert "Fixture scope includes the ordinary // marker." not in nested_guidance
    assert annotated_prefix == baseline_prefix
    assert (
        with_note.split("Checklist change scope\n", 1)[1]
        == plan.split("Checklist change scope\n", 1)[1]
    )
    assert checklist.read_bytes() == before + after

    note["observation"] = "Replacement `literal` with https://reader:fixture@example.invalid/"
    _, stale_note = _npm_maintenance_fixture(tmp_path, baseline_preview)
    stale_note["item_sha256"] = "0" * 64
    stale_note["observation"] = "Stale observation must not be displayed."
    evidence["notes"] = [note, stale_note]
    _write_text(tmp_path, "maintenance.json", json.dumps(evidence))
    checklist.write_bytes(
        before + (legacy_item_bytes + b"\n\n" + nested[1].encode()).replace(b"\n", b"\r\n") + after
    )
    recorded = checklist.read_bytes()
    assert "The exact item is already present in the checklist." in installed(
        "--checklist-preview", *supplied, "--plan-checklist-item", digest
    )
    verification = installed("--checklist-preview", *supplied, "--verify-checklist")
    assert "2 of 2 known paths recorded." in verification
    assert "Maintenance observations matched 1 of 2 known checklist items." in verification
    assert "Maintenance observations omitted as unmatched: 1." in verification
    assert "Stale observation" not in verification
    assert r"Replacement \u0060literal\u0060 with https://***@example.invalid/" in (
        _npm_item_guidance(verification, digest)
    )
    assert "Operator-supplied observation" not in _npm_item_guidance(verification, nested_digest)
    assert "reader:fixture" not in verification
    assert "Fixture scope includes" not in verification
    assert f"Item SHA-256 `{digest}`\n{legacy_item_bytes.decode()}" in verification
    assert checklist.read_bytes() == recorded

    aggregate = importlib.import_module("run_first_adoption_checks")
    planned = aggregate.quality_report_commands(tmp_path, (), run_mode=aggregate.CHECK_MODE)
    command = next(plan.command for plan in planned if "npm-dependencies" in plan.command)
    result = run_test_command(
        command,
        cwd=tmp_path,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert "root dependency `example-cli`" in result.stdout
    assert "Audit coverage remains unknown." in result.stdout
    assert "Operator-supplied observation" not in result.stdout
    assert checklist.read_bytes() == recorded


def test_installed_npm_maintenance_guidance_uses_declared_aliases(tmp_path: Path) -> None:
    """Show declared roots without changing a shared checklist item or its write scope."""
    script = _copy_installed_quality_report(tmp_path)
    for helper in (
        "first_adoption_checklist.py",
        "first_adoption_npm_evidence.py",
        "first_adoption_state.py",
    ):
        shutil.copyfile(SCRIPT_DIR / helper, script.parent / helper)

    dependencies = {
        "glob-alias": "npm:glob@10.5.0",
        "@example/lint": "npm:example-cli@1.0.0",
        "lint-alias": "npm:example-cli@1.0.0",
    }
    shared_parent = {
        "name": "example-cli",
        "version": "1.0.0",
        "dependencies": {"glob": "10.5.0"},
    }
    deprecated = {"version": "10.5.0", "deprecated": "Fixture deprecation"}
    manifest = json.dumps({"devDependencies": dependencies}).encode()
    lock = json.dumps(
        {
            "lockfileVersion": 3,
            "packages": {
                "": {"devDependencies": dependencies},
                "node_modules/glob-alias": {**deprecated, "name": "glob"},
                "node_modules/@example/lint": shared_parent,
                "node_modules/lint-alias": shared_parent,
                "node_modules/glob": deprecated,
            },
        }
    ).encode()
    _write_text(
        tmp_path, ".template-sync/marker.yml", "template_sync:\n  included_modules: [markdown]\n"
    )
    _write_bytes(tmp_path, "package.json", manifest)
    _write_bytes(tmp_path, "package-lock.json", lock)

    def installed(*options: str) -> str:
        result = run_test_command(
            [
                sys.executable,
                "-X",
                "utf8",
                str(script),
                "npm-dependencies",
                "--lock-inspected-on",
                "2026-12-04",
                *options,
            ],
            cwd=tmp_path,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    preview_started = datetime.now(UTC).date()
    preview = installed("--checklist-preview")
    baseline_prefix = _npm_stable_preview_prefix(preview, preview_started, datetime.now(UTC).date())
    lock_identity = hashlib.sha256(lock).hexdigest()
    checklist_item = (
        "- [ ] Review `glob@10.5.0` at `node_modules/glob` via `example-cli > glob`.\n"
        f"  - Lock SHA-256 `{lock_identity}`.\n"
        "  - Operator-recorded lock inspection date 2026-12-04 (UTC)."
        " This install location has a deprecation declaration.\n"
        "  - A supported remedy for this path remains to be verified."
        " Check for an owning-package Dependabot update and validate the resulting lock,"
        " or track this path in a separate maintenance issue. Owner disposition pending.\n"
        "  - Owner follow-up state: `not yet asked`."
    )
    digest = hashlib.sha256(checklist_item.encode()).hexdigest()
    assert preview.count(f"Item SHA-256 `{digest}`\n{checklist_item}") == 1
    alias_item = re.search(
        r"Item SHA-256 `([0-9a-f]{64})`\n- \[ \] Review `glob@10.5.0`"
        r" at `node_modules/glob-alias` via `glob`\.",
        preview,
    )
    assert alias_item is not None
    alias_digest = alias_item[1]
    alias_guidance = _npm_item_guidance(preview, alias_digest)
    shared_guidance = _npm_item_guidance(preview, digest)
    shared_roots = "root dependencies `@example/lint`, `lint-alias`"
    assert "root dependency `glob-alias`" in alias_guidance
    assert "at `node_modules/glob-alias`" in alias_guidance
    assert shared_roots not in alias_guidance
    assert shared_roots in shared_guidance
    assert "at `node_modules/glob`" in shared_guidance
    assert "root dependency `glob-alias`" not in shared_guidance
    assert "root dependency `glob`" not in preview
    assert "root dependency `example-cli`" not in preview
    help_text = " ".join(installed("--help").split())
    assert "how many current checklist items match the supplied observations" in help_text
    assert "chain (the package-name array from the item)" in help_text

    checklist = tmp_path / "_TODO-repo-init.md"
    before = b"# Repository Initialization Checklist\r\n\r\n## Unresolved Settings\r\n\r\n"
    after = b"\r\n\r\n## Resolution Evidence\r\nKeep the owner's text.  \r\n"
    checklist.write_bytes(before + after)
    plan = installed("--plan-checklist-item", digest)
    _write_text(
        tmp_path,
        "maintenance.json",
        json.dumps(
            {
                "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
                "lock_sha256": lock_identity,
                "notes": [
                    {
                        "package": "glob",
                        "version": "10.5.0",
                        "location": "node_modules/glob",
                        "chain": ["example-cli", "glob"],
                        "item_sha256": digest,
                        "observed_date": "2026-12-04",
                        "source_url": "https://maintenance.example.invalid/issues/42",
                        "observation": "Check the shared install.",
                    }
                ],
            }
        ),
    )
    annotated_started = datetime.now(UTC).date()
    annotated = installed(
        "--checklist-preview",
        "--maintenance-evidence",
        "maintenance.json",
        "--plan-checklist-item",
        digest,
    )
    annotated_prefix = _npm_stable_preview_prefix(
        annotated, annotated_started, datetime.now(UTC).date()
    )
    assert "Maintenance observations matched 1 of 2 known checklist items." in annotated
    assert annotated.count("Check the shared install.") == 1
    shared_guidance = _npm_item_guidance(annotated, digest)
    alias_guidance = _npm_item_guidance(annotated, alias_digest)
    assert "Check the shared install." in shared_guidance
    assert "(source and claim unverified)" in shared_guidance
    assert "Applies to this checklist item." in shared_guidance
    assert "Check the shared install." not in alias_guidance
    assert "Operator-supplied observation" not in alias_guidance
    assert annotated_prefix == baseline_prefix
    assert (
        annotated.split("Checklist change scope\n", 1)[1]
        == plan.split("Checklist change scope\n", 1)[1]
    )
    assert checklist.read_bytes() == before + after

    recorded = before + checklist_item.encode().replace(b"\n", b"\r\n") + after
    checklist.write_bytes(recorded)
    assert "The exact item is already present in the checklist." in installed(
        "--plan-checklist-item", digest
    )
    assert checklist.read_bytes() == recorded


@pytest.mark.parametrize(
    ("field", "value", "diagnostic"),
    (
        ("manifest_sha256", "0" * 64, "describes other npm inputs"),
        ("lock_sha256", "0" * 64, "describes other npm inputs"),
        ("item_sha256", "0" * 64, "omitted as unmatched: 1"),
        ("location", "node_modules/glob", "omitted as unmatched: 1"),
        ("chain", ["wrong-owner", "glob"], "omitted as unmatched: 1"),
        ("version", "10.5.1", "omitted as unmatched: 1"),
        ("duplicate", None, "valid, unique, dated"),
        ("conflict", None, "valid, unique, dated"),
        ("observation", "Unsafe\nItem SHA-256", "valid, unique, dated"),
        ("source_url", "https://reader:fixture@example.invalid/", "valid, unique, dated"),
        ("observed_date", "9999-12-31", "valid, unique, dated"),
        ("decision", "approved", "valid, unique, dated"),
        ("oversize", None, "npm maintenance evidence file exceeds the size limit of 1048576 bytes"),
        ("unique-keys", None, "JSON object with unique keys"),
        ("traversal", None, "repository-relative path"),
    ),
)
def test_npm_maintenance_evidence_preserves_base_on_invalid_input(
    tmp_path: Path, field: str, value: object, diagnostic: str
) -> None:
    """Invalid or stale evidence leaves findings, unknown audit, and guidance intact."""

    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    preview_options = ("--checklist-preview", "--lock-inspected-on", "2026-12-04")
    preview_started = datetime.now(UTC).date()
    baseline = _render_npm_dependency_evidence(tmp_path, *preview_options)
    baseline_prefix = _npm_stable_preview_prefix(
        baseline, preview_started, datetime.now(UTC).date()
    )
    assert "Audit coverage remains unknown." in baseline
    evidence, note = _npm_maintenance_fixture(tmp_path, baseline)
    if field in evidence:
        evidence[field] = value
    elif field == "duplicate":
        evidence["notes"] = [note, note.copy()]
    elif field == "conflict":
        evidence["notes"] = [note, {**note, "item_sha256": "0" * 64}]
    elif field not in {"oversize", "unique-keys", "traversal"}:
        note[field] = value
    data = json.dumps(evidence)
    if field == "oversize":
        data += " " * 1024 * 1024
    elif field == "unique-keys":
        data = '{"notes": [],' + data[1:]
    _write_text(tmp_path, "maintenance.json", data)
    path = "../maintenance.json" if field == "traversal" else "maintenance.json"
    annotated_started = datetime.now(UTC).date()
    report = _render_npm_dependency_evidence(
        tmp_path, *preview_options, "--maintenance-evidence", path
    )
    annotated_prefix = _npm_stable_preview_prefix(
        report, annotated_started, datetime.now(UTC).date()
    )
    _, _, default_guidance = baseline.partition("Read-only maintenance guidance")
    assert annotated_prefix.startswith(baseline_prefix)
    assert default_guidance in report
    assert "Operator-supplied observation dated" not in report
    assert diagnostic in report


def test_npm_maintenance_evidence_cannot_create_a_finding(tmp_path: Path) -> None:
    """A sourced note for a matching lock cannot replace an underlying finding."""

    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    baseline = _render_npm_dependency_evidence(tmp_path, "--checklist-preview")
    evidence, _ = _npm_maintenance_fixture(tmp_path, baseline)
    path = tmp_path / "package-lock.json"
    lock = json.loads(path.read_bytes())
    lock["packages"]["node_modules/example-cli/node_modules/glob"].pop("deprecated")
    content = json.dumps(lock).encode()
    path.write_bytes(content)
    evidence["lock_sha256"] = hashlib.sha256(content).hexdigest()
    _write_text(tmp_path, "maintenance.json", json.dumps(evidence))
    report = _render_npm_dependency_evidence(
        tmp_path, "--checklist-preview", "--maintenance-evidence", "maintenance.json"
    )
    assert report.count("Item SHA-256") == 1
    assert "- [ ] Obtain a usable, dated npm audit capture" in report
    assert "Read-only maintenance guidance" not in report
    assert "Maintenance observations matched 0 of 0 known checklist items." in report
    assert "Maintenance observations omitted as unmatched: 1." in report


@pytest.mark.parametrize(
    "options",
    (
        ("--verify-checklist",),
        ("--checklist-preview", "--apply-checklist-decision", "decision.json"),
        ("--checklist-preview", "--reconcile-checklist-attempt", "receipt.json"),
    ),
)
def test_npm_maintenance_evidence_requires_read_only_preview(
    options: tuple[str, ...], capsys: CaptureFixture[str]
) -> None:
    """Annotations require a preview and cannot be supplied to writer or readback actions."""

    with pytest.raises(SystemExit) as failure:
        quality_reports.parse_args(
            ["npm-dependencies", "--maintenance-evidence", "maintenance.json", *options]
        )
    assert failure.value.code == 2
    assert (
        "requires --checklist-preview and a read-only checklist action" in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("chain", "required", "excluded"),
    (
        (("markdown-it",), "direct parser update", "this nested parser copy"),
        (
            ("markdownlint-cli2", "markdownlint", "markdown-it"),
            "this nested parser copy",
            "direct parser update",
        ),
        (("unrelated", "markdown-it"), None, None),
        (("markdownlint-cli2", "smol-toml"), "verify the resulting locked version", None),
        (
            ("markdownlint-cli2", "micromatch", "braces"),
            "`markdownlint-cli2 > micromatch`",
            "remark watcher",
        ),
        (
            ("markdownlint-cli2", "globby", "fast-glob", "micromatch", "braces"),
            "`markdownlint-cli2 > globby > fast-glob > micromatch`",
            "remark watcher",
        ),
        (
            ("remark-cli", "unified-args", "chokidar", "braces"),
            "check configured watch and non-watch",
            "fixed script patterns",
        ),
        (("unrelated", "chokidar", "braces"), None, None),
        (
            ("markdownlint-cli2", "markdownlint", "micromark-extension-math", "katex"),
            "qualify the markdownlint parent",
            "identify the consumer",
        ),
        (("fixture-tokenizer", "katex"), "identify the consumer", "markdownlint parent"),
    ),
)
def test_npm_maintenance_guidance_uses_the_exact_case_chain(
    chain: tuple[str, ...], required: str | None, excluded: str | None
) -> None:
    """A different owning route can require a different check for the same package."""

    npm_evidence = importlib.import_module("first_adoption_npm_evidence")
    path = npm_evidence.NpmDependencyPath(chain[-1], "1.0.0", f"node_modules/{chain[-1]}", chain)
    guidance = quality_reports.npm_maintenance_qualification(path)
    if required is None:
        assert guidance is None
    else:
        assert required in guidance.lower()
        if excluded is not None:
            assert excluded not in guidance.lower()


def test_npm_checklist_plan_binds_exact_item_and_preserves_surrounding_bytes(
    tmp_path: Path,
) -> None:
    """Public plan and pure byte projection bind the same rendered unchecked item."""

    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=0, report=_npm_audit_payload(None)
    )
    before_heading = (
        b"\xef\xbb\xbf# Repository Initialization Checklist\r\n\r\n"
        b"```md\n## Unresolved Settings\n```\n"
        b"<!--\r\n## Unresolved Settings\r\n-->\n"
        b"\n## Unresolved Settings\r\n"
    )
    owner_text = b"\r\n- [x] Owner answered  \n\n## Resolution Evidence\r\nOwner text"
    baseline = before_heading + owner_text
    _write_bytes(tmp_path, "_TODO-repo-init.md", baseline)
    audit = ["--audit-evidence", "npm-evidence.json"]
    preview = _render_npm_dependency_evidence(tmp_path, *audit, "--checklist-preview")
    match = re.search(
        r"Item SHA-256 `([0-9a-f]{64})`\n(.+?)(?=\nKnown dependency)", preview, re.DOTALL
    )
    assert match is not None
    item_sha256, item = match.groups()
    assert hashlib.sha256(item.encode()).hexdigest() == item_sha256

    plan = _render_npm_dependency_evidence(tmp_path, *audit, "--plan-checklist-item", item_sha256)
    scope = json.loads(plan.split("Checklist change scope\n", maxsplit=1)[1])
    expected = before_heading + b"\r\n" + item.replace("\n", "\r\n").encode() + b"\r\n" + owner_text
    assert scope == {
        "item_sha256": item_sha256,
        "repository_root": str(tmp_path.resolve()),
        "destination": "_TODO-repo-init.md",
        "baseline_sha256": hashlib.sha256(baseline).hexdigest(),
        "expected_sha256": hashlib.sha256(expected).hexdigest(),
        "mechanism": "first-adoption-checklist-insert",
        "lock_inspected_on": datetime.now(UTC).date().isoformat(),
    }
    assert (tmp_path / "_TODO-repo-init.md").read_bytes() == baseline
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="identify one current"):
        _render_npm_dependency_evidence(tmp_path, *audit, "--plan-checklist-item", "0" * 64)

    _write_bytes(tmp_path, "_TODO-repo-init.md", expected)
    repeated = _render_npm_dependency_evidence(
        tmp_path, *audit, "--plan-checklist-item", item_sha256
    )
    assert "The exact item is already present in the checklist." in repeated
    assert (tmp_path / "_TODO-repo-init.md").read_bytes() == expected


@pytest.mark.parametrize(
    ("suffix", "message"),
    (
        (b"\n## Unresolved Settings\n", "one visible Unresolved Settings heading"),
        (
            b"\n## Other notes\n\n## Unresolved Settings <!-- updated -->\n",
            "one visible Unresolved Settings heading",
        ),
        (b"\n- [x] Example follow-up\n", "different details or status"),
        (b"\n- [ ] Example follow-up\n  - Different evidence\n", "different details or status"),
    ),
)
def test_npm_checklist_plan_refuses_ambiguous_owner_content(
    tmp_path: Path, suffix: bytes, message: str
) -> None:
    """Planning preserves existing answers and ambiguous section layouts."""

    checklist = importlib.import_module("first_adoption_checklist")
    baseline = b"# Repository Initialization Checklist\n\n## Unresolved Settings\n" + suffix
    _write_bytes(tmp_path, "_TODO-repo-init.md", baseline)
    with pytest.raises(quality_reports.TemplateSyncMaterializationError, match=message):
        checklist.plan_checklist_change(tmp_path, "- [ ] Example follow-up\n  - Evidence")
    assert (tmp_path / "_TODO-repo-init.md").read_bytes() == baseline


def test_npm_checklist_plan_refuses_an_insertion_hidden_by_a_heading_comment(
    tmp_path: Path,
) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    baseline = (
        b"# Repository Initialization Checklist\n\n"
        b"## Unresolved Settings <!-- Owner's note\n"
        b"The checklist keeps these instructions. -->\n"
    )
    _write_bytes(tmp_path, "_TODO-repo-init.md", baseline)
    with pytest.raises(
        quality_reports.TemplateSyncMaterializationError, match="ambiguous multiline inline comment"
    ):
        checklist.plan_checklist_change(tmp_path, "- [ ] Example follow-up\n  - Evidence")
    assert (tmp_path / "_TODO-repo-init.md").read_bytes() == baseline


def test_npm_checklist_keeps_heading_after_an_indented_inline_comment(tmp_path: Path) -> None:
    """An inline continuation cannot hide the next section from checklist matching."""

    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example follow-up\n  - Evidence"
    baseline = (
        "# Repository Initialization Checklist\n\n"
        "## Unresolved Settings\n"
        "A paragraph continues.\n"
        "    <!-- unclosed\n\n"
        "## Next Section\n"
        "-->\n\n" + item + "\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)
    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (False,)
    change = checklist.plan_checklist_change(tmp_path, item)
    heading = b"## Unresolved Settings\n"
    expected = baseline.replace(heading, heading + f"\n{item}\n\n".encode(), 1)
    assert change.expected == expected
    assert target.read_bytes() == baseline
    target.write_bytes(expected)
    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (True,)
    assert checklist.plan_checklist_change(tmp_path, item).expected == expected


@pytest.mark.parametrize(
    ("opening", "closing"),
    (
        ("<PRE class='example'>", "</PRE>"),
        ("<textarea>", "</textarea>"),
        ("<pre\f>", ""),
        ("<pre\v>", ""),
        ("<DIV class=x", "</div>"),
        ("</div>", ""),
        ("<example-tag>", "</example-tag>"),
        ("<?example", "?>"),
        ("<!DOCTYPE", ">"),
        ("<![CDATA[", "]]>"),
        ("- <pre>", "</pre>"),
        ("> <pre>", "> </pre>"),
    ),
)
def test_npm_checklist_rejects_raw_html_block_layouts(
    tmp_path: Path, opening: str, closing: str
) -> None:
    """A raw block cannot supply a task or change a checklist section boundary."""

    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example follow-up\n  - Evidence"
    baseline = (
        "# Repository Initialization Checklist\n\n"
        "## Unresolved Settings\n\n"
        f"{opening}\n{item}\n## Example heading\n{closing}\n\n"
        "## Final Section\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    with pytest.raises(quality_reports.TemplateSyncMaterializationError, match="raw HTML"):
        checklist.recorded_checklist_items(tmp_path, (item,))
    with pytest.raises(quality_reports.TemplateSyncMaterializationError, match="raw HTML"):
        checklist.plan_checklist_change(tmp_path, item)
    assert target.read_bytes() == baseline


@pytest.mark.parametrize(
    "example",
    (
        "```markdown\n<pre>\n```",
        "    <pre>",
        "`<pre>`",
        "<!--\n<pre>\n-->",
        "<https://example.invalid/>",
        "<owner@example.invalid>",
        "<a/b@example.invalid>",
        "1. Step\n\n    ```markdown\n    <div>\n    ```",
        "> <!-- owner note\n> details\n> -->",
        "Use \\<!-- in a visible example.",
        "-\n\n  <!-- a document comment\n  -->",
        "*\t*\t*\n  ```html\n  <pre>\n  ```",
        "1. First item\n2. ```html\n   <pre>\n   ```",
        "> Note\n2. Ordinary second item",
        "1. First\nlazy text\n3. Another ordinary item",
        "-     ```\n\n  ```html\n  <pre>\n  ```",
        "-     <!--\n\n  ```html\n  <pre>\n  ```",
        pytest.param(
            "1. First\nlazy text\n3. Step\nmore lazy\n   <!-- Example note\n   -->",
            id="balanced-comment-after-lazy-numbered-item",
        ),
        pytest.param(
            "[info]: /about\n2. Step\n   ```\n\n   Example text\n   ```",
            id="balanced-fence-after-reference-definition",
        ),
    ),
)
def test_npm_checklist_retains_rows_after_literal_html_or_autolinks(
    tmp_path: Path, example: str
) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example follow-up\n  - Evidence"
    baseline = (
        "# Repository Initialization Checklist\n\n"
        f"## Unresolved Settings\n\n{example}\n\n{item}\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (True,)
    assert checklist.plan_checklist_change(tmp_path, item).expected == baseline
    assert target.read_bytes() == baseline


@pytest.mark.parametrize(
    ("example", "diagnostic"),
    (
        ("Note <!-- open\n<pre>\n-->\n", "ambiguous multiline inline comment"),
        ("Note <!-- open\n```\n-->\n", "ambiguous multiline inline comment"),
        ("- Step\n      <!-- open\n## Next Section\n-->\n", "ambiguous multiline inline comment"),
        ("-\n  <!-- open\n## Next Section\n-->\n", "empty list marker"),
        ("- Step\n-\n  <!-- open\n## Next Section\n-->\n", "empty list marker"),
        ("-\n  ```\n## Next Section\n```\n", "empty list marker"),
        ("-\n  Note\n  <!-- open\n## Next Section\n-->\n", "empty list marker"),
        pytest.param(
            "[info]: /about\n2. Step\n   ```\n",
            "ambiguous ordered list",
            id="reference-definition-before-fence",
        ),
        pytest.param(
            "[info]: /about\n2. Step\n   ```\n\nExample text\n   ```\n",
            "ambiguous ordered list",
            id="reference-definition-before-fence-with-dedented-text",
        ),
        pytest.param(
            "> Quote\nlazy paragraph continuation\n2. ```\n   ```\n",
            "ambiguous ordered list",
            id="marker-line-fence-after-lazy-quote-continuation",
        ),
        pytest.param(
            "[info]: /about\n2. Step\n   <!-- note\n## Next Section\n-->\n",
            "ambiguous ordered list",
            id="reference-definition-before-comment",
        ),
        pytest.param(
            '[info]: /about\n"title"\n2. Step\n   <!-- note\n## Next Section\n-->\n',
            "ambiguous ordered list",
            id="reference-definition-with-title",
        ),
        pytest.param(
            "| a | b |\n| - | - |\n2. Step\n   <!-- note\n## Next Section\n-->\n",
            "unresolved checklist item ambiguous",
            id="table-border-before-comment",
        ),
        pytest.param(
            "| Name |\n| --- |\n2. Step\n   <!-- note\n## Next Section\n-->\n",
            "unresolved checklist item ambiguous",
            id="one-column-table-border-before-comment",
        ),
        pytest.param(
            "## Other Settings\n\n[info]: /about\n2. Step\n   ```\n\n"
            "## Unresolved Settings\n\n   ```\n",
            "ambiguous ordered list",
            id="possible-duplicate-heading-beyond-blank-line",
        ),
    ),
)
def test_npm_checklist_rejects_ambiguous_block_boundaries(
    tmp_path: Path, example: str, diagnostic: str
) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example follow-up\n  - Evidence"
    header = "# Repository Initialization Checklist\n\n## Unresolved Settings\n\n"
    baseline = f"{header}{example}\n{item}\n".encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    with pytest.raises(checklist.ChecklistStructureError, match=diagnostic):
        checklist.recorded_checklist_items(tmp_path, (item,))
    with pytest.raises(checklist.ChecklistStructureError, match=diagnostic):
        checklist.plan_checklist_change(tmp_path, item)
    assert target.read_bytes() == baseline


@pytest.mark.parametrize(
    "example",
    (
        "* * *\n  ```\n",
        "- - -\n  <!-- document comment\n",
        "Plain paragraph\n2. Continuation\n   ```\n",
        "Plain paragraph\n2. ```\n   ```\n",
        "Plain paragraph\n[info]: /about\n2. Step\n   ```\n",
        "Plain paragraph\n+\n2. Step\n   ```\n",
        pytest.param(
            "1. First\nlazy text\n3. Step\n   <!-- note\n## Next Section\n-->\n",
            id="numbered-sibling-after-lazy-continuation",
        ),
        pytest.param(
            "1. First\nlazy text\n3. Step\nmore lazy\n   <!-- note\n## Next Section\n-->\n",
            id="numbered-sibling-between-lazy-continuations",
        ),
        "=\n2. Step\n   ```\n",
        "-\n2. Step\n   <!-- note\n## Next Section\n-->\n",
        "-\n2. Step\n   ```\n## Next Section\n```\n",
        "1.\n2. Step\n   <!-- note\n## Next Section\n-->\n",
        "> Note\n2. Step\n   <!-- note\n## Next Section\n-->\n",
        "-     code\n  ```\n## Next Section\n```\n",
        "-     code\n  <!-- note\n## Next Section\n-->\n",
        pytest.param(
            "- Outer\n  -     code\n  <!-- note\n## Next Section\n-->\n",
            id="nested-wide-list-padding",
        ),
        pytest.param(
            "- Step\nlazy\n  <!-- note\n## Next Section\n-->\n",
            id="bullet-with-lazy-continuation",
        ),
        pytest.param(
            "- Step\n[info]: /about\n  <!-- note\n## Next Section\n-->\n",
            id="bullet-with-reference-shaped-lazy-continuation",
        ),
        pytest.param(
            "Plain paragraph\n    <!-- note -->\n2. Step\n   ```\n",
            id="inline-comment-continuing-paragraph",
        ),
        pytest.param(
            "- ```\n  code\n  ```\n  <!-- note\n## Next Section\n-->\n",
            id="marker-line-fence",
        ),
    ),
)
def test_npm_checklist_does_not_count_a_row_hidden_by_document_markup(
    tmp_path: Path, example: str
) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example follow-up\n  - Evidence"
    header = b"# Repository Initialization Checklist\n\n## Unresolved Settings\n"
    original_body = f"\n{example}\n{item}\n".encode()
    baseline = header + original_body
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (False,)
    change = checklist.plan_checklist_change(tmp_path, item)
    assert change.baseline == baseline
    assert change.expected == header + f"\n{item}\n".encode() + original_body
    assert target.read_bytes() == baseline

    target.write_bytes(change.expected)
    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (True,)
    assert checklist.plan_checklist_change(tmp_path, item).expected == change.expected
    assert target.read_bytes() == change.expected


@pytest.mark.parametrize(
    ("owner_text", "recorded"),
    (
        pytest.param("- First\n2. Step\n  <!-- note", False, id="dedented-numbered-sibling"),
        pytest.param("- Step\nlazy\n2. More\n  <!-- note", False, id="sibling-after-lazy-text"),
        pytest.param("- Step\n-\n\n  <!-- document comment", False, id="empty-sibling"),
        pytest.param("9. Ninth\n10. Tenth\n   <!-- note", False, id="wider-sibling"),
        pytest.param(
            "1. First\n2. Second\n3. Third\n   ```bash\n   # note\n   ```",
            True,
            id="fence-in-third-item",
        ),
        pytest.param(
            "8. Eighth\n9. Ninth\n10. Tenth\n    ```bash\n    # note\n    ```",
            True,
            id="fence-in-tenth-item",
        ),
        pytest.param("- ### Topic\nlazy\n  <!-- note", False, id="dedent-after-item-heading"),
        pytest.param(
            "- ### Topic\nlazy\n  <!-- note\n## Next Section\n-->\n",
            True,
            id="document-comment-hides-next-heading",
        ),
        pytest.param(
            "20. Text\n    ### Heading\nlazy\n    <!-- note", True, id="wide-item-heading"
        ),
        pytest.param(
            "- Step\n      <!-- a -->\nlazy\n  <!-- note\n## Next Section\n-->\n",
            False,
            id="indented-inline-comment-in-item",
        ),
        pytest.param(
            "[info]: /about\n    <!-- note -->\n2. Step\n   ```", None, id="definition-before-fence"
        ),
        pytest.param("- | a |\n  | - |\nlazy\n  <!-- note", None, id="nested-table-before-comment"),
        pytest.param(
            "- | a |\n  | - |\n  | b |\nlazy\n  <!-- note",
            None,
            id="nested-table-with-body-before-comment",
        ),
        pytest.param("- | a |\n  | - |\nlazy", True, id="nested-table-before-ordinary-row"),
        pytest.param(
            "- Step\n===\n  <!-- note\n## Next Section\n-->\n", False, id="dedented-equals"
        ),
        pytest.param(
            "- Step\n--\n  <!-- note\n## Next Section\n-->\n", False, id="dedented-dashes"
        ),
        pytest.param("- Step\n---\n  <!-- note\n## Next Section\n-->\n", True, id="thematic-break"),
        pytest.param("- Parent\n  ## Inner topic", True, id="nested-atx-heading"),
        pytest.param("- Parent\n  ## Unresolved Settings", True, id="nested-target-heading"),
        pytest.param("- Parent\n  Child topic\n  ----------", True, id="nested-setext-heading"),
        pytest.param("- Topic\n  ===\nlazy\n  <!-- note", False, id="item-equals-underline"),
        pytest.param("- Topic\n  --\nlazy\n  <!-- note", False, id="item-dash-underline"),
        pytest.param("- Topic\n    ---\nlazy\n  <!-- note", False, id="item-indented-underline"),
        pytest.param(
            "- Outer\n  > - Inner\n  >   more\n  >   ===\nlazy\n  <!-- note",
            False,
            id="quoted-item-owns-underline",
        ),
        pytest.param(
            "- Outer\n  > - Inner\n  >   more\n  > ===\nlazy\n  <!-- note",
            True,
            id="quote-alone-does-not-own-underline",
        ),
        pytest.param(
            "- Topic\n  ===\nlazy\n  <!-- note\n## Next Section\n-->\n",
            True,
            id="comment-after-item-underline-hides-heading",
        ),
        pytest.param("10. Text\n    ---\nNext topic\n---", False, id="wide-item-then-root-setext"),
        pytest.param(
            "- Outer\n  - Inner\n  ===\nlazy\n  <!-- note", True, id="underline-outside-inner-item"
        ),
        pytest.param(
            "- Outer\n  - Inner\n    ===\nlazy\n  <!-- note",
            False,
            id="underline-inside-inner-item",
        ),
        pytest.param(
            "- Outer\n  > Topic\n  ===\nlazy\n  <!-- note", True, id="underline-outside-quote"
        ),
        pytest.param(
            "- Outer\n  > Topic\n  > ===\nlazy\n  <!-- note", False, id="underline-inside-quote"
        ),
        pytest.param("> Notes\nNext section\n---", True, id="setext-after-lazy-quote-text"),
        pytest.param("> Notes\n>\nNext topic\n---", False, id="heading-after-quoted-blank"),
        pytest.param(
            "- Step\n  > q\n  >\nlazy\n  <!-- note", False, id="document-comment-after-quoted-blank"
        ),
        pytest.param("> a\n>\n> ===\nlazy\n---", True, id="new-paragraph-after-quoted-blank"),
        pytest.param(
            "- A\n  2. B\n  ===\nlazy\n  <!-- note", False, id="noninterrupting-item-with-comment"
        ),
        pytest.param(
            "- A\n  2. B\n  ===\nNext topic\n---", False, id="noninterrupting-item-before-heading"
        ),
        pytest.param(
            "- A\n  01. B\n  ===\nlazy\n  <!-- note", None, id="padded-marker-interruption"
        ),
        pytest.param(
            "- A\n  - B\n\n    C\n  ===\nlazy\n  <!-- note",
            True,
            id="nested-paragraph-after-blank-before-comment",
        ),
        pytest.param(
            "- A\n  - B\n\n    C\n  ===\nlazy\n---",
            True,
            id="nested-paragraph-after-blank-before-heading",
        ),
        pytest.param("[documentation]: /docs\n---", True, id="rule-after-reference-definition"),
        pytest.param(
            "[info]: /about\nNext topic\n---", False, id="setext-after-reference-definition"
        ),
        pytest.param("[note]: see the docs\n---", False, id="setext-with-malformed-reference"),
        pytest.param(
            "[info]: <space containing destination>\n---", True, id="rule-after-angle-destination"
        ),
        pytest.param('[info]: /about "Title"\n---', True, id="rule-after-reference-title"),
        pytest.param(
            '[info]: /about\n"Title"\n---', True, id="rule-after-multiline-reference-title"
        ),
        pytest.param("[info]:\n/about\n---", True, id="rule-after-multiline-reference-destination"),
        pytest.param("[ ]: /url\n---", False, id="reference-label-cannot-be-blank"),
        pytest.param("[a[b]: /url\n---", False, id="reference-label-unescaped-bracket"),
        pytest.param("[a\\[b]: /url\n---", True, id="reference-label-escaped-bracket"),
        pytest.param("[a]: /x>y\n---", True, id="bare-reference-destination-closing-angle"),
        pytest.param("[a]: /x<y\n---", True, id="bare-reference-destination-opening-angle"),
        pytest.param(
            "[info]: /about\n    indented\n---", None, id="indented-block-after-reference"
        ),
        pytest.param("Next topic\n    continuation\n---", False, id="multiline-document-setext"),
        pytest.param("<https://example.invalid>\n---", False, id="setext-autolink"),
        pytest.param("#topic\n---", False, id="setext-inline-hash"),
        pytest.param("| a |\n---", None, id="root-one-column-table-or-setext"),
        pytest.param("| a |\n| - |\nNext topic\n---", None, id="root-table-body-or-setext"),
        pytest.param("| a |\n| - |\n===\n---", None, id="root-table-equals-body"),
        pytest.param("| a |\n| - |\n[x]: /y\nNext\n---", None, id="root-table-reference-body"),
        pytest.param("| a |\n| - |\n--\n---", None, id="root-table-short-dashes-body"),
        pytest.param("| a |\n| - |\n    indented\n---", None, id="indented-block-after-table"),
        pytest.param("| a |\n| - |\n## Other section", False, id="ordinary-heading-after-table"),
        pytest.param("| a | b |\n---", False, id="two-column-header-and-one-delimiter"),
        pytest.param(
            "| a |\n| - | - |\nNext topic\n---", False, id="one-column-header-and-two-delimiters"
        ),
        pytest.param(
            "- Step\nA <!-- c -->\nmore\n  <!-- note", True, id="lazy-text-before-block-comment"
        ),
        pytest.param("- Step\nA <!-- c -->\nmore\n---", True, id="lazy-text-before-thematic-break"),
        pytest.param("<!-- note\n-->## Next Section", True, id="heading-on-comment-closer"),
        pytest.param("<!-- note\n-->## Unresolved Settings", True, id="target-on-comment-closer"),
        pytest.param(
            "- A\n  - B\n  ---\n    C\n  ===\nlazy\n  <!-- note",
            False,
            id="rule-closes-inner-before-comment",
        ),
        pytest.param(
            "- A\n  - B\n  ---\n    C\n  ===\nNext topic\n---",
            False,
            id="rule-closes-inner-before-heading",
        ),
        pytest.param(
            "- A\n  - B\n  ```\n  x\n  ```\n    C\n  ===\nlazy\n  <!-- note",
            False,
            id="fence-closes-inner",
        ),
        pytest.param(
            "- A\n  2. # B\n  ===\nlazy\n  <!-- note",
            False,
            id="noninterrupting-marker-heading",
        ),
        pytest.param(
            "- A\n  2. ---\n  ===\nNext topic\n---",
            False,
            id="noninterrupting-marker-rule",
        ),
        pytest.param(
            "> A\n> 2. # B\n> ===\nlazy\n---",
            False,
            id="noninterrupting-marker-in-quote",
        ),
        pytest.param(
            "- A\n  2. ```\n  ===\nlazy\n  <!-- note",
            False,
            id="noninterrupting-marker-fence",
        ),
        pytest.param(
            "- A\n  01. B\n  ===\nlazy\n  <!-- note\n\n- | a |\n  | - |\nlazy\n  <!-- note",
            None,
            id="independent-table-and-order-rules",
        ),
        pytest.param(
            "[info]: /about\n    <!-- note -->\n---",
            None,
            id="indented-comment-after-reference-then-rule",
        ),
        pytest.param(
            "- A\n  *\n  ===\nlazy\n  <!-- note",
            False,
            id="noninterrupting-empty-bullet",
        ),
        pytest.param(
            "- A\n  1.\n  ===\nlazy\n  <!-- note",
            False,
            id="noninterrupting-empty-number",
        ),
        pytest.param(
            "- A\n  - B\n\n      C\nlazy\n  <!-- note",
            True,
            id="nested-prose-six-columns",
        ),
        pytest.param(
            "- A\n  - B\n\n        C\nlazy\n  <!-- note",
            False,
            id="nested-indented-code-eight-columns",
        ),
        pytest.param(
            "- A\n  - B\n    - C\n\n      D\nNext\n---",
            True,
            id="three-level-loose-list",
        ),
        pytest.param(
            "> a\nlazy\n> ===\nmore\n---",
            False,
            id="quoted-heading-after-lazy",
        ),
        pytest.param(
            "> a\n\nlazy\n> ===\nmore\n---",
            True,
            id="quoted-line-after-real-blank",
        ),
        pytest.param(
            "plain\n> ===\nmore\n---",
            True,
            id="new-quote-with-underline-shaped-text",
        ),
        pytest.param(
            "[a]: /x\\ y\n---",
            False,
            id="reference-backslash-space",
        ),
        pytest.param(
            "[a]: /x\\\n---",
            True,
            id="reference-trailing-backslash",
        ),
        pytest.param(
            "> [r]: /u\n> ===\nlazy\n---",
            True,
            id="reference-in-quote",
        ),
        pytest.param(
            "> > A\n> B\n> ===\nlazy\n---",
            True,
            id="nested-quote-lazy",
        ),
        pytest.param(
            "> - A\n> B\n> ===\nlazy\n---",
            True,
            id="quoted-list-lazy",
        ),
        pytest.param(
            "10. A\n    - B\n    ---\n      C\n    ===\nNext topic\n---",
            False,
            id="wide-item-rule",
        ),
        pytest.param(
            "- A\n  - B\n    - C\n    ---\n      D\n    ===\nlazy\n  <!-- note",
            False,
            id="three-level-list-rule",
        ),
        pytest.param(
            "> [r]: /u\nlazy\n---",
            None,
            id="quoted-definition-before-dedent",
        ),
        pytest.param(
            "- [r]: /u\nlazy\n---",
            None,
            id="list-definition-before-dedent",
        ),
        pytest.param(
            "- [r]: /u\n      <!-- c -->\n  ===\nlazy\n  <!-- note",
            None,
            id="list-definition-before-indented-comment",
        ),
        pytest.param(
            "- A\n  * \n  ===\nlazy\n  <!-- note",
            False,
            id="whitespace-only-bullet",
        ),
        pytest.param(
            "- A\n  1. \n  ===\nlazy\n  <!-- note",
            False,
            id="whitespace-only-ordered-marker",
        ),
        pytest.param(
            "- A\n  ===\n      code\n  ===\nlazy\n  <!-- note",
            True,
            id="indented-code-after-item-setext",
        ),
        pytest.param(
            "> ---\n>     x\n> ===\nlazy\n---",
            True,
            id="indented-code-after-quoted-rule",
        ),
        pytest.param(
            "- [r]: /u\nfresh note",
            True,
            id="control-definition-dedent-prose",
        ),
        pytest.param(
            "- [r]: /u\n## Other",
            False,
            id="control-definition-dedent-heading",
        ),
        pytest.param(
            "> [r]: /u\n\nlazy\n---",
            False,
            id="control-definition-after-real-blank",
        ),
        pytest.param(
            "> [r]: /u\nlazy\n---\n\n## Other",
            False,
            id="control-definition-disagreement-outside-section",
        ),
        pytest.param(
            "- A\n  *\t\n  ===\nlazy\n  <!-- note",
            False,
            id="control-blank-tab-bullet",
        ),
        pytest.param(
            "- A\n  - \n  ===\nlazy\n  <!-- note",
            True,
            id="control-spaced-dash-is-setext",
        ),
        pytest.param(
            "- A\n  ===\n     code\n  ===\nlazy\n  <!-- note",
            False,
            id="control-three-columns-after-item-setext",
        ),
        pytest.param(
            "[info]: /about(\n---",
            None,
            id="root-reference-invalid-unbalanced-destination",
        ),
        pytest.param(
            "[info]: /about((\n---",
            None,
            id="gfm-two-open-delimiters",
        ),
        pytest.param(
            "[info]: /about(a\\)\n---",
            None,
            id="gfm-escaped-close-leaves-depth",
        ),
        pytest.param(
            '[info]: /about( "Title"\n---',
            None,
            id="gfm-inline-title-with-open-destination",
        ),
        pytest.param(
            "[info]:\n/about(\n---",
            None,
            id="gfm-continuation-destination",
        ),
        pytest.param(
            "> [info]: /about(\n> ===\nlazy\n---",
            None,
            id="gfm-quoted-open-destination",
        ),
        pytest.param(
            "- [info]: /about(\n  ===\nlazy\n---",
            None,
            id="gfm-list-open-destination",
        ),
        pytest.param(
            "[info]: /about)\n---",
            False,
            id="gfm-unmatched-close-control",
        ),
        pytest.param(
            "[info]: /about)(\n---",
            False,
            id="gfm-close-before-open-control",
        ),
        pytest.param(
            "[info]: /about(a)\n---",
            True,
            id="gfm-balanced-control",
        ),
        pytest.param(
            "[info]: /about\\(\n---",
            True,
            id="gfm-escaped-opener-control",
        ),
        pytest.param(
            "[info]: </about(>\n---",
            True,
            id="gfm-angle-destination-control",
        ),
        pytest.param(
            "[info]: /about( extra\n---",
            False,
            id="gfm-extraneous-trailing-control",
        ),
        pytest.param(
            "[info]: /about(",
            True,
            id="gfm-unchanged-item-without-underline",
        ),
        pytest.param(
            "[info]: /about(\n---\n\n## Other",
            False,
            id="gfm-irrelevant-disagreement-before-heading",
        ),
        pytest.param(
            "[info]: /about(\n---\n\nNext topic\n---",
            False,
            id="gfm-irrelevant-disagreement-before-setext",
        ),
        pytest.param(
            "| a |\n| - |\nNext topic\n---\n\n> [r]: /u\nlazy\n---",
            None,
            id="gfm-table-before-quoted-reference",
        ),
        pytest.param(
            "> [r]: /u\nlazy\n---\n\n| a |\n| - |\nNext topic\n---",
            None,
            id="gfm-quoted-reference-before-table",
        ),
        pytest.param(
            "| a |\n| - |\nNext topic\n---\n\n[info]: /about(\n---",
            None,
            id="gfm-table-before-open-destination",
        ),
        pytest.param(
            "[info]: /about(\n---\n\n| a |\n| - |\nNext topic\n---",
            None,
            id="gfm-open-destination-before-table",
        ),
        pytest.param(
            "| a |\n| - |\nNext topic\n---\n\n> [r]: /u\nlazy\n---\n\n## Other",
            False,
            id="gfm-table-reference-before-unambiguous-heading",
        ),
        pytest.param(
            "[info]: /about((((((((((((((((((((((((((((((((\n---",
            None,
            id="gfm-open-depth-32",
        ),
        pytest.param(
            "[info]: /about(((((((((((((((((((((((((((((((((\n---",
            False,
            id="gfm-open-depth-33",
        ),
        pytest.param(
            "[info]: /about(((((((((((((((((((((((((((((((())))))))))))))))))))))))))))))))\n---",
            True,
            id="gfm-balanced-depth-32",
        ),
        pytest.param(
            "[info]: /about((((((((((((((((((((((((((((((((()))))))))))))))))))))))))))))))))\n---",
            None,
            id="gfm-balanced-depth-33",
        ),
        pytest.param(
            "[info]: /about((((((((((((((((((((((((((((((((()))))))))))))))))))))))))))))))))\n---\n\n## Other",
            False,
            id="gfm-balanced-depth-before-later-heading",
        ),
        pytest.param(
            "> > A\nlazy\n> B\n> ===\nmore\n---",
            True,
            id="fable-owner-two-quotes",
        ),
        pytest.param(
            "> - A\nlazy\n> B\n> ===\nmore\n---",
            True,
            id="fable-owner-quote-list",
        ),
        pytest.param(
            "> > [r]: /u\n> B\n> ===\nmore\n---",
            None,
            id="fable-owner-reference",
        ),
        pytest.param(
            "10. A\n    - B\n    ---\nNext topic\n---",
            False,
            id="fable-rule-wide-list",
        ),
        pytest.param(
            "- A\n  - B\n    - C\n    ---\nNext topic\n---",
            False,
            id="fable-rule-deep-list",
        ),
        pytest.param(
            "10. A\n    - B\n    * * *\nNext topic\n---",
            False,
            id="fable-rule-spaced-wide",
        ),
        pytest.param(
            "> > A\nlazy\n> * * *\nmore\n---",
            False,
            id="fable-rule-partial-quote",
        ),
        pytest.param(
            "10. [r]: /u\n    ---\nNext\n---",
            None,
            id="fable-rule-wide-reference",
        ),
        pytest.param(
            "- [r]: /u\n  ---\nNext\n---",
            None,
            id="fable-rule-simple-reference",
        ),
        pytest.param(
            "10. [r]: /u\n    ***\nNext\n---",
            False,
            id="fable-rule-reference-asterisks",
        ),
        pytest.param(
            "10. [r]: /u\n\n    ---\nNext\n---",
            False,
            id="fable-rule-reference-blank-line",
        ),
        pytest.param(
            "[r]: /u\n---\nNext\n---",
            False,
            id="fable-rule-document-reference",
        ),
        pytest.param(
            "- [r]: /u\n  -\nNext\n---",
            None,
            id="fable-rule-reference-short-dash",
        ),
        pytest.param(
            "- [r]: /u\n  2. x\n  ===\nlazy\n  <!-- note",
            None,
            id="fable-list-contained-second-item",
        ),
        pytest.param(
            "- [r]: /u\n  * \n  ===\nlazy\n  <!-- note",
            None,
            id="fable-list-contained-empty-marker",
        ),
        pytest.param(
            "[r]: /u\n2. x\n===",
            None,
            id="fable-list-document-second-item",
        ),
        pytest.param(
            "> [r]: /u\n> 2. x\n> ===\nlazy\n---",
            None,
            id="fable-list-quoted-second-item",
        ),
        pytest.param(
            "- [r]: /u\n  1. x\n  ===\nlazy\n  <!-- note",
            True,
            id="fable-list-contained-first-item",
        ),
        pytest.param(
            "- [r]: /u\n\n  2. x\n  ===\nlazy\n  <!-- note",
            True,
            id="fable-list-blank-line",
        ),
        pytest.param(
            "[r]: /u\n2. x",
            True,
            id="fable-list-no-later-boundary",
        ),
        pytest.param(
            "[r]: /u\n2. x\n## Other",
            False,
            id="fable-list-later-heading",
        ),
        pytest.param(
            "[r]: /u\n---\n---",
            None,
            id="r16-root-ref-three-dash",
        ),
        pytest.param(
            "[r]: /u\n---\n===",
            None,
            id="r16-root-ref-three-equals",
        ),
        pytest.param(
            "[r]: /u\n---\n2. x\n===",
            None,
            id="r16-root-ref-three-ordered-equals",
        ),
        pytest.param(
            "[r]: /u\n-\n===",
            None,
            id="r16-root-ref-empty-dash-equals",
        ),
        pytest.param(
            "[r]: /u\n-\n---",
            None,
            id="r16-root-ref-empty-dash-three",
        ),
        pytest.param(
            "[r]: /u\n2.\n===",
            None,
            id="r16-root-ref-empty-number",
        ),
        pytest.param(
            "[r]: /u\n* \n===",
            None,
            id="r16-root-ref-empty-star",
        ),
        pytest.param(
            "Topic\n:-\n===",
            None,
            id="r16-unpiped-left",
        ),
        pytest.param(
            "Topic\n|-\nNext\n---",
            None,
            id="r16-unpiped-prefix-pipe",
        ),
        pytest.param(
            "Topic\n-:\n===",
            None,
            id="r16-unpiped-right",
        ),
        pytest.param(
            "Topic\n:-:\n===",
            None,
            id="r16-unpiped-centered",
        ),
        pytest.param(
            "Topic\n:--\n===",
            None,
            id="r16-unpiped-short-lead",
        ),
        pytest.param(
            "Topic\n-| \n===",
            None,
            id="r16-unpiped-trailing-pipe",
        ),
        pytest.param(
            "Topic\n| - |\n===",
            None,
            id="r16-unpiped-spaced-outer-pipes",
        ),
        pytest.param(
            "A paragraph line\nTopic\n:-\n===",
            None,
            id="r16-unpiped-prior-paragraph-text",
        ),
        pytest.param(
            "Topic\n-\n===",
            False,
            id="r16-unpiped-setext-single",
        ),
        pytest.param(
            "Topic\n---",
            False,
            id="r16-unpiped-setext-triple",
        ),
        pytest.param(
            "Topic\n:--x\n===",
            False,
            id="r16-unpiped-malformed-tail",
        ),
        pytest.param(
            "Topic\n: -\n===",
            False,
            id="r16-unpiped-alignment-space",
        ),
        pytest.param(
            "Topic\n    :-\n===",
            False,
            id="r16-unpiped-indent-four",
        ),
        pytest.param(
            "Topic\n| - | - |\n===",
            False,
            id="r16-unpiped-column-mismatch",
        ),
        pytest.param(
            "[r]: /u\n---",
            True,
            id="r16-root-ref-dash-no-boundary",
        ),
        pytest.param(
            "[r]: /u\n-",
            True,
            id="r16-root-ref-empty-no-boundary",
        ),
        pytest.param(
            "Topic\n:-",
            True,
            id="r16-unpiped-table-no-boundary",
        ),
        pytest.param(
            "[r]: /u\n---\n---\n\n## Other",
            False,
            id="r16-root-ref-three-dash-consensus",
        ),
        pytest.param(
            "[r]: /u\n-\n===\n\n## Other",
            False,
            id="r16-root-ref-empty-dash-equals-consensus",
        ),
        pytest.param(
            "Topic\n:-\n===\n\n## Other",
            False,
            id="r16-unpiped-left-consensus",
        ),
        pytest.param(
            "Topic\n|-\nNext\n---\n\n## Other",
            False,
            id="r16-unpiped-prefix-pipe-consensus",
        ),
        pytest.param(
            "[r]: /u\n:-\n===",
            None,
            id="r17-reference-plain-header",
        ),
        pytest.param(
            "[a|b]: /u\n:-|-\n===",
            None,
            id="r17-reference-piped-header",
        ),
        pytest.param(
            "[a\\|b]: /u\n:-|-\n===",
            False,
            id="r17-reference-escaped-pipe",
        ),
        pytest.param(
            "[r]:\n/u\n:-\n===",
            None,
            id="r17-reference-destination-line",
        ),
        pytest.param(
            '[r]: /u\n"Title"\n:-\n===',
            None,
            id="r17-reference-title-line",
        ),
        pytest.param(
            "[r]:\n/a|b\n:-|-\n===",
            None,
            id="r17-reference-piped-destination-line",
        ),
        pytest.param(
            '[r]: /u\n"Head | value"\n:-|-\n===',
            None,
            id="r17-reference-piped-title-line",
        ),
        pytest.param(
            '[a|b]: /u\n"Title"\n:-|-\n===',
            False,
            id="r17-reference-last-line-width-mismatch",
        ),
        pytest.param(
            '[r]: /u\n"plain\nHead | value"\n:-|-\n===',
            None,
            id="r17-reference-multiline-title-last-row",
        ),
        pytest.param(
            "[r]: /u\n\n:-\n===",
            False,
            id="r17-reference-before-blank-delimiter",
        ),
        pytest.param(
            "[r]: /u\n: -\n===",
            False,
            id="r17-reference-before-malformed-delimiter",
        ),
        pytest.param(
            "[r]: /u\n:-\n===\n\n## Other",
            False,
            id="r17-reference-plain-consensus",
        ),
        pytest.param(
            "- [r]: /u\n  :-\n  ===\nlazy\n---",
            False,
            id="r17-reference-contained",
        ),
        pytest.param(
            "> [r]: /u\n> :-\n> ===\nlazy\n---",
            False,
            id="r17-reference-quoted",
        ),
        pytest.param(
            "text\n    Topic\n:-\n===",
            None,
            id="r17-continued-header",
        ),
        pytest.param(
            "text\n    | Topic |\n| - |\n===",
            None,
            id="r17-continued-piped-header",
        ),
        pytest.param(
            "text\n\tTopic\n:-\n===",
            None,
            id="r17-tab-continuation",
        ),
        pytest.param(
            "text\n\n    Topic\n:-\n===",
            False,
            id="r17-true-indented-code",
        ),
        pytest.param(
            "text\n    Topic\n\n:-\n===",
            False,
            id="r17-blank-before-delimiter",
        ),
        pytest.param(
            "text\n    Topic\n:-\n===\n\n## Other",
            False,
            id="r17-continued-header-consensus",
        ),
        pytest.param(
            "- text\n      Topic\n  :-\n  ===\nlazy\n---",
            False,
            id="r17-owned-header-continuation",
        ),
        pytest.param(
            "Topic\n\u00a0\n===",
            False,
            id="r17-nbsp",
        ),
        pytest.param(
            "Topic\n\f\n===",
            False,
            id="r17-form-feed",
        ),
        pytest.param(
            "Topic\n\u000b\n===",
            False,
            id="r17-vertical-tab",
        ),
        pytest.param(
            "Topic\n\u0085\n===",
            False,
            id="r17-next-line-space",
        ),
        pytest.param(
            "Topic\n\u2003\n===",
            False,
            id="r17-em-space",
        ),
        pytest.param(
            "Topic\n\u2028\n===",
            False,
            id="r17-unicode-line-separator",
        ),
        pytest.param(
            "Topic\n \n===",
            True,
            id="r17-ascii-space",
        ),
        pytest.param(
            "Topic\n\t\n===",
            True,
            id="r17-ascii-tab",
        ),
        pytest.param("[r]:\n:-\nTopic\n===", None, id="r18-reference-destination-delimiter"),
        pytest.param("[a|b]:\n:-|-\nTopic\n===", None, id="r18-piped-destination-delimiter"),
        pytest.param(
            '[r]: /u\n"a\n:-\nb"\nTopic\n===',
            None,
            id="r18-reference-title-delimiter",
        ),
        pytest.param(
            '[r]: /u\n"a | b\n:-|-\nc"\nTopic\n===',
            None,
            id="r18-piped-title-delimiter",
        ),
        pytest.param(
            "[r]: /u\n    Topic\n:-\n===",
            None,
            id="r18-indented-header-after-reference",
        ),
        pytest.param(
            "[r]: /u\n\n    Topic\n:-\n===",
            False,
            id="r18-blank-before-indented-header",
        ),
        pytest.param("| a |\n| - |\n\u00a0\n===", None, id="r18-table-nbsp"),
        pytest.param("| a |\n| - |\n\u0085\n===", None, id="r18-table-nel"),
        pytest.param("- > Topic\n  > :-\nlazy\n---", None, id="r18-list-quote-header"),
        pytest.param("- > [r]: /u\n  > :-\nlazy\n---", None, id="r18-list-quote-reference"),
        pytest.param("- > | A |\n  > | - |\nlazy\n---", None, id="r18-list-quote-piped"),
        pytest.param("- > Topic\n  :-\nlazy\n---", True, id="r18-delimiter-outside-quote"),
        pytest.param(
            "> - | A |\n>   :-|-\nlazy\n---",
            None,
            id="r18-quote-parent-table-before-list",
        ),
        pytest.param(
            "- - | A |\n    :-|-\nlazy\n---",
            None,
            id="r18-list-parent-table-before-list",
        ),
        pytest.param(
            '[r]: /u\n"a\n\u00a0\nb"\n===',
            True,
            id="r19-reference-title-non-ascii-text",
        ),
        pytest.param("[r]:\u00a0\nTopic\n===", False, id="r19-reference-non-ascii-destination"),
        pytest.param(
            "> > | A |\n> :-|-\nlazy\n---",
            None,
            id="r19-partial-quote-owner-table",
        ),
        pytest.param(
            "- > | A |\n    :-|-\nlazy\n---",
            None,
            id="r19-list-parent-table-before-quote",
        ),
        pytest.param('[r]: /u\n"a\n## Other\nb"', False, id="r19-title-atx-boundary"),
        pytest.param('[r]: /u\n"a\n---\nb"', False, id="r19-title-thematic-boundary"),
        pytest.param(
            "> | A |\n> ---\n> row\nlazy\n---",
            None,
            id="r19-quoted-dash-delimiter",
        ),
        pytest.param(
            '[r]: /u\n"a\n--\nb"\n===',
            None,
            id="r19-title-dash-disagreement",
        ),
        pytest.param(
            '[r]: /u\n"a\n2. note\nb"\n===',
            None,
            id="r19-title-ordered-marker-disagreement",
        ),
        pytest.param(
            '[r]: /u\n"a\n<z>\nb"\n===',
            True,
            id="r19-title-inline-tag-control",
        ),
        pytest.param(
            '[r]: /u\n"a\n<?note?>\nb"\n===',
            None,
            id="r19-title-processing-instruction",
        ),
        pytest.param(
            '[r]: /u\n"a\n<![CDATA[done]]>\nb"\n===',
            None,
            id="r19-title-cdata-block",
        ),
        pytest.param(
            '[r]: /u\n"a\n<script>\nb"\n===',
            None,
            id="r19-title-raw-script-block",
        ),
        pytest.param(
            '[r]: /u\n"a\n<!TEST>\nb"\n===',
            None,
            id="r19-title-html-declaration",
        ),
        pytest.param('[r]: /u\v"title"\n---', None, id="r19-gfm-vertical-tab-destination"),
        pytest.param('[r]: /u\f"title"\n---', None, id="r19-gfm-form-feed-destination"),
        pytest.param('[r]: /u\n"a\n<div>\nb"\n## Other', True, id="r20-title-block-tag"),
        pytest.param('[r]: /u\n"a\n</DIV>\nb"\n## Other', True, id="r20-title-end-tag"),
        pytest.param('[r]: /u\n"a\n<divx>\nb"\n## Other', False, id="r20-title-tag-prefix"),
        pytest.param('[r]: /u\n"a\n    <div>\nb"\n## Other', False, id="r20-title-indented-tag"),
        pytest.param('[r]: /u\n"a\n<search>\nb"\n## Other', None, id="r20-gfm-search-tag"),
        pytest.param('[r]: /u\n"a\n<div\v>\nb"\n## Other', None, id="r20-tag-vertical-tab"),
        pytest.param('[r]: /u\n"a\n<div\u00a0>\nb"\n## Other', None, id="r20-tag-nbsp"),
        pytest.param('[r]: /u\n"a\n<!x>\nb"\n===', None, id="r20-title-lower-declaration"),
        pytest.param(
            '[r]: /u\n"a\n<!x>\nb"\n===\n\n## Other',
            False,
            id="r20-title-later-section",
        ),
        pytest.param("[r]:\n<z>\n---", True, id="r20-angle-destination-type-seven"),
        pytest.param("[a\nb]: /u\n---", True, id="r20-wrapped-label"),
        pytest.param("[a\\]\nb]: /u\n---", True, id="r20-wrapped-escaped-label"),
        pytest.param("[a\\\nb]: /u\n---", True, id="r20-wrapped-after-backslash"),
        pytest.param("[a\n\nb]: /u\n---", False, id="r20-blank-breaks-label"),
        pytest.param("[a\n## Other\nb]: /u\n---", False, id="r20-heading-breaks-label"),
        pytest.param("[\u00a0\n\u00a0]: /u\n---", None, id="r20-wrapped-nbsp-label"),
        pytest.param("> [a\nb]: /u\nlazy\n---", None, id="r20-wrapped-lazy-quote-label"),
        pytest.param(
            "[" + "a" * 998 + "\nb]: /u\n---",
            True,
            id="r20-label-limit-excludes-line-feed",
        ),
        pytest.param(
            "[" + "a" * 998 + "\nbc]: /u\n---",
            None,
            id="r20-label-limit-renderer-disagreement",
        ),
        pytest.param('[r]: /u\n"a\n<source>\nb"\n## Other', None, id="r21-gfm-source-title"),
        pytest.param("[r]:\n<source>\n## Other", None, id="r21-gfm-source-destination"),
        pytest.param("[a\n<source>\nb]: /u\n## Other", None, id="r21-gfm-source-label"),
        pytest.param("[r]:\n<div>\n## Other", True, id="r21-shared-html-after-reference-start"),
        pytest.param(
            "[r]:\n<div\u00a0>\n## Other\n\n## Other",
            False,
            id="r21-html-destination-views-reconverge",
        ),
        pytest.param('[r]: /u\n"a\n<pre\v>\nb"\n---', None, id="r21-raw-tag-vertical-tab"),
        pytest.param('[r]: /u\n"a\n<pre\u00a0>\nb"\n---', None, id="r21-raw-tag-nbsp"),
        pytest.param('[r]: /u\n"a\n<pre/>\nb"\n===', True, id="r21-self-closing-raw-name-control"),
        pytest.param("<div\u00a0>\n## Other", None, id="r21-root-html-nbsp"),
        pytest.param("Topic\n<div\u00a0>\n## Other", None, id="r21-html-interrupts-paragraph"),
        pytest.param("<z\u00a0>\n## Other", None, id="r21-custom-html-start"),
        pytest.param("Topic\n<z\u00a0>\n## Other", False, id="r21-custom-html-inside-paragraph"),
        pytest.param(
            "[" + "a" * 997 + "\nb\nc]: /u\n---",
            None,
            id="r21-gfm-label-counts-line-feeds",
        ),
        pytest.param("[" + "\u00e9" * 500 + "]: /u\n---", True, id="r21-gfm-label-byte-limit"),
        pytest.param(
            "[" + "\u00e9" * 501 + "]: /u\n---",
            None,
            id="r21-gfm-multibyte-label-too-long",
        ),
        pytest.param(
            "[" + "\U0001f642" * 500 + "]: /u\n---",
            None,
            id="r21-micromark-label-utf16-units",
        ),
        pytest.param(
            "[" + "a" * 994 + "\n    b]: /u\n---",
            True,
            id="r21-micromark-label-continuation-fits",
        ),
        pytest.param(
            "[" + "a" * 994 + "\n      b]: /u\n---",
            None,
            id="r21-micromark-label-counts-continuation-indent",
        ),
        pytest.param(
            "[" + "a" * 998 + "\tb]: /u\n---",
            None,
            id="r21-micromark-label-counts-expanded-tab",
        ),
        pytest.param("- [a\n<div>\n## Other", True, id="html-exits-wrapped-list-label"),
        pytest.param("> [a\n<div>\n## Other", True, id="html-exits-wrapped-quote-label"),
        pytest.param("[r]: /u\n<z\u00a0>\n## Other", None, id="custom-html-after-reference"),
        pytest.param(
            "[r]: /u\n<z\u00a0>\n## Other\n\n## Later",
            False,
            id="custom-html-after-reference-views-rejoin",
        ),
        pytest.param("[r]: /u\n<z\u00a0?>\n## Other", False, id="malformed-custom-html-is-text"),
        pytest.param(
            '> [ref]: /help\n"title"\n<widget\u00a0>\n## Other',
            None,
            id="root-html-after-lazy-quote-title",
        ),
        pytest.param(
            "- [ref]:\n/help\n<widget\u00a0>\n## Other",
            None,
            id="root-html-after-lazy-list-destination",
        ),
        pytest.param(
            '> [ref]: /help "a\nreport"\n<widget\u00a0>\n## Other\n\n## Later',
            False,
            id="root-html-after-lazy-title-later-heading",
        ),
        pytest.param(
            '> [ref]: /help\n"title"\n<widget\u00a0> Example text\n## Other',
            False,
            id="lazy-reference-followed-by-inline-tag",
        ),
        pytest.param(
            '[ref]: /help\n<widget\u00a0aria-label="Example report" />\n## Other',
            None,
            id="custom-html-attributes-after-reference",
        ),
        pytest.param(
            '[ref]: /help\n</widget\u2003title="Example report">\n## Other',
            False,
            id="custom-closing-tag-with-attribute-is-text",
        ),
    ),
)
def test_npm_checklist_rows_after_list_boundaries(
    tmp_path: Path, owner_text: str, recorded: bool | None
) -> None:
    """Count and plan the same row according to its actual document section."""

    checklist = importlib.import_module("first_adoption_checklist")
    header = b"# Repository Initialization Checklist\n\n## Unresolved Settings\n"
    item = "- [ ] Example adoption follow-up\n  - Example evidence"
    suffix = f"\n{owner_text}\n\n{item}\n".encode()
    baseline = header + suffix
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    if recorded is None:
        with pytest.raises(checklist.ChecklistStructureError):
            checklist.recorded_checklist_items(tmp_path, (item,))
        with pytest.raises(checklist.ChecklistStructureError):
            checklist.plan_checklist_change(tmp_path, item)
        assert target.read_bytes() == baseline
        return

    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (recorded,)
    change = checklist.plan_checklist_change(tmp_path, item)
    assert change.baseline == target.read_bytes() == baseline
    if recorded:
        assert change.expected == baseline
    else:
        assert change.expected == header + f"\n{item}\n".encode() + suffix
        target.write_bytes(change.expected)
        assert checklist.recorded_checklist_items(tmp_path, (item,)) == (True,)
        assert checklist.plan_checklist_change(tmp_path, item).expected == change.expected
        assert target.read_bytes() == change.expected


@pytest.mark.parametrize(
    ("prefix", "continuation_prefix", "owner"),
    [
        ("", "", ()),
        ("> ", "> ", (("quote", 1),)),
        ("- ", "  ", (("list", 2),)),
        ("> ", "", (("quote", 1),)),
        ("10.    ", "", (("list", 7),)),
    ],
    ids=["document", "owned-quote", "owned-list", "lazy-quote", "lazy-list"],
)
@pytest.mark.parametrize("destination", ["===", "--", "---", "-", "#"])
@pytest.mark.parametrize("columns", [3, 4])
def test_next_line_reference_preserves_literal_destinations_and_block_boundaries(
    prefix: str,
    continuation_prefix: str,
    owner: tuple[tuple[str, int], ...],
    destination: str,
    columns: int,
) -> None:
    """Resolve ordinary reference destinations without trimming their block context."""
    checklist = importlib.import_module("first_adoption_checklist")
    physical = (prefix + "[map]:", continuation_prefix + " " * columns + destination)
    lazy = bool(prefix and not continuation_prefix)
    for markdown_it, gfm in [(False, False), (True, False), (False, True)]:
        if columns == 3:
            is_destination = destination in ("===", "--") and (lazy or markdown_it)
        else:
            is_destination = not (
                markdown_it and prefix == "10.    " and destination in ("---", "#")
            )
        expected = (1, "all") if is_destination else None
        assert (
            checklist._reference_block(
                physical, 0, "[map]:", owner, {}, markdown_it_blocks=markdown_it, gfm_blocks=gfm
            )
            == expected
        )


@pytest.mark.parametrize("prefix", ["> ", "- "], ids=["quote", "list"])
def test_lazy_reference_leaves_a_later_document_heading(prefix: str) -> None:
    """A plain lazy reference destination is opaque in both source views."""
    checklist = importlib.import_module("first_adoption_checklist")
    document = f"{prefix}[map]:\n===\n\n## Garden path\n"
    for markdown_it, gfm in [(False, False), (True, False), (False, True)]:
        visible, _, sections, _ = checklist._visible_lines(
            document, markdown_it_blocks=markdown_it, gfm_blocks=gfm
        )
        assert visible[:2] == (None, None)
        assert sections == {3}


def test_opaque_example_span_releases_previous_list_owner(monkeypatch: Any) -> None:
    """Observe ownership at the separator after an opaque example block."""
    checklist = importlib.import_module("first_adoption_checklist")
    # Treat the plain example element as recognized by the alternate view.
    # This keeps the test focused on parser state after the opaque span.
    ordinary_html = checklist._RAW_HTML_BLOCK_START
    example_tag = '<garden-card data-name="orchard">'
    matcher = re.compile(r"(?!<garden-card )" + ordinary_html.pattern)
    monkeypatch.setattr(checklist, "_RAW_HTML_BLOCK_START", matcher)
    match_prefix = checklist._match_container_prefix
    separator_owners: list[tuple[tuple[str, int], ...]] = []

    def observe(line: str, owner: tuple[tuple[str, int], ...], **kwargs: Any) -> Any:
        if line == "    ":
            separator_owners.append(owner)
        return match_prefix(line, owner, **kwargs)

    monkeypatch.setattr(checklist, "_match_container_prefix", observe)
    document = f"- [map]:\n/maps\n{example_tag}\nGarden notes.\n\t\n## A path\n"
    visible, _, sections, compare = checklist._visible_lines(document, markdown_it_blocks=True)

    assert compare
    assert visible[2:4] == (None, None)
    assert separator_owners == [()]
    assert sections == {5}


@pytest.mark.parametrize("underline", ["===", "--"])
def test_document_reference_retains_setext_view_difference(underline: str) -> None:
    """Keep both interpretations and converge at the next ordinary section."""
    checklist = importlib.import_module("first_adoption_checklist")
    document = f"[map]:\n{underline}\n\n## Garden path\n"
    _, _, commonmark_sections, compare = checklist._visible_lines(document)
    _, _, markdown_it_sections, _ = checklist._visible_lines(document, markdown_it_blocks=True)

    assert compare is True
    assert commonmark_sections == {0, 3}
    assert markdown_it_sections == {3}


@pytest.mark.parametrize(
    "reference",
    ["> [map]:\n/maps", '> [map]: /maps "Garden\npath"'],
    ids=["destination-continuation", "title-continuation"],
)
def test_existing_checklist_row_survives_ordinary_reference_continuation(
    tmp_path: Path, reference: str
) -> None:
    """A normal reference continuation leaves an existing item and its bytes intact."""
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Label the garden map\n  - Include the orchard path."
    baseline = (
        f"{checklist.CHECKLIST_TITLE}\n\n## Unresolved Settings\n\n{reference}\n\n{item}\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (True,)
    change = checklist.plan_checklist_change(tmp_path, item)
    assert change.expected == change.baseline == target.read_bytes() == baseline


def test_npm_checklist_reference_title_html_hides_unseparated_task_row(tmp_path: Path) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example adoption follow-up\n  - Example evidence"
    header = b"# Repository Initialization Checklist\n\n## Unresolved Settings\n"
    owner = f'\n[r]: /u\n"a\n<div>\nb"\n{item}\n'.encode()
    baseline = header + owner
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (False,)
    plan = checklist.plan_checklist_change(tmp_path, item)
    assert plan.baseline == target.read_bytes() == baseline
    assert plan.expected == header + f"\n{item}\n".encode() + owner


@pytest.mark.parametrize(
    ("owner_text", "ambiguous"),
    (
        ("- [a\n<div>", False),
        ("> [a\n<div>", False),
        ("[r]: /u\n<z\u00a0>", True),
        ("> [r]:\n/u\n<z\u00a0>", True),
        ('- [r]: /u\n"title"\n<z\u00a0>', True),
        ('> [r]: /u "a\ntitle"\n<z\u00a0>', True),
    ),
)
def test_npm_checklist_html_after_reference_can_hide_adjacent_task(
    tmp_path: Path, owner_text: str, ambiguous: bool
) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example adoption follow-up\n  - Example evidence"
    header = b"# Repository Initialization Checklist\n\n## Unresolved Settings\n"
    suffix = f"\n{owner_text}\n{item}\n".encode()
    baseline = header + suffix
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    if ambiguous:
        with pytest.raises(checklist.ChecklistStructureError, match="ambiguous"):
            checklist.recorded_checklist_items(tmp_path, (item,))
        with pytest.raises(checklist.ChecklistStructureError, match="ambiguous"):
            checklist.plan_checklist_change(tmp_path, item)
    else:
        assert checklist.recorded_checklist_items(tmp_path, (item,)) == (False,)
        plan = checklist.plan_checklist_change(tmp_path, item)
        assert plan.expected == header + f"\n{item}\n".encode() + suffix
    assert target.read_bytes() == baseline


def test_npm_checklist_indented_code_followed_by_non_ascii_text(tmp_path: Path) -> None:
    """Verify that a real heading closes the section and reject a splice that moves it."""
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example adoption follow-up\n  - Example evidence"
    baseline = (
        "# Repository Initialization Checklist\n\n## Unresolved Settings\n\n"
        f"    code\n\u00a0\n===\n\n{item}\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (False,)
    with pytest.raises(
        checklist.TemplateSyncMaterializationError, match="plan would not create one visible"
    ):
        checklist.plan_checklist_change(tmp_path, item)
    assert target.read_bytes() == baseline


def test_npm_checklist_list_fence_ends_when_the_list_dedents(tmp_path: Path) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example follow-up\n  - Evidence"
    baseline = (
        "# Repository Initialization Checklist\n\n"
        "## Unresolved Settings\n\n"
        "- An example\n\n"
        "  ```markdown\n"
        "  Example without a closing fence\n"
        "## Next Section\n\n"
        f"{item}\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (False,)
    change = checklist.plan_checklist_change(tmp_path, item)
    assert change.expected.index(item.encode()) < change.expected.index(b"## Next Section")
    assert target.read_bytes() == baseline


def test_npm_checklist_ignores_ambiguous_blocks_after_the_target_section(tmp_path: Path) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example follow-up\n  - Evidence"
    baseline = (
        "# Repository Initialization Checklist\n\n## Unresolved Settings\n\n"
        f"{item}\n\n## Other notes\n\n"
        "[info]: /about\n2. Example\n   ```sh\n   # Notes\n   ```\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)
    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (True,)
    assert checklist.plan_checklist_change(tmp_path, item).expected == baseline
    assert target.read_bytes() == baseline


@pytest.mark.parametrize("marker", ("-", "-  "))
def test_npm_checklist_empty_list_does_not_end_a_later_document_comment(
    tmp_path: Path, marker: str
) -> None:
    checklist = importlib.import_module("first_adoption_checklist")
    item = "- [ ] Example follow-up\n  - Evidence"
    baseline = (
        "# Repository Initialization Checklist\n\n"
        f"## Unresolved Settings\n\n{marker}\n\n  <!-- document comment\n{item}\n-->\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)

    assert checklist.recorded_checklist_items(tmp_path, (item,)) == (False,)
    assert target.read_bytes() == baseline


def test_npm_checklist_cli_refuses_a_raw_html_example(
    tmp_path: Path, capsys: CaptureFixture[str]
) -> None:
    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    audit_args = ["--audit-evidence", "npm-evidence.json"]
    preview = _render_npm_dependency_evidence(tmp_path, *audit_args, "--checklist-preview")
    matched = re.search(
        r"Item SHA-256 `([0-9a-f]{64})`\n(- \[ \] [^\n]+(?:\n  - [^\n]+)*)", preview
    )
    assert matched is not None
    item_sha256, item = matched.groups()
    baseline = (
        "# Repository Initialization Checklist\n\n"
        f"## Unresolved Settings\n\n<pre>\n{item}\n</pre>\n"
    ).encode()
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(baseline)
    options = ["--repo-root", str(tmp_path), "npm-dependencies", *audit_args]

    result = io.StringIO()
    assert (
        quality_reports.run_report(
            quality_reports.parse_args([*options, "--verify-checklist"]), stdout=result
        )
        == 1
    )
    assert "The existing checklist could not be verified." in result.getvalue()
    assert "raw HTML block" in result.getvalue()
    assert "known paths recorded." not in result.getvalue()
    with pytest.raises(SystemExit) as error:
        quality_reports.main([*options, "--plan-checklist-item", item_sha256])
    assert error.value.code == 1
    assert "raw HTML block" in capsys.readouterr().err
    assert target.read_bytes() == baseline


def test_npm_checklist_plan_preserves_unterminated_heading_line(tmp_path: Path) -> None:
    """Inserting into the last section preserves its existing bytes and EOF style."""

    checklist = importlib.import_module("first_adoption_checklist")
    baseline = b"# Repository Initialization Checklist\r\n\r\n## Unresolved Settings"
    _write_bytes(tmp_path, "_TODO-repo-init.md", baseline)
    change = checklist.plan_checklist_change(tmp_path, "- [ ] Example follow-up")
    assert change.expected == baseline + b"\r\n\r\n- [ ] Example follow-up"
    assert (tmp_path / "_TODO-repo-init.md").read_bytes() == baseline


@pytest.fixture
def checklist_change(tmp_path: Path) -> tuple[Any, Path, Any]:
    """Plan an insertion into a disposable checklist with owner content."""
    checklist = importlib.import_module("first_adoption_checklist")
    target = tmp_path / "_TODO-repo-init.md"
    target.write_bytes(
        b"\xef\xbb\xbf# Repository Initialization Checklist\r\n\r\n"
        b"## Unresolved Settings\r\n\r\n"
        b"- [x] Owner answered  \n\n## Resolution Evidence\r\nOwner text"
    )
    change = checklist.plan_checklist_change(tmp_path, "- [ ] Example follow-up\n  - Evidence")
    return checklist, target, change


def _unexpected_checklist_write(_change: object) -> str:
    """Fail a test if the writer runs when the existing file must be kept."""
    raise AssertionError("The checklist writer must not run.")


@pytest.mark.parametrize(
    "grant_modification",
    (
        None,
        "expected_sha256",
        {"item_sha256": "0" * 64},
        {"repository_root": "wrong-repository"},
        {"destination": "other-checklist.md"},
        {"baseline_sha256": "0" * 64},
        {"expected_sha256": "0" * 64},
        {"mechanism": "wrong-mechanism"},
        {"unrecognized_field": True},
    ),
)
def test_npm_checklist_write_requires_exact_authorization(
    checklist_change: tuple[Any, Path, Any],
    monkeypatch: Any,
    grant_modification: dict[str, object] | str | None,
) -> None:
    """Missing or mismatched authorization prevents invoking the writer."""
    checklist, target, change = checklist_change
    monkeypatch.setattr(checklist, "_replace_checklist", _unexpected_checklist_write)
    authorization = None
    if grant_modification is not None:
        authorization = asdict(change.scope)
        if isinstance(grant_modification, str):
            del authorization[grant_modification]
        else:
            authorization.update(grant_modification)

    attempt = checklist.apply_checklist_change(change, authorization)

    assert attempt.writer_status == "not_authorized"
    assert attempt.scope == change.scope
    assert attempt.writer_return is None
    assert target.read_bytes() == change.baseline


def test_npm_checklist_write_rechecks_the_approved_baseline(
    checklist_change: tuple[Any, Path, Any], monkeypatch: Any
) -> None:
    """Owner edits made since planning prevent even an authorized write."""
    checklist, target, change = checklist_change
    owner_edit = change.baseline + b"\nAdditional owner notes.\n"
    target.write_bytes(owner_edit)
    monkeypatch.setattr(checklist, "_replace_checklist", _unexpected_checklist_write)

    attempt = checklist.apply_checklist_change(change, asdict(change.scope))

    assert attempt.writer_status == "stale"
    assert attempt.writer_return is None
    assert target.read_bytes() == owner_edit


def test_npm_checklist_write_preserves_exact_surrounding_bytes(
    checklist_change: tuple[Any, Path, Any], monkeypatch: Any
) -> None:
    """The authorized replacement can be verified by a separate exact byte read."""
    checklist, target, change = checklist_change
    expected = (
        b"\xef\xbb\xbf# Repository Initialization Checklist\r\n\r\n"
        b"## Unresolved Settings\r\n\r\n"
        b"- [ ] Example follow-up\r\n  - Evidence\r\n\r\n"
        b"- [x] Owner answered  \n\n## Resolution Evidence\r\nOwner text"
    )

    def unexpected_readback(_attempt: object) -> None:
        raise AssertionError("Applying the change must not reconcile its own result.")

    with monkeypatch.context() as isolated:
        isolated.setattr(checklist, "reconcile_checklist_write", unexpected_readback)
        attempt = checklist.apply_checklist_change(change, asdict(change.scope))

    assert attempt.writer_status == "returned"
    assert attempt.writer_return == "replaced"
    assert attempt.writer_error is None
    assert attempt.scope == change.scope
    readback = checklist.reconcile_checklist_write(attempt)
    assert readback.attempt_id == attempt.attempt_id
    assert readback.effect == "complete"
    assert readback.observed_sha256 == hashlib.sha256(expected).hexdigest()
    assert target.read_bytes() == expected


def test_npm_checklist_write_leaves_another_writer_lock_untouched(
    checklist_change: tuple[Any, Path, Any],
) -> None:
    """A cooperating writer's existing lock prevents replacement and remains intact."""
    checklist, target, change = checklist_change
    lock = target.with_name(f".{target.name}.checklist-write.lock")
    lock_contents = b"Existing writer lock"
    lock.write_bytes(lock_contents)

    attempt = checklist.apply_checklist_change(change, asdict(change.scope))

    assert attempt.writer_status == "raised"
    assert attempt.writer_return is None
    readback = checklist.reconcile_checklist_write(attempt)
    assert readback.effect == "unchanged"
    assert readback.observed_sha256 == change.scope.baseline_sha256
    assert target.read_bytes() == change.baseline
    assert lock.read_bytes() == lock_contents


@pytest.mark.parametrize("writer_status", ("returned", "raised"))
@pytest.mark.parametrize("readback_effect", ("unchanged", "different", "complete"))
def test_npm_checklist_readback_reconciles_a_writer_failure(
    checklist_change: tuple[Any, Path, Any],
    monkeypatch: Any,
    writer_status: str,
    readback_effect: str,
) -> None:
    """Failure returns and exceptions leave the file effect to a fresh read."""
    checklist, target, change = checklist_change
    observed = {
        "unchanged": change.baseline,
        "different": change.expected.replace(b"  - Evidence\r\n", b"", 1),
        "complete": change.expected,
    }[readback_effect]
    writer_calls: list[object] = []

    def fail_write(planned_change: object) -> str:
        writer_calls.append(planned_change)
        if readback_effect != "unchanged":
            target.write_bytes(observed)
        if writer_status == "raised":
            raise OSError(errno.EIO, "Injected writer failure")
        return "failed"

    monkeypatch.setattr(checklist, "_replace_checklist", fail_write)
    attempt = checklist.apply_checklist_change(change, asdict(change.scope))

    assert attempt.writer_status == writer_status
    if writer_status == "raised":
        assert "Injected writer failure" in str(attempt.writer_error)
        assert attempt.writer_return is None
    else:
        assert attempt.writer_return == "failed"
        assert attempt.writer_error is None
    readback = checklist.reconcile_checklist_write(attempt, expected_bytes=change.expected)
    assert readback.attempt_id == attempt.attempt_id
    assert readback.effect == readback_effect
    assert readback.observed_sha256 == hashlib.sha256(observed).hexdigest()
    if readback_effect == "different":
        assert asdict(readback.difference) == {
            "first_different_byte": change.expected.index(b"  - Evidence\r\n"),
            "expected_size": len(change.expected),
            "observed_size": len(observed),
            "line_endings_only": False,
        }
    else:
        assert readback.difference is None
    assert writer_calls == [change]


def test_npm_checklist_readback_distinguishes_changed_line_endings(
    checklist_change: tuple[Any, Path, Any],
) -> None:
    checklist, target, change = checklist_change
    attempt = checklist.apply_checklist_change(change, asdict(change.scope))
    changed_bytes = change.expected.replace(b"\r\n", b"\n")
    target.write_bytes(changed_bytes)

    readback = checklist.reconcile_checklist_write(attempt, expected_bytes=change.expected)
    assert readback.effect == "different"
    assert asdict(readback.difference) == {
        "first_different_byte": change.expected.index(b"\r"),
        "expected_size": len(change.expected),
        "observed_size": len(changed_bytes),
        "line_endings_only": True,
    }


def test_npm_checklist_emits_intent_before_writing(
    checklist_change: tuple[Any, Path, Any],
    monkeypatch: Any,
) -> None:
    checklist, target, change = checklist_change
    monkeypatch.setattr(checklist, "_replace_checklist", _unexpected_checklist_write)

    def fail_to_save(attempt: Any) -> None:
        assert attempt.writer_status == "unknown"
        assert attempt.scope == change.scope
        assert target.read_bytes() == change.baseline
        raise OSError(errno.EIO, "Unable to retain intent")

    with pytest.raises(OSError, match="Unable to retain intent"):
        checklist.apply_checklist_change(change, asdict(change.scope), before_write=fail_to_save)
    assert target.read_bytes() == change.baseline


def test_npm_checklist_delayed_readback_does_not_repeat_the_write(
    checklist_change: tuple[Any, Path, Any], monkeypatch: Any
) -> None:
    """An unavailable first observation can be refreshed without calling the writer again."""
    checklist, target, change = checklist_change
    attempt = checklist.apply_checklist_change(change, asdict(change.scope))
    assert attempt.writer_status == "returned"
    monkeypatch.setattr(checklist, "_replace_checklist", _unexpected_checklist_write)

    def unavailable_read(_scope: object) -> bytes:
        raise OSError(errno.EIO, "Injected readback failure")

    with monkeypatch.context() as isolated:
        isolated.setattr(checklist, "_read_checklist", unavailable_read)
        unavailable = checklist.reconcile_checklist_write(attempt)

    assert unavailable.attempt_id == attempt.attempt_id
    assert unavailable.effect == "unknown"
    assert unavailable.observed_sha256 is None
    delayed = checklist.reconcile_checklist_write(attempt)
    assert delayed.attempt_id == attempt.attempt_id
    assert delayed.effect == "complete"
    assert delayed.observed_sha256 == hashlib.sha256(change.expected).hexdigest()
    assert target.read_bytes() == change.expected


def test_npm_checklist_write_recognizes_an_already_present_item(
    checklist_change: tuple[Any, Path, Any], monkeypatch: Any
) -> None:
    """Existing exact items remain intact and are recognized as preexisting."""
    checklist, target, change = checklist_change
    target.write_bytes(change.expected)
    repeated = checklist.plan_checklist_change(
        target.parent, "- [ ] Example follow-up\n  - Evidence"
    )
    monkeypatch.setattr(checklist, "_replace_checklist", _unexpected_checklist_write)

    attempt = checklist.apply_checklist_change(repeated, asdict(repeated.scope))

    assert attempt.writer_status == "already_present"
    assert attempt.writer_return is None
    readback = checklist.reconcile_checklist_write(attempt)
    assert readback.attempt_id == attempt.attempt_id
    assert readback.effect == "preexisting"
    assert readback.observed_sha256 == hashlib.sha256(change.expected).hexdigest()
    assert target.read_bytes() == change.expected


@pytest.mark.parametrize(
    "decision_kind", ("approved", "declined", "deferred", "stale", "ambiguous")
)
def test_npm_checklist_cli_preserves_decision_and_attempt(
    tmp_path: Path, decision_kind: str, monkeypatch: Any
) -> None:
    """The visible owner decision binds any write and later readback to one attempt."""

    root_checklist = "_TODO-repo-init.md"
    initial = b"# Repository Initialization Checklist\r\n\r\n## Unresolved Settings\r\n"
    _write_bytes(tmp_path, root_checklist, initial)
    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=0, report=_npm_audit_payload(None)
    )
    audit = ["--audit-evidence", "npm-evidence.json"]
    preview = _render_npm_dependency_evidence(tmp_path, *audit, "--checklist-preview")
    item_sha = re.search(r"Item SHA-256 `([0-9a-f]{64})`", preview)
    assert item_sha is not None
    plan = _render_npm_dependency_evidence(tmp_path, *audit, "--plan-checklist-item", item_sha[1])
    scope = json.loads(plan.split("Checklist change scope\n", maxsplit=1)[1])
    decision = {
        "decision": "approved" if decision_kind in {"stale", "ambiguous"} else decision_kind,
        "owner": "fixture-owner",
        "decided_on": "2026-12-04",
        "reference": "Fixture owner's recorded decision about the exact item",
        "scope": scope,
    }
    encoded_decision = json.dumps(decision)
    if decision_kind == "ambiguous":
        encoded_decision = '{"decision": "declined", ' + encoded_decision[1:]
    _write_text(tmp_path, "owner-decision.json", encoded_decision)
    checklist = importlib.import_module("first_adoption_checklist")
    if decision_kind != "approved":
        monkeypatch.setattr(checklist, "_replace_checklist", _unexpected_checklist_write)
    target = tmp_path / root_checklist
    if decision_kind == "stale":
        target.write_bytes(initial + b"\r\nOwner edited the checklist.\r\n")
    starting_bytes = target.read_bytes()
    args = quality_reports.parse_args(
        [
            "--repo-root",
            str(tmp_path),
            "npm-dependencies",
            *audit,
            "--apply-checklist-decision",
            "owner-decision.json",
        ]
    )
    stdout = io.StringIO()
    if decision_kind == "ambiguous":
        with pytest.raises(quality_reports.FirstAdoptionQualityError, match="unique keys"):
            quality_reports.run_report(args, stdout=stdout)
        assert target.read_bytes() == starting_bytes
        return
    assert quality_reports.run_report(args, stdout=stdout) == int(decision_kind == "stale")
    result = stdout.getvalue()
    if decision_kind in ("declined", "deferred"):
        assert f"Checklist write {decision_kind} by the recorded owner." in result
        assert "Checklist attempt receipt" not in result
        assert target.read_bytes() == starting_bytes
        return

    receipt = json.loads(result.split("Checklist attempt receipt\n", maxsplit=1)[1])
    assert receipt["owner_decision"] == decision
    if decision_kind == "stale":
        assert receipt["attempt"]["writer_status"] == "not_authorized"
        assert receipt["readbacks"][0]["effect"] == "unknown"
        assert target.read_bytes() == starting_bytes
        return

    applied = target.read_bytes()
    saved_intent = result.split("Checklist write intent\n", maxsplit=1)[1].split(
        "\nChecklist attempt receipt\n", maxsplit=1
    )[0]
    intent = json.loads(saved_intent)
    assert intent["attempt"]["attempt_id"] == receipt["attempt"]["attempt_id"]
    assert intent["attempt"]["writer_status"] == "unknown"
    assert intent["attempt"]["writer_return"] is None
    assert intent["readbacks"] == []
    _write_text(tmp_path, "write-intent.json", saved_intent)
    assert receipt["attempt"]["writer_return"] == "replaced"
    assert receipt["readbacks"][0]["effect"] == "complete"
    assert hashlib.sha256(applied).hexdigest() == scope["expected_sha256"]
    saved_receipt = json.dumps(receipt)
    _write_text(tmp_path, "attempt-receipt.json", saved_receipt)
    monkeypatch.setattr(checklist, "_replace_checklist", _unexpected_checklist_write)
    interrupted = json.loads(
        _render_npm_dependency_evidence(
            tmp_path, "--reconcile-checklist-attempt", "write-intent.json"
        )
    )
    assert interrupted["attempt"] == intent["attempt"]
    assert interrupted["readbacks"][0]["effect"] == "complete"
    assert interrupted["readbacks"][0]["attempt_id"] == intent["attempt"]["attempt_id"]
    delayed = _render_npm_dependency_evidence(
        tmp_path, "--reconcile-checklist-attempt", "attempt-receipt.json"
    )
    updated = json.loads(delayed)
    assert updated["attempt"] == receipt["attempt"]
    assert updated["owner_decision"] == decision
    assert updated["readbacks"][0] == receipt["readbacks"][0]
    assert updated["readbacks"][1]["attempt_id"] == receipt["attempt"]["attempt_id"]
    assert updated["readbacks"][1]["effect"] == "complete"
    assert target.read_bytes() == applied
    assert (tmp_path / "attempt-receipt.json").read_text(encoding="utf-8") == saved_receipt

    for kind, message in (
        ("other decision", "apply to different changes"),
        ("incomplete readback", "complete checklist observation"),
        ("wrong observed effect", "observation and attempt disagree"),
        ("inconsistent writer result", "writer status and result disagree"),
    ):
        copied = json.loads(saved_receipt)
        if kind == "other decision":
            copied["owner_decision"]["scope"]["item_sha256"] = "0" * 64
        elif kind == "incomplete readback":
            copied["readbacks"][0].pop("observed_at")
        elif kind == "wrong observed effect":
            copied["readbacks"][0]["effect"] = "unchanged"
        else:
            copied["attempt"]["writer_return"] = None
        _write_text(tmp_path, "attempt-receipt.json", json.dumps(copied))
        with pytest.raises(quality_reports.FirstAdoptionQualityError, match=message):
            _render_npm_dependency_evidence(
                tmp_path, "--reconcile-checklist-attempt", "attempt-receipt.json"
            )
        assert target.read_bytes() == applied


def test_npm_checklist_reuses_preview_date_across_plan_and_approval(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A delayed owner can approve the same evidence-bound item on later UTC days."""

    class FixtureClock:
        now_on = datetime(2026, 12, 4, tzinfo=UTC)

        @classmethod
        def now(cls, _timezone: object) -> datetime:
            return cls.now_on

    monkeypatch.setattr(quality_reports, "datetime", FixtureClock)
    checklist = tmp_path / "_TODO-repo-init.md"
    initial = b"# Repository Initialization Checklist\n\n## Unresolved Settings\n"
    checklist.write_bytes(initial)
    _write_npm_evidence_fixture(
        tmp_path, state="captured", exit_status=0, report=_npm_audit_payload(None)
    )
    evidence = ["--audit-evidence", "npm-evidence.json"]
    preview = _render_npm_dependency_evidence(tmp_path, *evidence, "--checklist-preview")
    assert "Checklist lock inspection date 2026-12-04" in preview
    item_sha = re.search(r"Item SHA-256 `([0-9a-f]{64})`", preview)
    assert item_sha is not None

    FixtureClock.now_on = datetime(2026, 12, 5, tzinfo=UTC)
    plan = _render_npm_dependency_evidence(
        tmp_path,
        *evidence,
        "--plan-checklist-item",
        item_sha[1],
        "--lock-inspected-on",
        "2026-12-04",
    )
    scope = json.loads(plan.split("Checklist change scope\n", maxsplit=1)[1])
    assert scope["lock_inspected_on"] == "2026-12-04"
    decision = {
        "decision": "approved",
        "owner": "fixture-owner",
        "decided_on": "2026-12-06",
        "reference": "Fixture owner's exact scoped approval",
        "scope": scope,
    }
    _write_text(tmp_path, "owner-decision.json", json.dumps(decision))
    assert checklist.read_bytes() == initial
    FixtureClock.now_on = datetime(2026, 12, 6, tzinfo=UTC)
    written = _render_npm_dependency_evidence(
        tmp_path, *evidence, "--apply-checklist-decision", "owner-decision.json"
    )
    receipt = json.loads(written.split("Checklist attempt receipt\n", maxsplit=1)[1])
    assert receipt["readbacks"][0]["effect"] == "complete"
    assert b"Operator-recorded lock inspection date 2026-12-04" in checklist.read_bytes()


@pytest.mark.parametrize(
    ("checklist_state", "expected_count"),
    (
        ("coverage-only", 0),
        ("one-path", 1),
        ("all-paths", 2),
        ("previous-inspection", 2),
        ("deferred-state", 2),
        ("manual-review-state", 2),
        ("invalid-state", 1),
        ("duplicate-state", 1),
        ("duplicate-state-after-blank", 1),
        ("checked", 1),
        ("wrong-lock", 1),
        ("fenced", 0),
        ("fenced-comment-literal", 2),
        ("inline-comment-literal", 2),
        ("indented-comment-literal", 2),
        ("indented-code-before-section", 1),
        ("list-comment-before-section", 1),
        ("commented-fence", 2),
        ("indented-item-heading", 2),
        ("indented-document-heading", 1),
        ("setext-heading", 1),
    ),
)
def test_npm_checklist_reports_only_matching_actual_followups(
    tmp_path: Path, checklist_state: str, expected_count: int
) -> None:
    """Each actual visible unresolved row must match its evidence-bound path."""

    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    _write_npm_advisory_fixture(tmp_path)
    evidence_args = [
        "--audit-evidence",
        "npm-evidence.json",
        "--advisory-evidence",
        "advisory-evidence.json",
    ]
    preview = _render_npm_dependency_evidence(tmp_path, *evidence_args, "--checklist-preview")
    advisory, deprecation, coverage = re.findall(
        r"Item SHA-256 `[0-9a-f]{64}`\n(- \[ \] [^\n]+(?:\n  - [^\n]+)*)", preview
    )
    actual_rows = [advisory, deprecation]
    if checklist_state == "coverage-only":
        actual_rows = []
    elif checklist_state == "one-path":
        actual_rows = [advisory]
    elif checklist_state == "previous-inspection":
        actual_rows[1] = re.sub(
            r"Operator-recorded lock inspection date [0-9-]+",
            "Local lockfile inspected 2000-01-01",
            deprecation,
        )
    elif checklist_state == "deferred-state":
        actual_rows[1] = deprecation.replace("not yet asked", "asked and deferred")
    elif checklist_state == "manual-review-state":
        actual_rows[1] = deprecation.replace(
            "not yet asked", "unavailable through current safe tooling / manual review required"
        )
    elif checklist_state == "invalid-state":
        actual_rows[1] = deprecation.replace("not yet asked", "accepted")
    elif checklist_state in ("duplicate-state", "duplicate-state-after-blank"):
        if checklist_state == "duplicate-state-after-blank":
            actual_rows[1] += "\n"
        actual_rows[1] += "\n  - Owner follow-up state: `asked and deferred`."
    elif checklist_state == "checked":
        actual_rows[1] = deprecation.replace("- [ ] ", "- [x] ", 1)
    elif checklist_state == "wrong-lock":
        actual_rows[1] = re.sub(
            r"Lock SHA-256 `[0-9a-f]{64}`", f"Lock SHA-256 `{'0' * 64}`", deprecation
        )
    elif checklist_state == "fenced":
        actual_rows = ["```markdown\n" + "\n\n".join(actual_rows) + "\n```"]
    elif checklist_state == "fenced-comment-literal":
        actual_rows.insert(0, "```markdown\n<!--\n```")
    elif checklist_state == "inline-comment-literal":
        actual_rows.insert(0, "Use ``<!--`` to start an HTML comment.")
    elif checklist_state == "indented-comment-literal":
        actual_rows.insert(0, "    <!-- This is a literal code example.")
    elif checklist_state in ("indented-code-before-section", "list-comment-before-section"):
        outside_list = (
            "End of checklist follow-ups.\n\n" if checklist_state.startswith("indented") else ""
        )
        actual_rows[1] = (
            outside_list + "    <!-- This is an indented example.\n\n"
            "## Resolution Evidence\n\n"
            "Closing delimiters are written as -->.\n\n" + deprecation
        )
    elif checklist_state == "commented-fence":
        actual_rows.insert(0, "<!--\n```markdown\n-->")
    elif checklist_state == "indented-item-heading":
        actual_rows[1] = "   ## Resolution Evidence\n\n" + deprecation
    elif checklist_state == "indented-document-heading":
        actual_rows[1] = (
            "End of checklist follow-ups.\n\n   ## Resolution Evidence\n\n" + deprecation
        )
    elif checklist_state == "setext-heading":
        actual_rows[1] = "Resolution Evidence\n-------------------\n\n" + deprecation

    actual_rows.append(coverage)
    target = tmp_path / "_TODO-repo-init.md"
    checklist_bytes = (
        "# Repository Initialization Checklist\r\n\r\n## Unresolved Settings\r\n\r\n"
        + "\r\n\r\n".join(actual_rows)
        + "\r\n"
    ).encode()
    target.write_bytes(checklist_bytes)
    args = quality_reports.parse_args(
        ["--repo-root", str(tmp_path), "npm-dependencies", *evidence_args, "--verify-checklist"]
    )
    encoded = io.BytesIO()
    with io.TextIOWrapper(encoded, encoding="cp932", errors="strict") as output:
        assert quality_reports.run_report(args, stdout=output) == int(expected_count != 2)
        output.flush()
        report = encoded.getvalue().decode("cp932")
    assert report.count("  Recorded - ") == expected_count
    assert report.count("  Outstanding - ") == 2 - expected_count
    assert f"{expected_count} of 2 known paths recorded." in report
    assert "Audit unavailable. Coverage unknown." in report
    assert "Obtain a usable, dated npm audit capture" not in report
    assert target.read_bytes() == checklist_bytes


@pytest.mark.parametrize("compatible_parent_update", (False, True))
def test_npm_checklist_keeps_each_dependency_remedy_independent(
    tmp_path: Path, compatible_parent_update: bool
) -> None:
    """A direct-only refresh and override removal can leave nested paths open."""

    _write_text(
        tmp_path, ".template-sync/marker.yml", "template_sync:\n  included_modules: [markdown]\n"
    )
    cli_version = "0.24.2" if compatible_parent_update else "0.23.3"
    cli = "node_modules/markdownlint-cli2"
    dependencies = {"markdown-it": "15.0.3", "markdownlint-cli2": cli_version}
    toml_version = "1.9.1" if compatible_parent_update else "1.7.1"
    manifest = json.dumps({"devDependencies": dependencies}).encode()
    packages = {
        "": {"devDependencies": dependencies},
        "node_modules/markdown-it": {"version": "15.0.3"},
        cli: {
            "version": cli_version,
            "dependencies": {
                "markdown-it": "15.0.3" if compatible_parent_update else "15.0.1",
                "smol-toml": toml_version,
                "micromatch": "4.0.8",
                "fixture-math-tokenizer": "1.0.0",
            },
        },
        "node_modules/smol-toml": {"version": toml_version},
        "node_modules/micromatch": {"version": "4.0.8", "dependencies": {"braces": "3.0.3"}},
        "node_modules/braces": {"version": "3.0.3"},
        "node_modules/fixture-math-tokenizer": {
            "version": "1.0.0",
            "dependencies": {"katex": "0.16.27"},
        },
        "node_modules/katex": {"version": "0.16.27"},
    }
    if not compatible_parent_update:
        packages[f"{cli}/node_modules/markdown-it"] = {"version": "15.0.1"}
    lock = json.dumps({"lockfileVersion": 3, "packages": packages}).encode()
    _write_bytes(tmp_path, "package.json", manifest)
    _write_bytes(tmp_path, "package-lock.json", lock)

    # These are hypothetical observations from a fixture source with no live advisory claim.
    affected = [
        ("braces", "3.0.3", "node_modules/braces"),
        ("katex", "0.16.27", "node_modules/katex"),
    ]
    if not compatible_parent_update:
        affected += [
            ("markdown-it", "15.0.1", f"{cli}/node_modules/markdown-it"),
            ("smol-toml", "1.7.1", "node_modules/smol-toml"),
        ]
    observations = []
    for package, version, location in affected:
        observation = {
            "observed_date": "2026-12-04",
            "package": package,
            "version": version,
            "location": location,
            "severity": "moderate",
            "source_url": f"https://advisories.example.invalid/fixtures/{package}",
        }
        if package == "braces":
            observation["patched_version_listing"] = "none-listed"
        observations.append(observation)
    evidence = {
        "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
        "lock_sha256": hashlib.sha256(lock).hexdigest(),
        "observations": observations,
    }
    _write_text(tmp_path, "advisory-evidence.json", json.dumps(evidence))
    report = _render_npm_dependency_evidence(
        tmp_path, "--advisory-evidence", "advisory-evidence.json", "--checklist-preview"
    )
    preview = report.split("Proposed follow-ups", 1)[1]
    assert "- [ ] Review `markdown-it@15.0.3`" not in preview
    assert ("- [ ] Review `markdown-it@15.0.1`" in preview) == (not compatible_parent_update)
    assert ("- [ ] Review `smol-toml@1.7.1`" in preview) == (not compatible_parent_update)
    assert "- [ ] Review `braces@3.0.3`" in preview
    assert "via `markdownlint-cli2 > micromatch > braces`" in preview
    assert (
        "Check fixed script patterns, configuration and command-line inputs separately." in preview
    )
    assert ("this nested parser copy" in preview) == (not compatible_parent_update)
    assert ("the resulting locked version" in preview) == (not compatible_parent_update)
    assert "The recorded advisory lists no patched version." in preview
    assert "- [ ] Review `katex@0.16.27`" in preview
    assert "via `markdownlint-cli2 > fixture-math-tokenizer > katex`" in preview
    assert "Distinguish tokenization from actual rendering" in preview
    assert "including non-web effects" in preview
    assert "Confirm web-specific prerequisites separately." in preview
    assert "separate maintainer authorization for an out-of-range override" in preview
    assert preview.count("Owner disposition pending.") == len(affected)
    assert "Audit coverage remains unknown." in preview


@pytest.mark.parametrize("stage", ["resolution", "parent", "leaf", "open"])
@pytest.mark.parametrize("kind", ["permission", "value", "long", "invalid-name", "unrelated"])
def test_npm_maintenance_path_failures_keep_their_actual_cause(
    tmp_path: Path, monkeypatch: Any, stage: str, kind: str
) -> None:
    """Each narrowed path call distinguishes bad names from access failures."""
    parent = tmp_path / "nested"
    parent.mkdir()
    target = parent / "notes.json"
    target.write_bytes(b"{}")
    private = str(tmp_path / "private-name")
    failures: dict[str, Exception] = {
        "permission": PermissionError(errno.EACCES, "Permission denied", private),
        "value": ValueError(private),
        "long": OSError(errno.ENAMETOOLONG, "File name too long", private),
        "invalid-name": OSError(errno.EINVAL, "Invalid argument", private),
        "unrelated": OSError(errno.EINVAL, "Invalid argument", private),
    }
    monkeypatch.setattr(failures["invalid-name"], "winerror", 123, raising=False)
    failure = failures[kind]

    def resolve(*args: Any) -> Path:
        if stage == "resolution":
            raise failure
        return target

    monkeypatch.setattr(quality_reports, "resolve_repo_path", resolve)
    if stage != "resolution":
        method = {"parent": "stat", "leaf": "lstat", "open": "open"}[stage]
        original = getattr(Path, method)
        selected = parent if stage == "parent" else target

        def fail_selected(path: Path, *args: Any, **kwargs: Any) -> Any:
            if path == selected:
                raise failure
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, method, fail_selected)
    with pytest.raises(quality_reports.FirstAdoptionQualityError) as caught:
        quality_reports.read_npm_maintenance_json(tmp_path, "nested/notes.json")
    message = str(caught.value)
    assert type(failure).__name__ in message
    assert private not in message and "decoded" not in message
    assert ("No entry" in message) == (kind in {"value", "long", "invalid-name"})
    assert caught.value.__cause__ is failure


@pytest.mark.parametrize("platform", ["win32", "linux"])
@pytest.mark.parametrize("probe", ["invalid-name", "value", "missing", "permission", "other", "ok"])
def test_npm_maintenance_ambiguous_open_needs_corresponding_status(
    tmp_path: Path, monkeypatch: Any, probe: str, platform: str
) -> None:
    """Only identified path text corroborates an otherwise ambiguous open error."""
    target = tmp_path / "notes.json"
    target.write_bytes(b"{}")
    original_status = Path.lstat
    original_open = Path.open
    open_error = OSError(errno.EINVAL, "Invalid argument", str(target))
    opened = False
    observed: list[Path] = []
    probe_errors: dict[str, Exception] = {
        "invalid-name": OSError(errno.EINVAL, "Invalid name", str(target)),
        "value": ValueError(str(target)),
        "missing": FileNotFoundError(errno.ENOENT, "No such file", str(target)),
        "permission": PermissionError(errno.EACCES, "Permission denied", str(target)),
        "other": OSError(errno.EIO, "I/O error", str(target)),
    }
    monkeypatch.setattr(probe_errors["invalid-name"], "winerror", 123, raising=False)

    def status(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == target and opened:
            observed.append(path)
            if probe != "ok":
                raise probe_errors[probe]
        return original_status(path, *args, **kwargs)

    def open_file(path: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal opened
        if path == target:
            opened = True
            raise open_error
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(quality_reports, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(Path, "lstat", status)
    monkeypatch.setattr(Path, "open", open_file)
    with pytest.raises(quality_reports.FirstAdoptionQualityError) as caught:
        quality_reports.read_npm_maintenance_json(tmp_path, "notes.json")
    message = str(caught.value)
    assert observed == ([target] if platform == "win32" else [])
    assert caught.value.__cause__ is open_error
    assert "OSError: Invalid argument" in message and str(tmp_path) not in message
    assert ("No entry" in message) == (platform == "win32" and probe in {"invalid-name", "value"})
    if platform == "win32" and probe != "ok":
        assert type(probe_errors[probe]).__name__ in message


@pytest.mark.parametrize("path_text", ["missing.json", "bad\x00name.json", "x" * 300 + ".json"])
def test_npm_maintenance_native_missing_and_invalid_names(tmp_path: Path, path_text: str) -> None:
    """Actual supplied-name failures remain safe no-entry observations."""
    with pytest.raises(quality_reports.FirstAdoptionQualityError) as caught:
        quality_reports.read_npm_maintenance_json(tmp_path, path_text)
    assert "No entry" in str(caught.value)
    assert str(tmp_path) not in str(caught.value)


def test_npm_maintenance_parent_kind_and_root_are_not_missing(tmp_path: Path) -> None:
    """A directory leaf and a file parent remain wrong-kind failures."""
    (tmp_path / "parent").write_bytes(b"ordinary file")
    for path in ("", ".", "parent/notes.json"):
        with pytest.raises(quality_reports.FirstAdoptionQualityError) as caught:
            quality_reports.read_npm_maintenance_json(tmp_path, path)
        assert "No entry" not in str(caught.value)
        assert "directory" in str(caught.value).lower() or "regular file" in str(caught.value)


@pytest.mark.parametrize(
    "content",
    [b"\xff", b"{", b'{"x":1,"x":2}'],
)
def test_npm_maintenance_content_errors_are_not_path_failures(
    tmp_path: Path, content: bytes
) -> None:
    """Malformed content has its own boundary, including numeric/nesting limits."""
    (tmp_path / "notes.json").write_bytes(content)
    with pytest.raises(quality_reports.FirstAdoptionQualityError) as caught:
        quality_reports.read_npm_maintenance_json(tmp_path, "notes.json")
    assert "valid UTF-8 JSON object" in str(caught.value)
    assert "No entry" not in str(caught.value)


@pytest.mark.parametrize("error_type", [ValueError, RecursionError])
def test_npm_maintenance_parser_limits_have_content_outcomes(
    tmp_path: Path, monkeypatch: Any, error_type: Any
) -> None:
    """Parser limits remain content failures regardless of interpreter settings."""
    (tmp_path / "notes.json").write_bytes(b"{}")
    helper = importlib.import_module("template_sync_materialization_helpers")
    failure = error_type("private parser detail")

    def limited(*args: Any, **kwargs: Any) -> Any:
        raise failure

    monkeypatch.setattr(helper, "parse_json_mapping", limited)
    with pytest.raises(quality_reports.FirstAdoptionQualityError) as caught:
        quality_reports.read_npm_maintenance_json(tmp_path, "notes.json")
    assert "valid UTF-8 JSON object" in str(caught.value)
    assert "private parser detail" not in str(caught.value)
    assert caught.value.__cause__ is failure


def test_npm_maintenance_stream_value_error_keeps_programming_failure(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """ValueError from an opened stream is not a pathname failure."""
    target = tmp_path / "notes.json"
    target.write_bytes(b"{}")
    failure = ValueError("closed-stream programming error")
    original = Path.open

    class BrokenReader:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def read(self, size: int) -> bytes:
            raise failure

    def opened(path: Path, *args: Any, **kwargs: Any) -> Any:
        return BrokenReader() if path == target else original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    with pytest.raises(ValueError) as caught:
        quality_reports.read_npm_maintenance_json(tmp_path, "notes.json")
    assert caught.value is failure


def test_npm_maintenance_contained_parent_alias_and_leaf_policy(tmp_path: Path) -> None:
    """Admitted parent aliases work while final links and static escapes refuse."""
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "actual"
    source.mkdir()
    (source / "notes.json").write_bytes(b"{}")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.json").write_bytes(b"{}")
    try:
        (repo / "alias").symlink_to(source, target_is_directory=True)
        (repo / "leaf.json").symlink_to(source / "notes.json")
        (repo / "escape").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Native symlink creation is unavailable for this fixture.")
    assert quality_reports.read_npm_maintenance_json(repo, "alias/notes.json") == {}
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="regular file"):
        quality_reports.read_npm_maintenance_json(repo, "leaf.json")
    with pytest.raises(quality_reports.FirstAdoptionQualityError, match="inside the repository"):
        quality_reports.read_npm_maintenance_json(repo, "escape/notes.json")


def test_npm_maintenance_bom_and_read_capacity(tmp_path: Path, monkeypatch: Any) -> None:
    """The actual reader requests a bounded byte count before rejecting oversize."""
    target = tmp_path / "notes.json"
    target.write_bytes(b"\xef\xbb\xbf{}")
    assert quality_reports.read_npm_maintenance_json(tmp_path, "notes.json") == {}
    exact_limit = b"{}" + b" " * (1048576 - 2)
    target.write_bytes(exact_limit)
    assert quality_reports.read_npm_maintenance_json(tmp_path, "notes.json") == {}
    target.write_bytes(exact_limit + b" ")
    original = Path.open
    requests: list[int] = []

    class ObservedReader:
        def __init__(self, stream: Any) -> None:
            self.stream = stream

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: object) -> None:
            self.stream.close()

        def read(self, size: int = -1) -> bytes:
            requests.append(size)
            assert 0 < size <= quality_reports.NPM_MAINTENANCE_MAX_BYTES + 1
            content: bytes = self.stream.read(size)
            return content

    def opened(path: Path, *args: Any, **kwargs: Any) -> Any:
        stream = original(path, *args, **kwargs)
        return ObservedReader(stream) if path == target else stream

    monkeypatch.setattr(Path, "open", opened)
    with pytest.raises(
        quality_reports.FirstAdoptionQualityError,
        match="npm maintenance evidence file exceeds the size limit of 1048576 bytes",
    ):
        quality_reports.read_npm_maintenance_json(tmp_path, "notes.json")
    assert requests == [quality_reports.NPM_MAINTENANCE_MAX_BYTES + 1]


def test_installed_npm_maintenance_notes_are_ignored_when_markdown_is_omitted(
    tmp_path: Path,
) -> None:
    """The same notes file matches in the retained profile and has no effect after omission."""
    script = _copy_installed_quality_report(tmp_path)
    for helper in (
        "first_adoption_checklist.py",
        "first_adoption_npm_evidence.py",
        "first_adoption_state.py",
    ):
        shutil.copyfile(SCRIPT_DIR / helper, script.parent / helper)
    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    _write_text(tmp_path, "_TODO-repo-init.md", "# Retain this checklist\n")

    def installed(*options: str) -> str:
        result = run_test_command(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(script),
                "npm-dependencies",
                "--lock-inspected-on",
                "2026-12-04",
                *options,
            ],
            cwd=tmp_path,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    preview = installed("--checklist-preview")
    evidence, note = _npm_maintenance_fixture(tmp_path, preview)
    digest = note["item_sha256"]
    assert isinstance(digest, str)
    _write_text(tmp_path, "maintenance.json", json.dumps(evidence))
    options = ("--checklist-preview", "--maintenance-evidence", "maintenance.json")
    retained = installed(*options)
    assert "Maintenance observations matched 1 of 1 known checklist items." in retained
    assert "Fixture scope includes the ordinary // marker." in _npm_item_guidance(retained, digest)

    _write_text(tmp_path, ".template-sync/marker.yml", "template_sync:\n  included_modules: []\n")
    before = {
        candidate_path.relative_to(tmp_path): candidate_path.read_bytes()
        for candidate_path in tmp_path.rglob("*")
        if candidate_path.is_file()
    }
    omitted = installed(*options)
    assert "Nonapplicable. The profile omits the Markdown npm tools." in omitted
    assert "Maintenance observations" not in omitted
    assert "Operator-supplied observation" not in omitted
    assert "Read-only maintenance guidance" not in omitted
    assert "- [ ] " not in omitted
    assert {
        candidate_path.relative_to(tmp_path): candidate_path.read_bytes()
        for candidate_path in tmp_path.rglob("*")
        if candidate_path.is_file()
    } == before


def test_npm_maintenance_help_documents_enforced_bounds(capsys: CaptureFixture[str]) -> None:
    """The advertised note and text limits agree with parser boundary outcomes."""
    with pytest.raises(SystemExit) as help_exit:
        quality_reports.parse_args(["npm-dependencies", "--help"])
    assert help_exit.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    for expected in (
        "1048576 bytes per file",
        "512 notes",
        "version at most 256 characters",
        "location at most 4096 characters",
        "chain 1-128 package names",
        "source_url at most 2048 characters",
        "observation 1-1000 printable characters",
        "without outer whitespace",
        "Observation dates must not be in the future",
    ):
        assert expected in help_text

    npm = importlib.import_module("first_adoption_npm_evidence")
    today = datetime(2026, 12, 4, tzinfo=UTC).date()
    source_url = "https://maintenance.example.invalid/"
    note: dict[str, object] = {
        "package": "glob",
        "version": "10.5.0",
        "location": "node_modules/glob",
        "chain": ["glob"],
        "item_sha256": "0" * 64,
        "observed_date": "2026-12-04",
        "source_url": source_url,
        "observation": "Recorded.",
    }
    payload: dict[str, object] = {
        "manifest_sha256": "1" * 64,
        "lock_sha256": "2" * 64,
    }

    long_location = ("node_modules/" + "x" * 190 + "/") * 19 + "node_modules/" + "x" * 207
    assert len(long_location) == 4096
    boundaries: tuple[tuple[str, object, object], ...] = (
        ("version", "1.0.0-" + "x" * 250, "1.0.0-" + "x" * 251),
        ("location", long_location, long_location + "x"),
        ("chain", ["glob"] * 128, ["glob"] * 129),
        ("chain", ["glob"], []),
        (
            "source_url",
            source_url + "x" * (2048 - len(source_url)),
            source_url + "x" * (2049 - len(source_url)),
        ),
        ("observation", "é" * 1000, "é" * 1001),
        ("observation", "x", ""),
        ("observation", "x", " x"),
        ("observation", "x", "x "),
        ("observation", "x", "x\nx"),
        ("observed_date", "2026-12-04", "2026-12-05"),
    )
    for field, accepted, refused in boundaries:
        valid = {**payload, "notes": [{**note, field: accepted}]}
        invalid = {**payload, "notes": [{**note, field: refused}]}
        assert npm.parse_npm_maintenance_evidence(valid, today=today) is not None, field
        assert npm.parse_npm_maintenance_evidence(invalid, today=today) is None, field

    notes = [
        {
            **note,
            "location": f"node_modules/glob-{note_index}",
            "item_sha256": f"{note_index:064x}",
        }
        for note_index in range(513)
    ]
    assert npm.parse_npm_maintenance_evidence({**payload, "notes": []}, today=today) is not None
    at_limit = {**payload, "notes": notes[:512]}
    assert npm.parse_npm_maintenance_evidence(at_limit, today=today) is not None
    assert npm.parse_npm_maintenance_evidence({**payload, "notes": notes}, today=today) is None


@pytest.mark.parametrize(
    ("states", "expected_count"),
    (
        ((), 0),
        ((None,), 0),
        (("listed",), 0),
        (("none-listed",), 1),
        (("listed", "none-listed"), 1),
        (("none-listed", "none-listed"), 2),
    ),
)
def test_npm_no_patch_guidance_aggregates_recorded_advisories(
    tmp_path: Path, states: tuple[str | None, ...], expected_count: int
) -> None:
    """Separate advisory lines and the aggregate guidance belong to their own item."""
    _write_npm_evidence_fixture(tmp_path, state="unavailable", exit_status=None, report=None)
    direct: dict[str, object] = {
        "package": "glob",
        "version": "13.0.6",
        "location": "node_modules/glob",
        "severity": "low",
        "observed_date": "2026-12-03",
        "advisory_id": "CVE-2026-1000",
        "source_url": "https://advisories.example.invalid/direct",
        "patched_version_listing": "listed",
    }
    observations: list[dict[str, object]] = [direct]
    for observation_index, state in enumerate(states):
        observation: dict[str, object] = {
            "package": "glob",
            "version": "10.5.0",
            "location": "node_modules/example-cli/node_modules/glob",
            "severity": "low",
            "observed_date": "2026-12-03",
            "advisory_id": f"CVE-2026-{2000 + observation_index}",
            "source_url": "https://advisories.example.invalid/nested",
        }
        if state is not None:
            observation["patched_version_listing"] = state
        observations.append(observation)
    manifest_identity = hashlib.sha256((tmp_path / "package.json").read_bytes()).hexdigest()
    lock_identity = hashlib.sha256((tmp_path / "package-lock.json").read_bytes()).hexdigest()
    _write_text(
        tmp_path,
        "advisory-evidence.json",
        json.dumps(
            {
                "manifest_sha256": manifest_identity,
                "lock_sha256": lock_identity,
                "observations": observations,
            }
        ),
    )
    preview = _render_npm_dependency_evidence(
        tmp_path, "--checklist-preview", "--advisory-evidence", "advisory-evidence.json"
    )
    nested_item = re.search(
        r"Item SHA-256 `([0-9a-f]{64})`\n"
        r"(- \[ \] Review `glob@10.5.0` at `node_modules/example-cli/node_modules/glob`"
        r"[^\n]+(?:\n  - [^\n]+)*)",
        preview,
    )
    direct_item = re.search(
        r"Item SHA-256 `([0-9a-f]{64})`\n"
        r"(- \[ \] Review `glob@13.0.6` at `node_modules/glob`[^\n]+(?:\n  - [^\n]+)*)",
        preview,
    )
    assert nested_item is not None and direct_item is not None
    detail = "The recorded advisory lists no patched version."
    summary = "At least one recorded advisory lists no patched version."
    assert nested_item[2].count(detail) == expected_count
    assert detail not in direct_item[2]
    assert (summary in _npm_item_guidance(preview, nested_item[1])) is (expected_count > 0)
    assert summary not in _npm_item_guidance(preview, direct_item[1])
