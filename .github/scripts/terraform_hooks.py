"""Repo-local Terraform pre-commit hook entrypoints.

The hooks in this module intentionally avoid shell scripts so that native
Windows / PowerShell, WSL/Linux, and macOS execute the same Python code path.
"""

from __future__ import annotations

import argparse
import errno
import os
import platform
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

TERRAFORM_INSTALL_URL = "https://developer.hashicorp.com/terraform/install"
TFLINT_INSTALL_URL = "https://github.com/terraform-linters/tflint#installation"
TFLINT_CONFIG_REFERENCE_URL = (
    "https://github.com/terraform-linters/tflint/blob/master/docs/user-guide/config.md"
)
TFLINT_CONFIG_FILENAME = ".tflint.hcl"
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
    """Raised when the required TFLint configuration is not a regular file."""


class DiscoveryError(RuntimeError):
    """Raised when a filesystem error prevents complete hook input discovery."""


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
    """Run a validation command without invoking a shell."""
    completed = subprocess.run(command, cwd=cwd, shell=False, check=False)
    return completed.returncode


def _discovery_error(operation: str, relative_path: Path, error: Exception) -> DiscoveryError:
    # Use only the OS error code for the reason. Exception text may contain a local path.
    error_number = error.errno if isinstance(error, OSError) else None
    if error_number is not None and error_number in errno.errorcode:
        reason = os.strerror(error_number)
    else:
        reason = "filesystem operation failed"

    return DiscoveryError(
        f"Cannot {operation} {relative_path.as_posix()!a}: {type(error).__name__} ({reason})."
    )


def _resolve_root(root: Path | None) -> Path:
    try:
        if root is None:
            root = Path(__file__).resolve(strict=True).parents[2]
        return root.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as error:
        raise _discovery_error("resolve repository root", Path("."), error) from error


def _find_files(root: Path, predicate: Callable[[Path], bool]) -> list[Path]:
    matches: list[Path] = []
    directories = [root]
    while directories:
        directory = directories.pop()
        try:
            entries = sorted(directory.iterdir(), key=lambda entry: entry.name)
        except OSError as error:
            raise _discovery_error(
                "enumerate directory", directory.relative_to(root), error
            ) from error

        subdirectories: list[Path] = []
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
            except (OSError, RuntimeError) as error:
                raise _discovery_error("resolve candidate", relative_path, error) from error

            # A Windows directory junction can resolve outside the root without being a symlink.
            if not resolved_candidate.is_relative_to(root):
                continue
            if is_directory:
                subdirectories.append(candidate)
            elif predicate(candidate):
                matches.append(candidate)
        directories.extend(reversed(subdirectories))

    return sorted(matches)


def find_files(root: Path, predicate: Callable[[Path], bool]) -> list[Path]:
    """Find repo-contained, non-symlink files or fail if discovery is incomplete."""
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
    """Find directories containing Terraform `.tf` or `.tf.json` configuration files."""
    return _find_terraform_directories(_resolve_root(root))


def run_terraform_format(
    root: Path | None = None,
    resolve: ExecutableResolver = resolve_executable,
    runner: CommandRunner = run_subprocess,
) -> int:
    """Run `terraform fmt -check -recursive -diff` from the repository root."""
    resolved_root = _resolve_root(root)
    format_targets = _find_files(
        resolved_root, lambda path: is_terraform_format_target(path, resolved_root)
    )
    if not format_targets:
        print("No Terraform format targets found; skipping terraform fmt.")
        return 0

    terraform = require_executable("terraform", resolve)
    return runner([terraform, "fmt", "-check", "-recursive", "-diff"], resolved_root)


def run_terraform_validate(
    root: Path | None = None,
    resolve: ExecutableResolver = resolve_executable,
    runner: CommandRunner = run_subprocess,
) -> int:
    """Run `terraform init -backend=false` and `terraform validate` per `.tf` or `.tf.json` directory."""
    resolved_root = _resolve_root(root)
    terraform_directories = _find_terraform_directories(resolved_root)
    if not terraform_directories:
        print(
            "No Terraform directories containing .tf or .tf.json files found; "
            "skipping terraform validate."
        )
        return 0

    terraform = require_executable("terraform", resolve)
    for terraform_directory in terraform_directories:
        print(f"=== Validating {terraform_directory.relative_to(resolved_root)} ===")
        init_result = runner([terraform, "init", "-backend=false"], terraform_directory)
        if init_result != 0:
            return init_result
        validate_result = runner([terraform, "validate"], terraform_directory)
        if validate_result != 0:
            return validate_result
    return 0


def _require_tflint_config(root: Path) -> Path:
    relative_path = Path(TFLINT_CONFIG_FILENAME)
    config_path = root / relative_path
    operation = "inspect TFLint configuration"
    try:
        mode = config_path.lstat().st_mode
    except FileNotFoundError as error:
        raise MissingConfigurationError(build_missing_tflint_config_message(config_path)) from error
    except OSError as error:
        raise _discovery_error(operation, relative_path, error) from error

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
    """Run `tflint --init` and recursive linting with the repo root config."""
    resolved_root = _resolve_root(root)
    terraform_directories = _find_terraform_directories(resolved_root)
    if not terraform_directories:
        print("No Terraform directories containing .tf or .tf.json files found; skipping TFLint.")
        return 0

    tflint = require_executable("tflint", resolve)
    config_path = _require_tflint_config(resolved_root)

    init_result = runner([tflint, "--init"], resolved_root)
    if init_result != 0:
        return init_result

    return runner([tflint, "--recursive", "--config", str(config_path)], resolved_root)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse Terraform hook CLI arguments."""
    parser = argparse.ArgumentParser(description="Run repo-local Terraform pre-commit hooks.")
    parser.add_argument(
        "hook",
        choices=("fmt", "validate", "tflint"),
        help="Terraform hook behavior to run.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the requested Terraform hook."""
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
        InvalidConfigurationError,
        MissingExecutableError,
        MissingConfigurationError,
    ) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
