"""Repo-local Terraform pre-commit hook entrypoints.

The hooks in this module intentionally avoid shell scripts so that native
Windows / PowerShell, WSL/Linux, and macOS execute the same Python code path.

Callers can pass root explicitly or use None for call-time repository resolution;
an import-time REPO_ROOT value is no longer exposed. Discovery APIs report missing
or incomplete roots through DiscoveryError. The CLI translates documented hook
errors to exit 1; injected callback exceptions retain their existing contract.
Explicit roots are trusted capabilities: callers must independently allowlist
externally supplied roots before calling. The CLI derives its trusted root from
this installed script rather than the current working directory.
"""

from __future__ import annotations

import argparse
import errno
import logging
import os
import platform
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from unicodedata import normalize

TERRAFORM_INSTALL_URL = "https://developer.hashicorp.com/terraform/install"
TFLINT_INSTALL_URL = "https://github.com/terraform-linters/tflint#installation"
TFLINT_CONFIG_REFERENCE_URL = (
    "https://github.com/terraform-linters/tflint/blob/master/docs/user-guide/config.md"
)
TFLINT_CONFIG_FILENAME = ".tflint.hcl"
HOOK_HELP = """Repo-local Terraform pre-commit hook entrypoints.

The hooks run the same Python entrypoints on Windows, WSL/Linux, and macOS.
Each hook completes required input discovery before starting a validation tool.
A genuine empty input set skips successfully; partial discovery is never a skip.

Discovery or configuration failures print a safe operation, relative path and
actual cause, then exit 1 without starting Terraform or TFLint. Check the named
path, its permissions and link target. A path classified as having no entry can
also contain invalid or unrepresentable path text. Check the checkout location
when inferred from this script, or correct the explicitly passed API path.
If a resolved path repeats an ancestor, repair that cycle. Ordinary supported
in-repository aliases keep their lexical paths and are inspected independently.

Use the exact filename .tflint.hcl, including its spelling and case.
For a missing .tflint.hcl, restore it or remove the optional TFLint hook. Replace
a wrong-kind configuration entry with a regular file, or repair its link target.
A native execution call can fail after the tool has started. Check the cause,
installation, working directory, permissions and process state before retrying.
For a completed call, the nonzero exit status is preserved.
"""
SKIPPED_DIRECTORY_NAMES = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".terraform",
    "__pycache__",
    "node_modules",
}

ExecutableResolver = Callable[[str], str | None]
CommandRunner = Callable[[Sequence[str], Path], int]


class MissingExecutableError(RuntimeError):
    """Raised when a required Terraform validation executable is unavailable."""


class MissingConfigurationError(RuntimeError):
    """Raised when a required Terraform validation configuration file is missing."""


class InvalidConfigurationError(RuntimeError):
    """Raised when TFLint's exact config name is unconfirmed or its target is not a regular file."""


class DiscoveryError(RuntimeError):
    """Raised when required hook input discovery cannot complete."""


class ToolExecutionError(RuntimeError):
    """Raised when the native validation execution API reports an OS error."""


def resolve_executable(name: str) -> str:
    """Resolve an executable from PATH or raise an actionable error."""
    executable = shutil.which(name)
    if executable is None:
        raise MissingExecutableError(build_missing_executable_message(name))
    return executable


def require_executable(name: str, resolve: ExecutableResolver) -> str:
    """Resolve an executable through an injected resolver and normalize failures."""
    executable = resolve(name)
    if executable is None:
        raise MissingExecutableError(build_missing_executable_message(name))
    return executable


def build_missing_tflint_config_message(config_path: Path) -> str:
    """Build actionable guidance for a missing TFLint configuration file."""
    return "\n".join(
        [
            (
                f"Cannot inspect TFLint configuration {config_path.name!a}: "
                "FileNotFoundError (required file was not found at the repository root)."
            ),
            (
                f"Either restore `{TFLINT_CONFIG_FILENAME}` at the repository root, or remove the "
                "`terraform-tflint` hook from `.pre-commit-config.yaml` if TFLint is no longer needed."
            ),
            f"TFLint configuration reference: {TFLINT_CONFIG_REFERENCE_URL}",
        ]
    )


def build_missing_executable_message(name: str) -> str:
    """Build platform-appropriate installation guidance for a missing executable."""
    system = platform.system().lower()
    if name == "terraform":
        install_url = TERRAFORM_INSTALL_URL
        tool_label = "HashiCorp Terraform"
        windows = "Windows: install HashiCorp Terraform from the official download page, or run `choco install terraform` if your organization uses Chocolatey."
        macos = "macOS: run `brew tap hashicorp/tap` and `brew install hashicorp/tap/terraform`, or use the official download page."
        unix = "Linux/FreeBSD: use the HashiCorp package repository or the official binary download for your platform."
    elif name == "tflint":
        install_url = TFLINT_INSTALL_URL
        tool_label = "TFLint"
        windows = "Windows: install TFLint from its GitHub releases, or run `choco install tflint` if your organization uses Chocolatey."
        macos = "macOS: run `brew install tflint`, or use the GitHub releases page."
        unix = "Linux/FreeBSD: use the official install script or download a release binary from GitHub."
    else:
        install_url = ""
        tool_label = name
        windows = f"Windows: install `{name}` and restart PowerShell so PATH is refreshed."
        macos = f"macOS: install `{name}` and restart your terminal so PATH is refreshed."
        unix = f"Linux/FreeBSD: install `{name}` and restart your shell so PATH is refreshed."

    if system == "windows":
        platform_guidance = windows
    elif system == "darwin":
        platform_guidance = macos
    else:
        platform_guidance = unix

    lines = [
        f"Required executable `{name}` was not found on PATH.",
        f"Install {tool_label}, then restart your shell so `{name}` is discoverable.",
        platform_guidance,
    ]
    if install_url:
        lines.append(f"Install guidance: {install_url}")
    return "\n".join(lines)


def run_subprocess(command: Sequence[str], cwd: Path) -> int:
    """Return completed status or translate native run OSError to ToolExecutionError."""
    try:
        completed = subprocess.run(command, cwd=cwd, shell=False, check=False)
    except OSError as error:
        error_number = error.errno
        reason = (
            os.strerror(error_number)
            if error_number is not None and error_number in errno.errorcode
            else "native execution failed"
        )
        raise ToolExecutionError(
            f"Native validation tool execution failed for {Path(command[0]).name!a}: "
            f"{type(error).__name__} ({reason})."
        ) from error
    return completed.returncode


def _discovery_error(
    operation: str, relative_path: Path, error: Exception, *, no_entry: bool = False
) -> DiscoveryError:
    # Use only the OS error code for the reason. Exception text may contain a local path.
    error_number = error.errno if isinstance(error, OSError) else None
    if error_number is not None and error_number in errno.errorcode:
        reason = os.strerror(error_number)
    else:
        reason = "filesystem operation failed"

    if no_entry:
        reason = f"no entry for required path; {reason}"

    return DiscoveryError(
        f"Cannot {operation} {relative_path.as_posix()!a}: {type(error).__name__} ({reason})."
    )


def _resolve_root(root: Path | None) -> Path:
    requested_path = Path(__file__) if root is None else root
    try:
        if root is None:
            root = requested_path.resolve(strict=True).parents[2]
            requested_path = root
        return root.resolve(strict=True)
    except (OSError, ValueError) as error:
        # Preserve actual classes/reasons; classify only identified path-text causes.
        no_entry = (
            isinstance(error, FileNotFoundError)
            or (isinstance(error, ValueError) and not isinstance(error, UnicodeDecodeError))
            or (
                isinstance(error, OSError)
                and (error.errno == errno.ENAMETOOLONG or getattr(error, "winerror", None) == 123)
            )
            or (
                type(error) is OSError
                and error.errno is None
                and getattr(error, "winerror", None) is None
                and "\0" in str(requested_path)
            )
        )
        raise _discovery_error(
            "resolve repository root", Path("."), error, no_entry=no_entry
        ) from error


def _find_files(root: Path, predicate: Callable[[Path], bool]) -> list[Path]:
    matches: list[Path] = []
    directories = [(root, frozenset((str(root),)))]
    while directories:
        directory, ancestors = directories.pop()
        try:
            entries = sorted(directory.iterdir(), key=lambda entry: entry.name)
        except OSError as error:
            raise _discovery_error(
                "enumerate directory", directory.relative_to(root), error
            ) from error

        subdirectories: list[tuple[Path, frozenset[str]]] = []
        for candidate in entries:
            relative_path = candidate.relative_to(root)
            try:
                # A fresh status lookup also detects entries that vanished since enumeration.
                mode = candidate.lstat().st_mode
            except OSError as error:
                raise _discovery_error("inspect entry", relative_path, error) from error

            if stat.S_ISLNK(mode):
                continue
            is_directory = stat.S_ISDIR(mode)
            if is_directory and candidate.name in SKIPPED_DIRECTORY_NAMES:
                continue

            try:
                resolved_candidate = candidate.resolve(strict=True)
            except OSError as error:
                raise _discovery_error("resolve candidate", relative_path, error) from error

            # A Windows directory junction can resolve outside the root without being a symlink.
            if not resolved_candidate.is_relative_to(root):
                continue
            if is_directory:
                resolved_spelling = str(resolved_candidate)
                if resolved_spelling in ancestors:
                    raise DiscoveryError(
                        f"Cannot traverse directory cycle {relative_path.as_posix()!a}: "
                        "DiscoveryError (resolved directory repeats an ancestor)."
                    )
                subdirectories.append((candidate, ancestors | {resolved_spelling}))
            elif predicate(candidate):
                matches.append(candidate)
        directories.extend(reversed(subdirectories))

    return sorted(matches)


def find_files(root: Path, predicate: Callable[[Path], bool]) -> list[Path]:
    """Find contained non-symlink files; raise DiscoveryError on incomplete discovery.

    Missing/malformed roots, failed inspections and repeated resolved path spellings
    are failures. Distinct supported in-root aliases retain their lexical paths.
    The caller must supply an independently trusted root. The predicate runs only
    after containment; its own exceptions propagate.
    """
    return _find_files(_resolve_root(root), predicate)


def is_terraform_format_target(path: Path, root: Path) -> bool:
    """Return whether a file should trigger the repository Terraform fmt check."""
    relative_path = path.relative_to(root)
    relative_parts = relative_path.parts
    if len(relative_parts) >= 2 and relative_parts[:2] == ("templates", "terraform"):
        return True
    return (
        path.name.endswith(".tf")
        or path.name.endswith(".tfvars")
        or path.name.endswith(".tftest.hcl")
        or path.name.endswith(".tf.json")
    )


def _find_terraform_directories(root: Path) -> list[Path]:
    return sorted(
        {
            path.parent
            for path in _find_files(
                root,
                lambda path: path.name.endswith(".tf") or path.name.endswith(".tf.json"),
            )
        }
    )


def find_terraform_directories(root: Path) -> list[Path]:
    """Find .tf/.tf.json directories or raise DiscoveryError on incomplete discovery."""
    return _find_terraform_directories(_resolve_root(root))


class _ProgressHandler(logging.Handler):
    """Keep hook progress on current stdout without changing host logging."""

    def emit(self, record: logging.LogRecord) -> None:
        """Write one bare message without flushing or swallowing stream errors."""
        stream = sys.stdout
        if stream is None:
            return
        stream.write(self.format(record))
        stream.write("\n")


_PROGRESS_HANDLER = _ProgressHandler()


def _report_progress(message: str) -> None:
    """Send synchronous hook output through a private standard logging handler."""
    record = logging.LogRecord(__name__, logging.INFO, __file__, 0, message, (), None)
    _PROGRESS_HANDLER.handle(record)


def run_terraform_format(
    root: Path | None = None,
    resolve: ExecutableResolver = resolve_executable,
    runner: CommandRunner = run_subprocess,
) -> int:
    """Run fmt or return zero for a genuinely empty input set.

    Resolve root=None from this module at call time. Raise DiscoveryError for
    incomplete discovery, MissingExecutableError if lookup fails, and
    ToolExecutionError for native execution API failure. Preserve tool exit codes and
    exceptions raised by injected resolver/runner callbacks.
    """
    resolved_root = _resolve_root(root)
    format_targets = _find_files(
        resolved_root, lambda path: is_terraform_format_target(path, resolved_root)
    )
    if not format_targets:
        _report_progress("No Terraform format targets found; skipping terraform fmt.")
        return 0

    terraform = require_executable("terraform", resolve)
    return runner([terraform, "fmt", "-check", "-recursive", "-diff"], resolved_root)


def run_terraform_validate(
    root: Path | None = None,
    resolve: ExecutableResolver = resolve_executable,
    runner: CommandRunner = run_subprocess,
) -> int:
    """Run init/validate for each discovered .tf/.tf.json directory.

    Resolve root=None at call time; skip a genuinely empty input set. Raise
    DiscoveryError for incomplete discovery, MissingExecutableError if lookup
    fails, and ToolExecutionError for native execution API failure. Preserve tool exit
    codes and exceptions from injected resolver/runner callbacks.
    """
    resolved_root = _resolve_root(root)
    terraform_directories = _find_terraform_directories(resolved_root)
    if not terraform_directories:
        _report_progress(
            "No Terraform directories containing .tf or .tf.json files found; "
            "skipping terraform validate."
        )
        return 0

    terraform = require_executable("terraform", resolve)
    for terraform_directory in terraform_directories:
        _report_progress(
            f"=== Validating {terraform_directory.relative_to(resolved_root).as_posix()!a} ==="
        )
        init_result = runner([terraform, "init", "-backend=false"], terraform_directory)
        if init_result != 0:
            return init_result
        validate_result = runner([terraform, "validate"], terraform_directory)
        if validate_result != 0:
            return validate_result
    return 0


def _has_exact_tflint_config_spelling(root: Path) -> bool:
    """Check the literal fixed input name without changing its allowed link policy."""
    try:
        names = [entry.name for entry in root.iterdir()]
    except OSError as error:
        raise _discovery_error("inspect TFLint configuration spelling", Path("."), error) from error
    if TFLINT_CONFIG_FILENAME in names:
        return True
    expected = normalize("NFD", normalize("NFD", TFLINT_CONFIG_FILENAME).casefold())
    aliases = sorted(
        name for name in names if normalize("NFD", normalize("NFD", name).casefold()) == expected
    )
    if aliases:
        raise InvalidConfigurationError(
            f"Cannot inspect TFLint configuration spelling {TFLINT_CONFIG_FILENAME!a}: "
            f"InvalidConfigurationError (expected exact spelling; observed {aliases!a})."
        )
    return False


def _require_tflint_config(root: Path) -> Path:
    relative_path = Path(TFLINT_CONFIG_FILENAME)
    config_path = root / relative_path
    operation = "inspect TFLint configuration"
    exact_spelling = _has_exact_tflint_config_spelling(root)
    try:
        mode = config_path.lstat().st_mode
    except FileNotFoundError as error:
        raise MissingConfigurationError(build_missing_tflint_config_message(config_path)) from error
    except OSError as error:
        raise _discovery_error(operation, relative_path, error) from error

    if not exact_spelling:
        raise InvalidConfigurationError(
            f"Cannot inspect TFLint configuration spelling {relative_path.as_posix()!a}: "
            "InvalidConfigurationError (exact directory entry was not observed)."
        )

    if stat.S_ISLNK(mode):
        operation = "inspect TFLint configuration link target"
        try:
            mode = config_path.stat().st_mode
        except OSError as error:
            raise _discovery_error(operation, relative_path, error) from error

    if not stat.S_ISREG(mode):
        raise InvalidConfigurationError(
            f"Cannot {operation} {relative_path.as_posix()!a}: "
            "InvalidConfigurationError (expected a regular file)."
        )
    return config_path


def run_tflint(
    root: Path | None = None,
    resolve: ExecutableResolver = resolve_executable,
    runner: CommandRunner = run_subprocess,
) -> int:
    """Run TFLint init/lint with the root configuration, preserving tool exits.

    Resolve root=None at call time and skip genuine empty inputs. Raise
    DiscoveryError for incomplete discovery or config inspection failure,
    MissingConfigurationError for an absent config, InvalidConfigurationError
    for an unconfirmed exact config name or nonregular target,
    MissingExecutableError for lookup failure, and ToolExecutionError for native
    execution API failure. Preserve exceptions from injected resolver/runner callbacks.
    """
    resolved_root = _resolve_root(root)
    terraform_directories = _find_terraform_directories(resolved_root)
    if not terraform_directories:
        _report_progress(
            "No Terraform directories containing .tf or .tf.json files found; skipping TFLint."
        )
        return 0

    tflint = require_executable("tflint", resolve)
    config_path = _require_tflint_config(resolved_root)

    init_result = runner([tflint, "--init"], resolved_root)
    if init_result != 0:
        return init_result

    return runner([tflint, "--recursive", "--config", str(config_path)], resolved_root)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse Terraform hook CLI arguments."""
    parser = argparse.ArgumentParser(
        description=HOOK_HELP, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "hook",
        choices=("fmt", "validate", "tflint"),
        help="Terraform hook behavior to run.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch a hook, translating documented hook errors to a safe stderr exit 1.

    Preserve tool return codes; argparse retains its help/syntax exits. Other
    callback/programming exceptions propagate instead of being reclassified.
    """
    args = parse_args(argv)
    hook_functions = {
        "fmt": run_terraform_format,
        "validate": run_terraform_validate,
        "tflint": run_tflint,
    }

    try:
        return hook_functions[args.hook]()
    except (
        DiscoveryError,
        ToolExecutionError,
        InvalidConfigurationError,
        MissingExecutableError,
        MissingConfigurationError,
    ) as error:
        if isinstance(error, (DiscoveryError, InvalidConfigurationError, ToolExecutionError)):
            print(
                f"{error} Recovery: run python .github/scripts/terraform_hooks.py "
                "--help from the repository root.",
                file=sys.stderr,
            )
        else:
            print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
