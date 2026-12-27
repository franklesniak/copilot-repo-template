"""Run explicit marker or standalone static instruction enforcement.

Standalone declarations report local exceptions; they do not establish that
their author obtained repository-owner authorization.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any


def _dependency_install_command(requirement: str) -> str:
    """Render recovery text for the invoking Python and named shell; do not run it."""
    arguments = ["-m", "pip", "install", "--upgrade", requirement]

    def quote_powershell(part: str) -> str:
        """Preserve printable ASCII or construct exact UTF-16 units in one line."""
        pieces: list[str] = []
        needs_expression = False
        for character in part:
            if not character.isascii() or not character.isprintable():
                needs_expression = True
                units = character.encode("utf-16-le", errors="surrogatepass")
                for offset in range(0, len(units), 2):
                    value = int.from_bytes(units[offset : offset + 2], "little")
                    pieces.append(f"' + [char]{value} + '")
            else:
                pieces.append("''" if character == "'" else character)
        token = "'" + "".join(pieces) + "'"
        return f"({token})" if needs_expression else token

    if not sys.executable:
        if sys.platform == "win32":
            shell = "PowerShell"
            suffix = " ".join(quote_powershell(part) for part in arguments)
        else:
            shell = "POSIX shell"
            suffix = shlex.join(arguments)
        return (
            f"this environment's Python. Python did not report its executable path "
            f"(sys.executable is unavailable). Select its verified absolute Python path. "
            f"Use that path to relaunch validation and obtain a complete shell command. "
            f"Alternatively, pass these {shell} arguments to it: {suffix}"
        )
    if sys.platform == "win32":
        executable = quote_powershell(sys.executable)
        if any(character in "*?[]`" for character in sys.executable):
            native_arguments = quote_powershell(subprocess.list2cmdline(arguments))
            return (
                (
                    "PowerShell (FullLanguage): & { param($process) try { "
                    "$process.WaitForExit(); $global:LASTEXITCODE = $process.ExitCode; "
                    "if ($process.ExitCode -ne 0) { throw 'Python dependency installation failed.' } "
                    "} finally { $process.Dispose() } } "
                    "([System.Diagnostics.Process]::Start([System.Diagnostics.ProcessStartInfo]@{"
                )
                + f"FileName={executable}; Arguments={native_arguments}; UseShellExecute=$false}}))"
            )
        return "PowerShell: & " + " ".join(
            [executable, *(quote_powershell(part) for part in arguments)]
        )
    if any(not character.isascii() or not character.isprintable() for character in sys.executable):
        encoded = "".join(f"\\0{byte:03o}" for byte in os.fsencode(sys.executable))
        # The sentinel preserves trailing newlines; subshell positionals do not alter the caller.
        return (
            f"POSIX shell: ( set -- \"$(printf '%b_' '{encoded}')\"; "
            f'"${{1%_}}" {shlex.join(arguments)} )'
        )
    return "POSIX shell: " + shlex.join([sys.executable, *arguments])


try:
    import yaml  # type: ignore[import-untyped]  # noqa: F401
except ImportError as error:
    if __name__ != "__main__":
        raise
    if not isinstance(error, ModuleNotFoundError) or error.name != "yaml":
        error.add_note(
            "validate_instruction_profile.py could not load required PyYAML==6.0.3 (import yaml)."
        )
        raise
    print(
        f"ERROR: validate_instruction_profile.py requires PyYAML (import yaml). "
        f"If this interpreter is externally managed, create a virtual environment and use "
        f"that environment's Python for both installation and this command. "
        f"Install or upgrade with {_dependency_install_command('PyYAML==6.0.3')}",
        file=sys.stderr,
    )
    raise SystemExit(1) from error

import instruction_contract_core as core  # noqa: E402
import instruction_contract_support as support  # noqa: E402

PROFILE_PATH = core.INSTRUCTION_PROFILE_PATH
PROFILE_SCHEMA = core.INSTRUCTION_PROFILE_SCHEMA
CATALOG_PATH = ".github/instruction-contracts.yml"
CATALOG_SCHEMA = "schemas/instruction-contracts.schema.json"


file_digest = core.file_digest


def validate_selection(modules: set[str]) -> None:
    """Reject enforcement without instructions or any selected execution route."""
    if "instruction-enforcement" not in modules or "agent-instructions" not in modules:
        raise core.InstructionContractValidationError(
            "Standalone enforcement requires agent-instructions and instruction-enforcement."
        )
    if not modules.intersection({"baseline", "github-actions", "azure-pipelines"}):
        raise core.InstructionContractValidationError(
            "Select baseline or a host CI route, or choose policy-only instructions."
        )
    if "template-sync-support" in modules:
        raise core.InstructionContractValidationError(
            "Conflicting modes: standalone modules cannot retain template-sync-support."
        )


def validate_standalone(root: Path, profile: dict[str, Any]) -> core.InstructionContractReport:
    """Apply exact path, failure anchor and content-bound local declarations."""
    core.refuse_misspelled_inputs(root, (CATALOG_PATH, CATALOG_SCHEMA))
    modules = set(profile["modules"])
    validate_selection(modules)
    schema = support.load_json_mapping(
        support.resolve_repo_path(root, PROFILE_SCHEMA),
        root,
        maximum_bytes=core.MAXIMUM_INPUT_BYTES,
    )
    known_modules = set(schema["$defs"]["moduleName"]["enum"])
    catalog = core.load_schema_validated_yaml(
        support.resolve_repo_path(root, CATALOG_PATH),
        support.resolve_repo_path(root, CATALOG_SCHEMA),
        root,
    )
    contracts = core.parse_contracts(catalog, known_modules)
    exceptions = profile["exceptions"]
    claude_digests: dict[str, str | None] = dict.fromkeys(item["path"] for item in exceptions)
    report = core.validate_contracts(
        observed_claude_digests=claude_digests if exceptions else None,
        mode="standalone",
        repo_root=root,
        contracts=contracts,
        included_modules=modules,
        required_phrase_mode=core.parse_required_phrase_mode(
            profile.get("required_phrase_mode", "structural")
        ),
        protected_guide_section_obligations=core.parse_protected_guide_section_obligations(
            catalog, known_modules
        ),
        protected_guide_reference_obligations=core.parse_protected_guide_reference_obligations(
            catalog, known_modules
        ),
    )
    failures = {(item.path, item.anchor) for item in report.missing_anchors}
    failures.update((item.path, "file:absent") for item in report.missing_files)
    failures.update(
        (item.path, f"stale:{item.contract_key}:{item.anchor_type}:{item.anchor}")
        for item in report.stale_protected_guide_sections
    )
    applied: set[tuple[str, str]] = set()
    failures.update(
        (item.path, f"reference:{item.contract_key}:{item.reference_kind}:{item.target}")
        for item in report.stale_protected_guide_references
    )
    declaration_error: Exception | None = None
    try:
        for declaration in exceptions:
            path, directory = support.normalize_repository_path(
                declaration["path"], "exception.path"
            )
            if directory:
                raise core.InstructionContractValidationError(
                    "Exception path must identify one file."
                )
            key = (path, declaration["anchor"])
            if key in applied:
                raise core.InstructionContractValidationError(f"Duplicate exception: {key}")
            if key not in failures or declaration["content_sha256"] != (
                claude_digests.get(path) or file_digest(root, path)
            ):
                if key not in failures and report.rendered_phrase_diagnostics:
                    raise core.InstructionContractValidationError(
                        f"Could not verify that the exception matches a current failure and exact content: {key}"
                    )
                raise core.InstructionContractValidationError(
                    f"Exception does not match a current failure and exact content: {key}"
                )
            applied.add(key)
            print(f"Applied local exception: {path}: {declaration['anchor']}")
            print(f"  reason: {declaration['reason']}")
            print(f"  declaration: {declaration['authorization_basis']}")
    except (
        core.InstructionContractValidationError,
        support.TemplateSyncMaterializationError,
        OSError,
    ) as error:
        if not report.rendered_phrase_diagnostics:
            raise
        # Keep independent findings visible when the renderer could not finish.
        declaration_error = error
    if applied:
        print(
            "Local declarations are auditable data, not independent proof of owner authorization."
        )
    report = replace(
        report,
        missing_anchors=tuple(
            item for item in report.missing_anchors if (item.path, item.anchor) not in applied
        ),
        missing_files=tuple(
            item for item in report.missing_files if (item.path, "file:absent") not in applied
        ),
        stale_protected_guide_sections=tuple(
            item
            for item in report.stale_protected_guide_sections
            if (item.path, f"stale:{item.contract_key}:{item.anchor_type}:{item.anchor}")
            not in applied
        ),
        stale_protected_guide_references=tuple(
            item
            for item in report.stale_protected_guide_references
            if (item.path, f"reference:{item.contract_key}:{item.reference_kind}:{item.target}")
            not in applied
        ),
    )

    if declaration_error is not None:
        core.print_report(report)
        raise declaration_error
    return report


def main(argv: list[str] | None = None) -> int:
    """Validate explicit applicability and preserve native validator failures."""
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
        parser.add_argument(
            "--print-required-phrase-mode",
            action="store_true",
            help="Print the validated profile's selection without evaluating contracts",
        )
        args = parser.parse_args(argv)
        root = Path(args.repo_root).resolve()
        profile = core.load_instruction_profile(root)
        # Presence is a conflict check only: standalone never reads, imports or
        # requires any sync-owned file, and works when the directory is absent.
        if profile["mode"] == "standalone":
            marker_path = ".template-sync/marker.yml"
            core.refuse_misspelled_inputs(root, (marker_path,))
            if (root / marker_path).exists():
                raise core.InstructionContractValidationError(
                    "Conflicting modes: remove the reviewed marker during standalone migration."
                )
        if args.print_required_phrase_mode:
            print(
                core.parse_required_phrase_mode(profile.get("required_phrase_mode", "structural"))
            )
            return 0
        if profile["mode"] == "marker":
            # Only the explicitly selected adapter uses sync-owned inputs.
            adapter_path = ".template-sync/scripts/validate_instruction_contracts.py"
            core.refuse_misspelled_inputs(root, (adapter_path,))
            adapter = support.resolve_repo_path(root, adapter_path)
            mode = profile["context"]
            command = [sys.executable, str(adapter), "--repo-root", str(root), "--mode", mode]
            if mode == "downstream":
                command.append("--require-marker")
            return subprocess.run(command, check=False).returncode
        report = validate_standalone(root, profile)
        core.print_report(report)
        return int(report.has_failures)
    except (
        core.InstructionContractValidationError,
        support.TemplateSyncMaterializationError,
    ) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"ERROR: {support.os_error_summary(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
