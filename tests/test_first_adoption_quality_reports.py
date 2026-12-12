"""Exercise first-adoption quality-debt report helpers."""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

from tests._pytest_compat import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "first_adoption_quality_reports.py"
SCRIPT_DIR = SCRIPT_PATH.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

quality_reports = cast(Any, importlib.import_module("first_adoption_quality_reports"))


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
    tmp_path: Path,
) -> None:
    """PowerShell report discovery uses the same analyzer input suffix family."""
    _init_repo(tmp_path)
    _write_text(tmp_path, ".github/linting/PSScriptAnalyzerSettings.psd1")
    _write_text(tmp_path, "src/Script.PS1")
    _write_text(tmp_path, "src/Module.PSM1")
    _write_text(tmp_path, "src/Data.PSD1")
    _write_text(tmp_path, "src/readme.txt")

    candidates = quality_reports.collect_powershell_candidate_paths(tmp_path)

    assert set(candidates) == {
        ".github/linting/PSScriptAnalyzerSettings.psd1",
        "src/Script.PS1",
        "src/Module.PSM1",
        "src/Data.PSD1",
    }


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


def _copy_installed_host_report(root: Path) -> Path:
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
    script = _copy_installed_host_report(tmp_path / "installed")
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
    script = _copy_installed_host_report(tmp_path / "installed")
    source = script.read_text(encoding="utf-8")
    translation = "raise FirstAdoptionQualityError(str(error)) from error"
    assert source.count(translation) == 1
    script.write_text(
        source.replace(
            translation,
            'raise FirstAdoptionQualityError(f"{MARKER_PATH} is not valid YAML: {error}") from error',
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
    script = _copy_installed_host_report(installed)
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
    assert "Observed Git storage blob: 534762988c0634d34c01059c9acb310e14c24371" in unverified
    assert "Verified unchanged retention" not in unverified
    assert (tmp_path / record).read_bytes() == changed_origin
    assert _run_git(tmp_path, "rev-parse", "HEAD") == head

    missing_blob = origins.replace(
        b"- **Imported consumer Git blob:** `534762988c0634d34c01059c9acb310e14c24371`.\n",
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
    assert "Observed Git storage blob: 534762988c0634d34c01059c9acb310e14c24371" in (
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
    assert "Observed Git storage blob: 534762988c0634d34c01059c9acb310e14c24371" in without_origin
    assert "Verified unchanged retention" not in without_origin


VENDORED_GUIDE_PATH = ".github/instructions/powershell.instructions.md"
VENDORED_ORIGIN_PATH = "docs/upstream-style-guides.md"
VENDORED_IMPORT = "534762988c0634d34c01059c9acb310e14c24371"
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
    derivative = source.replace(b"2.23.20260726.0", b"2.23.20261129.0", 1).replace(
        b"- **Last Updated:** 2026-07-26", b"- **Last Updated:** 2026-11-29", 1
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
    fresh_source = source.replace(b"2.23.20260726.0", b"2.24.20261127.0", 1).replace(
        b"2026-07-26", b"2026-11-27", 1
    )
    _write_bytes(upstream, upstream_path, fresh_source)
    _run_git(upstream, "add", "--", ".")
    _run_git(upstream, "-c", "commit.gpgsign=false", "commit", "-m", "Reviewed refresh")
    new_commit = _run_git(upstream, "rev-parse", "HEAD")
    fresh_blob = _vendored_blob(fresh_source)
    new_origin = (
        origin.replace(b"986a78cfad02abe9698ee258735d8451abeb9249", new_commit.encode())
        .replace(VENDORED_IMPORT.encode(), fresh_blob.encode(), 1)
        .replace(b"2.23.20260726.0", b"2.24.20261127.0", 1)
        .replace(b"2026-07-26", b"2026-11-27", 1)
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
        "imported_version": "2.24.20261127.0",
        "imported_date": "2026-11-27",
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
    original_revision = b"986a78cfad02abe9698ee258735d8451abeb9249"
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
        imported = initial.replace(b"2.23.20260726.0", version.encode(), 1).replace(
            b"2026-07-26", date.encode(), 1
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
            .replace(b"2.23.20260726.0", version.encode(), 1)
            .replace(b"2026-07-26", date.encode(), 1)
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
        "2.24.20261127.0", "2026-11-27", VENDORED_IMPORT, before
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
        "2.25.20261128.0", "2026-11-28", first_import, first_result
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
