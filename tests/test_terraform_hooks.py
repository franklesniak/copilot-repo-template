"""Tests for repo-local Terraform pre-commit hook wrappers."""

from __future__ import annotations

import errno
import importlib.util
import logging
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from pytest import CaptureFixture

HOOK_PATH = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "terraform_hooks.py"
HOOK_SPEC = importlib.util.spec_from_file_location("terraform_hooks", HOOK_PATH)
if HOOK_SPEC is None or HOOK_SPEC.loader is None:
    raise RuntimeError(f"Unable to load Terraform hook module from {HOOK_PATH}")
terraform_hooks = importlib.util.module_from_spec(HOOK_SPEC)
HOOK_SPEC.loader.exec_module(terraform_hooks)
CLI_HOOKS = ("fmt", "validate", "tflint")


class CommandRecorder:
    """Record commands passed to a hook runner."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], Path]] = []

    def __call__(self, command: list[str], cwd: Path) -> int:
        self.calls.append((command, cwd))
        return 0


def write_file(path: Path, content: str = "") -> None:
    """Create a test file and its parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def fake_binary(name: str) -> str:
    """Return a deterministic fake executable path for tests."""
    return f"{name}-bin"


def missing_binary(_name: str) -> None:
    """Pretend a requested executable is unavailable."""
    return


@pytest.fixture
def cli_commands(monkeypatch: Any, tmp_path: Path) -> list[tuple[list[str], Path]]:
    """Run CLI dispatch against a fixture root and record every attempted process."""
    script = tmp_path / ".github" / "scripts" / "terraform_hooks.py"
    write_file(script)
    commands: list[tuple[list[str], Path]] = []

    def record(command: list[str], cwd: Path, **_options: Any) -> SimpleNamespace:
        commands.append((command, cwd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(terraform_hooks, "__file__", str(script))
    monkeypatch.setattr(terraform_hooks.shutil, "which", fake_binary)
    monkeypatch.setattr(subprocess, "run", record)
    return commands


def make_symlink(link: Path, target: Path, *, is_directory: bool = False) -> None:
    """Create a real fixture link, accounting for Windows symlink privileges."""
    try:
        link.symlink_to(target, target_is_directory=is_directory)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account lacks permission to create symbolic links")
        raise


def assert_cli_discovery_failure(
    hook: str,
    capsys: CaptureFixture[str],
    commands: list[tuple[list[str], Path]],
    diagnostic: str,
) -> str:
    """Verify CLI failures produce one safe diagnostic and attempt no process."""
    assert terraform_hooks.main([hook]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert diagnostic in output.err
    assert "Traceback" not in output.err
    assert commands == []
    return output.err


def test_terraform_format_uses_ci_command(tmp_path: Path) -> None:
    """Terraform format mirrors the repository CI format command."""
    write_file(tmp_path / "templates" / "terraform" / "Example.tftest.hcl")
    recorder = CommandRecorder()

    result = terraform_hooks.run_terraform_format(
        root=tmp_path,
        resolve=fake_binary,
        runner=recorder,
    )

    assert result == 0
    assert recorder.calls == [
        (
            ["terraform-bin", "fmt", "-check", "-recursive", "-diff"],
            tmp_path.resolve(),
        )
    ]


def test_terraform_validate_discovers_only_tf_directories(tmp_path: Path) -> None:
    """Terraform validate ignores lone `.tftest.hcl` directories."""
    module_dir = tmp_path / "modules" / "example"
    write_file(module_dir / "main.tf", 'resource "terraform_data" "example" {}\n')
    write_file(tmp_path / "templates" / "terraform" / "Example.tftest.hcl")
    recorder = CommandRecorder()

    result = terraform_hooks.run_terraform_validate(
        root=tmp_path,
        resolve=fake_binary,
        runner=recorder,
    )

    assert result == 0
    assert recorder.calls == [
        (["terraform-bin", "init", "-backend=false"], module_dir.resolve()),
        (["terraform-bin", "validate"], module_dir.resolve()),
    ]


def test_tflint_uses_absolute_repo_config_path(tmp_path: Path) -> None:
    """TFLint mirrors CI and passes an absolute `.tflint.hcl` path."""
    write_file(tmp_path / ".tflint.hcl", 'plugin "terraform" { enabled = true }\n')
    write_file(tmp_path / "main.tf", 'resource "terraform_data" "example" {}\n')
    recorder = CommandRecorder()

    result = terraform_hooks.run_tflint(
        root=tmp_path,
        resolve=fake_binary,
        runner=recorder,
    )

    assert result == 0
    assert recorder.calls == [
        (["tflint-bin", "--init"], tmp_path.resolve()),
        (
            ["tflint-bin", "--recursive", "--config", str(tmp_path.resolve() / ".tflint.hcl")],
            tmp_path.resolve(),
        ),
    ]


def test_validate_skips_without_resolving_when_only_tftest_exists(tmp_path: Path) -> None:
    """A lone Terraform test file is not a validation target."""
    write_file(tmp_path / "templates" / "terraform" / "Example.tftest.hcl")

    def fail_resolve(name: str) -> str:
        raise AssertionError(f"Unexpected executable resolution for {name}")

    result = terraform_hooks.run_terraform_validate(root=tmp_path, resolve=fail_resolve)

    assert result == 0


def test_missing_terraform_message_is_actionable(tmp_path: Path) -> None:
    """Missing Terraform failures name the binary and official install guidance."""
    write_file(tmp_path / "main.tf", 'resource "terraform_data" "example" {}\n')

    with pytest.raises(terraform_hooks.MissingExecutableError) as error:
        terraform_hooks.run_terraform_validate(root=tmp_path, resolve=missing_binary)

    message = str(error.value)
    assert "`terraform`" in message
    assert "Install HashiCorp Terraform" in message
    assert terraform_hooks.TERRAFORM_INSTALL_URL in message


def test_missing_tflint_message_is_actionable_when_tf_files_exist(tmp_path: Path) -> None:
    """Missing TFLint failures name the binary and official install guidance."""
    write_file(tmp_path / "main.tf", 'resource "terraform_data" "example" {}\n')

    with pytest.raises(terraform_hooks.MissingExecutableError) as error:
        terraform_hooks.run_tflint(root=tmp_path, resolve=missing_binary)

    message = str(error.value)
    assert "`tflint`" in message
    assert "Install TFLint" in message
    assert terraform_hooks.TFLINT_INSTALL_URL in message


def test_find_terraform_directories_discovers_tf_json_only_modules(tmp_path: Path) -> None:
    """Directories containing only `.tf.json` configuration are discovered."""
    json_only_dir = tmp_path / "modules" / "json_only"
    write_file(json_only_dir / "main.tf.json", '{"resource": {}}\n')

    discovered = terraform_hooks.find_terraform_directories(tmp_path)

    assert discovered == [json_only_dir.resolve()]


def test_find_files_skips_python_tool_cache_directories(tmp_path: Path) -> None:
    """Python tool caches (.pytest_cache, .mypy_cache, .ruff_cache) must not be traversed."""
    write_file(
        tmp_path / "modules" / "example" / "main.tf", 'resource "terraform_data" "example" {}\n'
    )
    write_file(tmp_path / ".pytest_cache" / "should-not-discover.tf", "// pytest cache\n")
    write_file(tmp_path / ".mypy_cache" / "should-not-discover.tf", "// mypy cache\n")
    write_file(tmp_path / ".ruff_cache" / "should-not-discover.tf", "// ruff cache\n")

    discovered = terraform_hooks.find_terraform_directories(tmp_path)

    assert discovered == [(tmp_path / "modules" / "example").resolve()]


def test_missing_tflint_config_raises_actionable_error(tmp_path: Path) -> None:
    """A missing `.tflint.hcl` raises MissingConfigurationError with actionable guidance."""
    write_file(tmp_path / "main.tf", 'resource "terraform_data" "example" {}\n')

    def fail_runner(command: list[str], cwd: Path) -> int:
        raise AssertionError(f"TFLint should not be invoked when config is missing: {command!r}")

    with pytest.raises(terraform_hooks.MissingConfigurationError) as error:
        terraform_hooks.run_tflint(
            root=tmp_path,
            resolve=fake_binary,
            runner=fail_runner,
        )

    message = str(error.value)
    assert ".tflint.hcl" in message
    assert "remove the `terraform-tflint` hook" in message
    assert terraform_hooks.TFLINT_CONFIG_REFERENCE_URL in message


def test_subprocess_runner_disables_shell(monkeypatch: Any, tmp_path: Path) -> None:
    """The subprocess boundary must not invoke a shell."""
    recorded: dict[str, Any] = {}

    def fake_run(
        command: list[str],
        cwd: Path,
        shell: bool,
        check: bool,
    ) -> SimpleNamespace:
        recorded.update(command=command, cwd=cwd, shell=shell, check=check)
        return SimpleNamespace(returncode=17)

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = terraform_hooks.run_subprocess(["terraform", "fmt"], tmp_path)

    assert result == 17
    assert recorded == {
        "command": ["terraform", "fmt"],
        "cwd": tmp_path,
        "shell": False,
        "check": False,
    }


@pytest.mark.parametrize("hook", CLI_HOOKS)
def test_cli_skips_when_only_excluded_directories_have_inputs(
    hook: str, tmp_path: Path, capsys: Any, cli_commands: list[tuple[list[str], Path]]
) -> None:
    """A repository with no applicable inputs succeeds without invoking a tool."""
    write_file(tmp_path / ".terraform" / "cache.tf")
    write_file(tmp_path / "nested" / "node_modules" / "cache.tf")
    write_file(tmp_path / "README.md")

    assert terraform_hooks.main([hook]) == 0
    output = capsys.readouterr()
    assert "skipping" in output.out
    assert output.err == ""
    assert cli_commands == []


def test_cli_validate_orders_modules_and_skips_symlinks(
    tmp_path: Path, cli_commands: list[tuple[list[str], Path]]
) -> None:
    """Module selection and command order hold even with in-tree links."""
    write_file(tmp_path / "zeta" / "main.tf")
    write_file(tmp_path / "alpha" / "main.tf.json")
    write_file(tmp_path / "tests" / "example.tftest.hcl")
    make_symlink(tmp_path / "directory-link", tmp_path / "alpha", is_directory=True)
    make_symlink(tmp_path / "file-link.tf", tmp_path / "zeta" / "main.tf")

    assert terraform_hooks.main(["validate"]) == 0
    assert cli_commands == [
        (["terraform-bin", "init", "-backend=false"], tmp_path / "alpha"),
        (["terraform-bin", "validate"], tmp_path / "alpha"),
        (["terraform-bin", "init", "-backend=false"], tmp_path / "zeta"),
        (["terraform-bin", "validate"], tmp_path / "zeta"),
    ]


@pytest.mark.parametrize("hook", CLI_HOOKS)
def test_cli_reports_required_enumeration_failure_after_finding_input(
    hook: str,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """An interrupted directory iterator cannot turn partial discovery into success."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / "blocked" / "module.tf")
    write_file(tmp_path / ".tflint.hcl")
    original_iterdir = Path.iterdir
    private_path = tmp_path / "private-native-path"
    failure = PermissionError(errno.EACCES, "private native reason", private_path)

    def interrupted_iterdir(path: Path):
        yield from original_iterdir(path)
        if path == tmp_path / "blocked":
            raise failure

    monkeypatch.setattr(Path, "iterdir", interrupted_iterdir)

    message = assert_cli_discovery_failure(
        hook, capsys, cli_commands, "Cannot enumerate directory 'blocked': PermissionError"
    )
    assert "Permission denied" in message
    assert "private native reason" not in message
    assert str(private_path) not in message
    with pytest.raises(terraform_hooks.DiscoveryError) as error:
        terraform_hooks.find_terraform_directories(tmp_path)
    assert error.value.__cause__ is failure


@pytest.mark.parametrize("hook", CLI_HOOKS)
@pytest.mark.parametrize(
    ("method", "operation", "error_class", "error_code"),
    [
        ("lstat", "inspect entry", PermissionError, errno.EACCES),
        ("lstat", "inspect entry", FileNotFoundError, errno.ENOENT),
        ("resolve", "resolve candidate", PermissionError, errno.EACCES),
        ("resolve", "resolve candidate", FileNotFoundError, errno.ENOENT),
    ],
)
def test_cli_reports_candidate_status_and_resolution_failures(
    hook: str,
    method: str,
    operation: str,
    error_class: type[OSError],
    error_code: int,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Candidate permission and disappearance errors are distinct from containment skips."""
    candidate = tmp_path / "module.tf"
    write_file(candidate)
    write_file(tmp_path / ".tflint.hcl")
    original = getattr(Path, method)

    def fail_for_candidate(path: Path, **options: Any) -> Any:
        if path == candidate:
            if method == "resolve":
                assert options["strict"] is True
            raise error_class(error_code, "private native reason", candidate)
        return original(path, **options)

    monkeypatch.setattr(Path, method, fail_for_candidate)

    message = assert_cli_discovery_failure(
        hook, capsys, cli_commands, f"Cannot {operation} 'module.tf': {error_class.__name__}"
    )
    assert "private native reason" not in message
    assert str(tmp_path) not in message


@pytest.mark.parametrize("hook", CLI_HOOKS)
def test_cli_reports_missing_default_script_during_root_resolution(
    hook: str,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Default script resolution runs strictly inside the reporting boundary."""
    script = tmp_path / "missing-root" / ".github" / "scripts" / "terraform_hooks.py"
    monkeypatch.setattr(terraform_hooks, "__file__", str(script))

    message = assert_cli_discovery_failure(
        hook, capsys, cli_commands, "Cannot resolve repository root '.': FileNotFoundError"
    )
    assert str(tmp_path) not in message


@pytest.mark.parametrize("hook", CLI_HOOKS)
def test_cli_reports_requested_root_resolution_failure(
    hook: str,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """The repository root itself is resolved strictly after finding the real script."""
    original_resolve = Path.resolve

    def fail_for_root(path: Path, strict: bool = False) -> Path:
        if path == tmp_path:
            assert strict
            raise PermissionError(errno.EACCES, "private native reason", path)
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", fail_for_root)

    message = assert_cli_discovery_failure(
        hook, capsys, cli_commands, "Cannot resolve repository root '.': PermissionError"
    )
    assert str(tmp_path) not in message


def test_cli_skips_a_candidate_resolved_outside_the_repository(
    tmp_path: Path, monkeypatch: Any, capsys: Any, cli_commands: list[tuple[list[str], Path]]
) -> None:
    """An otherwise valid filename whose resolved path escapes is deliberately excluded."""
    candidate = tmp_path / "escaped.tf"
    write_file(candidate)
    original_resolve = Path.resolve

    def resolve_outside(path: Path, strict: bool = False) -> Path:
        if path == candidate:
            assert strict
            return tmp_path.parent / "external" / candidate.name
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve_outside)

    assert terraform_hooks.main(["fmt"]) == 0
    assert "skipping" in capsys.readouterr().out
    assert cli_commands == []


def test_cli_escapes_diagnostic_paths(
    tmp_path: Path, monkeypatch: Any, capsys: Any, cli_commands: list[tuple[list[str], Path]]
) -> None:
    """Reported filenames cannot inject their control characters into the CLI output."""
    candidate = tmp_path / "broken\n\x1b.tf"
    original_iterdir = Path.iterdir
    candidate_visits: list[Path] = []

    def list_with_invalid_name(path: Path):
        yield from original_iterdir(path)
        if path == tmp_path:
            yield candidate

    def fail_for_candidate(path: Path):
        if path == candidate:
            candidate_visits.append(path)
            raise OSError(errno.EIO, "private native reason", path)
        return original_lstat(path)

    original_lstat = Path.lstat
    monkeypatch.setattr(Path, "iterdir", list_with_invalid_name)
    monkeypatch.setattr(Path, "lstat", fail_for_candidate)

    message = assert_cli_discovery_failure(
        "fmt", capsys, cli_commands, r"Cannot inspect entry 'broken\n\x1b.tf': OSError"
    )
    assert candidate_visits == [candidate]
    assert "\x1b" not in message
    assert len(message.splitlines()) == 1


def test_cli_tflint_uses_link_to_regular_config(
    tmp_path: Path, cli_commands: list[tuple[list[str], Path]]
) -> None:
    """A symlink to a regular config preserves the configured link path in TFLint arguments."""
    write_file(tmp_path / "main.tf")
    config_target = tmp_path / "tflint-config.hcl"
    write_file(config_target)
    config_link = tmp_path / ".tflint.hcl"
    make_symlink(config_link, config_target)

    assert terraform_hooks.main(["tflint"]) == 0
    assert cli_commands == [
        (["tflint-bin", "--init"], tmp_path),
        (["tflint-bin", "--recursive", "--config", str(config_link)], tmp_path),
    ]


@pytest.mark.parametrize(
    ("entry_kind", "diagnostic"),
    [
        ("missing", "Cannot inspect TFLint configuration '.tflint.hcl': FileNotFoundError"),
        (
            "directory",
            "Cannot inspect TFLint configuration '.tflint.hcl': InvalidConfigurationError",
        ),
        (
            "dangling-link",
            "Cannot inspect TFLint configuration link target '.tflint.hcl': FileNotFoundError",
        ),
    ],
)
def test_cli_tflint_distinguishes_config_failures(
    entry_kind: str,
    diagnostic: str,
    tmp_path: Path,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Only actual absence gets restore-or-remove guidance."""
    write_file(tmp_path / "main.tf")
    config_path = tmp_path / ".tflint.hcl"
    if entry_kind == "directory":
        config_path.mkdir()
    elif entry_kind == "dangling-link":
        make_symlink(config_path, tmp_path / "missing-config.hcl")

    message = assert_cli_discovery_failure("tflint", capsys, cli_commands, diagnostic)
    assert ("remove the `terraform-tflint` hook" in message) == (entry_kind == "missing")
    assert str(tmp_path) not in message


@pytest.mark.parametrize("is_link", (False, True))
def test_cli_tflint_reports_config_status_failure(
    is_link: bool,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """A failed config status, including a following status, blocks init and lint."""
    write_file(tmp_path / "main.tf")
    config_path = tmp_path / ".tflint.hcl"
    method = "lstat"
    operation = "inspect TFLint configuration"
    if is_link:
        config_target = tmp_path / "tflint-config.hcl"
        write_file(config_target)
        make_symlink(config_path, config_target)
        method = "stat"
        operation = "inspect TFLint configuration link target"
    else:
        write_file(config_path)
    original = getattr(Path, method)
    checks_left = 0 if is_link else 1

    def fail_config_check(path: Path, **options: Any) -> Any:
        nonlocal checks_left
        if path == config_path:
            if not checks_left:
                raise PermissionError(errno.EACCES, "private native reason", config_path)
            checks_left -= 1
        return original(path, **options)

    monkeypatch.setattr(Path, method, fail_config_check)

    message = assert_cli_discovery_failure(
        "tflint", capsys, cli_commands, f"Cannot {operation} '.tflint.hcl': PermissionError"
    )
    assert "remove the `terraform-tflint` hook" not in message
    assert str(tmp_path) not in message


@pytest.mark.parametrize("hook", CLI_HOOKS)
def test_cli_reports_native_malformed_root_without_starting_a_tool(
    hook: str,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Translate the actual platform root error after an ordinary reached-runner control."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / ".tflint.hcl")
    assert terraform_hooks.main([hook]) == 0
    assert len(cli_commands) == {"fmt": 1, "validate": 2, "tflint": 2}[hook]
    capsys.readouterr()
    cli_commands.clear()

    malformed_root = tmp_path / "untrusted\0root-marker"
    malformed_script = malformed_root / ".github" / "scripts" / "terraform_hooks.py"
    with pytest.raises((OSError, ValueError)) as native_error:
        malformed_script.resolve(strict=True)
    monkeypatch.setattr(terraform_hooks, "__file__", str(malformed_script))
    message = assert_cli_discovery_failure(
        hook,
        capsys,
        cli_commands,
        f"Cannot resolve repository root '.': {type(native_error.value).__name__}",
    )
    assert str(tmp_path) not in message
    assert "no entry for required path" in message
    assert "root-marker" not in message
    assert "\0" not in message
    assert len(message.splitlines()) == 1

    wrapper = {
        "fmt": terraform_hooks.run_terraform_format,
        "validate": terraform_hooks.run_terraform_validate,
        "tflint": terraform_hooks.run_tflint,
    }[hook]
    recorder = CommandRecorder()
    with pytest.raises(terraform_hooks.DiscoveryError) as failure:
        wrapper(root=malformed_root, resolve=fake_binary, runner=recorder)
    assert type(failure.value.__cause__) is type(native_error.value)
    assert recorder.calls == []


def test_cli_does_not_reclassify_an_unrelated_tool_lookup_value_error(
    tmp_path: Path,
    monkeypatch: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """A tool lookup failure does not acquire the root-resolution diagnostic."""
    write_file(tmp_path / "main.tf")

    def unrelated_failure(_name: str) -> str:
        raise ValueError("unrelated tool lookup")

    monkeypatch.setattr(terraform_hooks.shutil, "which", unrelated_failure)
    with pytest.raises(ValueError, match="unrelated tool lookup"):
        terraform_hooks.main(["fmt"])
    assert cli_commands == []


@pytest.mark.parametrize("hook", CLI_HOOKS)
def test_cli_root_enumeration_error_names_dot(
    hook: str,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """A reached ordinary CLI becomes a prelaunch failure when root listing fails."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / ".tflint.hcl")
    assert terraform_hooks.main([hook]) == 0
    assert cli_commands
    cli_commands.clear()
    capsys.readouterr()
    original = Path.iterdir
    failure = PermissionError(errno.EACCES, "private native reason", str(tmp_path))

    def deny_root(path: Path) -> Any:
        if path == tmp_path:
            raise failure
        return original(path)

    monkeypatch.setattr(Path, "iterdir", deny_root)
    message = assert_cli_discovery_failure(
        hook, capsys, cli_commands, "Cannot enumerate directory '.': PermissionError"
    )
    assert str(tmp_path) not in message
    assert "private native reason" not in message


def test_cli_rejects_config_link_to_directory(
    tmp_path: Path,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """A permitted regular config becomes an explicit link-target kind failure."""
    write_file(tmp_path / "main.tf")
    config = tmp_path / ".tflint.hcl"
    write_file(config)
    assert terraform_hooks.main(["tflint"]) == 0
    assert len(cli_commands) == 2
    cli_commands.clear()
    capsys.readouterr()
    config.unlink()
    target = tmp_path / "config-directory"
    target.mkdir()
    make_symlink(config, target, is_directory=True)
    assert terraform_hooks.main(["tflint"]) == 1
    result = capsys.readouterr()
    assert "inspect TFLint configuration link target" in result.err
    assert "InvalidConfigurationError" in result.err
    assert "expected a regular file" in result.err
    assert cli_commands == []


@pytest.mark.parametrize("hook", CLI_HOOKS)
def test_cli_rejects_resolved_ancestor_recurrence(
    hook: str,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Model recurrence with a bounded physical directory, avoiding a hanging mutant."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / ".tflint.hcl")
    loop = tmp_path / "loop"
    loop.mkdir()
    assert terraform_hooks.main([hook]) == 0
    assert cli_commands
    cli_commands.clear()
    capsys.readouterr()
    original = Path.resolve

    def recur(path: Path, *args: Any, **kwargs: Any) -> Path:
        return original(tmp_path) if path == loop else original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", recur)
    assert_cli_discovery_failure(
        hook, capsys, cli_commands, "Cannot traverse directory cycle 'loop': DiscoveryError"
    )


def test_distinct_aliases_keep_lexical_module_paths(
    tmp_path: Path,
    monkeypatch: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Model an in-root alias without replacing its lexical cwd with the target."""
    actual, alias = tmp_path / "actual", tmp_path / "in-root"
    write_file(actual / "main.tf")
    write_file(alias / "main.tf")
    original = Path.resolve
    resolved_aliases: list[Path] = []

    def alias_target(path: Path, *args: Any, **kwargs: Any) -> Path:
        if path == alias:
            resolved_aliases.append(path)
            return original(actual, *args, **kwargs)
        if path == alias / "main.tf":
            resolved_aliases.append(path)
            return original(actual / "main.tf", *args, **kwargs)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", alias_target)
    assert terraform_hooks.main(["validate"]) == 0
    assert [cwd for _, cwd in cli_commands] == [actual, actual, alias, alias]
    assert {alias, alias / "main.tf"} <= set(resolved_aliases)
    resolved_aliases.clear()
    assert terraform_hooks.find_terraform_directories(tmp_path) == [actual, alias]
    assert {alias, alias / "main.tf"} <= set(resolved_aliases)


@pytest.mark.parametrize("hook", CLI_HOOKS)
@pytest.mark.parametrize(
    "cause_name,expected_no_entry",
    (
        ("missing", True),
        ("nul-value", True),
        ("unencodable", True),
        ("too-long", True),
        ("windows-invalid", True),
        ("generic-einval", False),
        ("permission", False),
        ("content-decode", False),
    ),
)
def test_root_diagnostic_retains_native_cause_and_no_entry_classification(
    hook: str,
    cause_name: str,
    expected_no_entry: bool,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Keep the same root absence category while preserving actual native facts."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / ".tflint.hcl")
    assert terraform_hooks.main([hook]) == 0
    assert cli_commands
    cli_commands.clear()
    capsys.readouterr()
    private = str(tmp_path / "private-path")
    errors = {
        "missing": FileNotFoundError(errno.ENOENT, "private native reason", private),
        "nul-value": ValueError("private native reason"),
        "unencodable": UnicodeEncodeError("ascii", "\ud800", 0, 1, "private native reason"),
        "too-long": OSError(errno.ENAMETOOLONG, "private native reason", private),
        "windows-invalid": OSError(errno.EINVAL, "private native reason", private),
        "generic-einval": OSError(errno.EINVAL, "private native reason", private),
        "permission": PermissionError(errno.EACCES, "private native reason", private),
        "content-decode": UnicodeDecodeError("utf-8", b"\xff", 0, 1, "private native reason"),
    }
    failure = errors[cause_name]
    if cause_name == "windows-invalid":
        monkeypatch.setattr(failure, "winerror", 123, raising=False)
    original = Path.resolve

    def fail_root(path: Path, *args: Any, **kwargs: Any) -> Path:
        if path == tmp_path:
            raise failure
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fail_root)
    message = assert_cli_discovery_failure(
        hook,
        capsys,
        cli_commands,
        f"Cannot resolve repository root '.': {type(failure).__name__}",
    )
    assert ("no entry for required path" in message) is expected_no_entry
    assert "private native reason" not in message and private not in message
    if isinstance(failure, OSError) and failure.errno is not None:
        assert os.strerror(failure.errno) in message
    recorder = CommandRecorder()
    wrapper = {
        "fmt": terraform_hooks.run_terraform_format,
        "validate": terraform_hooks.run_terraform_validate,
        "tflint": terraform_hooks.run_tflint,
    }[hook]
    with pytest.raises(terraform_hooks.DiscoveryError) as caught:
        wrapper(root=tmp_path, resolve=fake_binary, runner=recorder)
    assert caught.value.__cause__ is failure
    assert recorder.calls == []


@pytest.mark.parametrize("name", ("module name", "módules", "模块", "module\n\x1b"))
def test_validate_progress_is_one_ascii_line_and_preserves_cwd(
    name: str,
    tmp_path: Path,
    capsys: CaptureFixture[str],
) -> None:
    """Escaping displayed names must not change actual validation selection."""
    if os.name == "nt" and any(ord(char) < 32 for char in name):
        pytest.skip("Windows does not permit control characters in these filenames")
    module = tmp_path / name
    write_file(module / "main.tf")
    recorder = CommandRecorder()
    assert (
        terraform_hooks.run_terraform_validate(root=tmp_path, resolve=fake_binary, runner=recorder)
        == 0
    )
    output = capsys.readouterr().out
    displayed = {
        "module name": "'module name'",
        "módules": r"'m\xf3dules'",
        "模块": r"'\u6a21\u5757'",
        "module\n\x1b": r"'module\n\x1b'",
    }[name]
    assert output == f"=== Validating {displayed} ===\n"
    assert output.isascii()
    assert len(output.splitlines()) == 1
    assert "\x1b" not in output
    assert [cwd for _, cwd in recorder.calls] == [module, module]


@pytest.mark.parametrize("hook", CLI_HOOKS)
def test_cli_translates_native_execution_api_failure_without_phase_assumption(
    hook: str,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """A reached native execution API may fail after simulated child creation."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / ".tflint.hcl")
    assert terraform_hooks.main([hook]) == 0
    assert cli_commands
    cli_commands.clear()
    capsys.readouterr()
    failure = PermissionError(errno.EACCES, "private native reason", str(tmp_path))

    execution_calls: list[bool] = []

    def fail_execution(*_args: Any, **_kwargs: Any) -> Any:
        execution_calls.append(True)  # Model a call that may already have created its child.
        raise failure

    monkeypatch.setattr(subprocess, "run", fail_execution)
    assert terraform_hooks.main([hook]) == 1
    error = capsys.readouterr().err
    assert "Native validation tool execution failed for" in error
    assert "Cannot start" not in error
    assert "PermissionError" in error
    assert "private native reason" not in error and str(tmp_path) not in error
    assert "Traceback" not in error and len(error.splitlines()) == 1
    assert execution_calls == [True]
    with pytest.raises(terraform_hooks.ToolExecutionError) as caught:
        terraform_hooks.run_subprocess(["test-tool"], tmp_path)
    assert caught.value.__cause__ is failure


def test_injected_runner_errors_keep_their_existing_contract(tmp_path: Path) -> None:
    """A callback's own OSError is not mislabeled as a native subprocess failure."""
    write_file(tmp_path / "main.tf")
    recorder = CommandRecorder()
    assert (
        terraform_hooks.run_terraform_format(root=tmp_path, resolve=fake_binary, runner=recorder)
        == 0
    )
    assert recorder.calls
    failure = OSError(errno.EIO, "callback-owned error")

    def fail_callback(_command: Any, _cwd: Path) -> int:
        raise failure

    with pytest.raises(OSError) as caught:
        terraform_hooks.run_terraform_format(
            root=tmp_path, resolve=fake_binary, runner=fail_callback
        )
    assert caught.value is failure


def test_cli_does_not_translate_unrelated_resolver_oserror(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """An OS error outside the native execution API keeps its own contract."""
    write_file(tmp_path / "main.tf")
    assert terraform_hooks.main(["fmt"]) == 0
    assert cli_commands
    cli_commands.clear()
    capsys.readouterr()
    failure = OSError(errno.EIO, "resolver-owned failure")

    def fail_resolver(_name: str) -> str:
        raise failure

    monkeypatch.setattr(terraform_hooks.shutil, "which", fail_resolver)
    with pytest.raises(OSError) as caught:
        terraform_hooks.main(["fmt"])
    assert caught.value is failure
    assert cli_commands == []


def test_cli_help_documents_failures_without_a_launcher(
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Operator/developer help explains the changed validation outcomes."""
    with pytest.raises(SystemExit) as caught:
        terraform_hooks.main(["--help"])
    assert caught.value.code == 0
    help_text = capsys.readouterr().out
    for concept in (
        "partial discovery is never a skip",
        "no entry",
        "repair that cycle",
        "permissions and link target",
        "wrong-kind",
        "tool has started",
        "nonzero exit status is preserved",
    ):
        assert concept in help_text
    assert cli_commands == []


@pytest.mark.skipif(os.name != "nt", reason="Models Windows path flavour case folding")
def test_case_distinct_resolved_spelling_is_not_assumed_same_directory(
    tmp_path: Path,
    monkeypatch: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Model distinct canonical spellings, without claiming a native case-sensitive fixture."""
    write_file(tmp_path / "main.tf")
    candidate = tmp_path / "case-distinct"
    candidate.mkdir()
    original = Path.resolve
    different_spelling = Path(str(tmp_path).swapcase())
    assert different_spelling == tmp_path
    assert str(different_spelling) != str(tmp_path)

    resolved_candidates: list[Path] = []

    def resolve_distinct(path: Path, *args: Any, **kwargs: Any) -> Path:
        if path == candidate:
            resolved_candidates.append(path)
            return different_spelling
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_distinct)
    assert terraform_hooks.main(["fmt"]) == 0
    assert len(cli_commands) == 1
    assert candidate in resolved_candidates


@pytest.mark.parametrize("name", (".TFLINT.HCL", ".t\ufb02int.hcl"))
def test_tflint_requires_observed_exact_config_spelling(
    name: str,
    tmp_path: Path,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Native directory names distinguish wrong spelling from genuine absence."""
    write_file(tmp_path / "main.tf")
    config = tmp_path / ".tflint.hcl"
    write_file(config)
    assert terraform_hooks.main(["tflint"]) == 0
    assert len(cli_commands) == 2
    cli_commands.clear()
    capsys.readouterr()
    config.rename(tmp_path / name)
    assert name in [entry.name for entry in tmp_path.iterdir()]
    message = assert_cli_discovery_failure(
        "tflint",
        capsys,
        cli_commands,
        "Cannot inspect TFLint configuration spelling '.tflint.hcl': InvalidConfigurationError",
    )
    assert ascii(name) in message
    assert "expected exact spelling" in message
    assert "Restore" not in message


@pytest.mark.parametrize(
    "error_type,error_number",
    (
        (PermissionError, errno.EACCES),
        (FileNotFoundError, errno.ENOENT),
        (NotADirectoryError, errno.ENOTDIR),
    ),
)
def test_tflint_config_spelling_listing_error_blocks_use(
    error_type: type[OSError],
    error_number: int,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """A second required listing must not turn permission failure into absence."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / ".tflint.hcl")
    assert terraform_hooks.main(["tflint"]) == 0
    assert cli_commands
    cli_commands.clear()
    capsys.readouterr()
    selected: list[str] = []
    original_which = terraform_hooks.shutil.which
    original_iterdir = Path.iterdir
    failure = error_type(error_number, "private reason", str(tmp_path))

    def lookup(name: str) -> str:
        selected.append(name)
        result = original_which(name)
        assert isinstance(result, str)
        return result

    def deny_after_lookup(path: Path) -> Any:
        if path == tmp_path and selected:
            raise failure
        return original_iterdir(path)

    monkeypatch.setattr(terraform_hooks.shutil, "which", lookup)
    monkeypatch.setattr(Path, "iterdir", deny_after_lookup)
    message = assert_cli_discovery_failure(
        "tflint",
        capsys,
        cli_commands,
        f"Cannot inspect TFLint configuration spelling '.': {error_type.__name__}",
    )
    assert selected == ["tflint"]
    assert str(tmp_path) not in message and "private reason" not in message
    assert "Either restore" not in message
    assert "remove the `terraform-tflint` hook" not in message
    selected.clear()
    recorder = CommandRecorder()
    with pytest.raises(terraform_hooks.DiscoveryError) as caught:
        terraform_hooks.run_tflint(root=tmp_path, resolve=lookup, runner=recorder)
    assert caught.value.__cause__ is failure
    assert selected == ["tflint"] and recorder.calls == []


def test_tflint_does_not_use_config_without_observed_literal_entry(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Successful metadata alone cannot override the missing spelling witness."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / ".tflint.hcl")
    assert terraform_hooks.main(["tflint"]) == 0
    assert cli_commands
    cli_commands.clear()
    capsys.readouterr()
    selected: list[str] = []
    original_which = terraform_hooks.shutil.which
    original_iterdir = Path.iterdir

    def lookup(name: str) -> str:
        selected.append(name)
        result = original_which(name)
        assert isinstance(result, str)
        return result

    def hide_after_lookup(path: Path) -> Any:
        entries = original_iterdir(path)
        if path == tmp_path and selected:
            return (entry for entry in entries if entry.name != ".tflint.hcl")
        return entries

    monkeypatch.setattr(terraform_hooks.shutil, "which", lookup)
    monkeypatch.setattr(Path, "iterdir", hide_after_lookup)
    assert_cli_discovery_failure(
        "tflint",
        capsys,
        cli_commands,
        "InvalidConfigurationError (exact directory entry was not observed)",
    )
    assert selected == ["tflint"]


@pytest.mark.parametrize("hook", CLI_HOOKS)
@pytest.mark.parametrize("site", ("root", "candidate"))
@pytest.mark.parametrize("error_type", (RuntimeError, RecursionError, NotImplementedError))
def test_resolution_does_not_translate_unrelated_runtime_failures(
    hook: str,
    site: str,
    error_type: type[RuntimeError],
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Current native resolvers use OS failures; user/program errors keep identity."""
    write_file(tmp_path / "main.tf")
    write_file(tmp_path / ".tflint.hcl")
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    assert terraform_hooks.main([hook]) == 0
    assert cli_commands
    cli_commands.clear()
    capsys.readouterr()
    target = tmp_path if site == "root" else candidate
    original = Path.resolve
    failure = error_type("program-owned failure")

    def fail_target(path: Path, *args: Any, **kwargs: Any) -> Path:
        if path == target:
            raise failure
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fail_target)
    with pytest.raises(error_type) as caught:
        terraform_hooks.main([hook])
    assert caught.value is failure
    assert cli_commands == []
    assert capsys.readouterr().err == ""
    recorder = CommandRecorder()
    wrapper = {
        "fmt": terraform_hooks.run_terraform_format,
        "validate": terraform_hooks.run_terraform_validate,
        "tflint": terraform_hooks.run_tflint,
    }[hook]
    with pytest.raises(error_type) as direct:
        wrapper(root=tmp_path, resolve=fake_binary, runner=recorder)
    assert direct.value is failure
    assert recorder.calls == []


class ProgressOutput:
    """Record writes and inject either write failure without allowing forced flush."""

    def __init__(self, fail_at: int | None = None) -> None:
        self.writes: list[str] = []
        self.fail_at = fail_at
        self.failure = OSError(errno.EIO, "injected stdout failure")

    def write(self, message: str) -> int:
        """Record this write or raise the exact configured exception."""
        self.writes.append(message)
        if len(self.writes) == self.fail_at:
            raise self.failure
        return len(message)

    def flush(self) -> None:
        """Reject a flush that ordinary print would not request."""
        raise AssertionError("Progress must not force a stdout flush")


def invoke_progress_hook(hook: str, dispatched: bool, root: Path) -> Any:
    """Use the actual direct API or actual CLI dispatcher."""
    if dispatched:
        return terraform_hooks.main([hook])
    functions = {
        "fmt": terraform_hooks.run_terraform_format,
        "validate": terraform_hooks.run_terraform_validate,
        "tflint": terraform_hooks.run_tflint,
    }
    return functions[hook](root=root)


@pytest.mark.parametrize("hook", CLI_HOOKS)
@pytest.mark.parametrize("dispatched", (False, True))
def test_progress_preserves_stdout_and_host_logging(
    hook: str,
    dispatched: bool,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Skips use logging with current stdout and preserve the host logger configuration."""
    messages = {
        "fmt": "No Terraform format targets found; skipping terraform fmt.",
        "validate": (
            "No Terraform directories containing .tf or .tf.json files found; "
            "skipping terraform validate."
        ),
        "tflint": "No Terraform directories containing .tf or .tf.json files found; skipping TFLint.",
    }
    output = ProgressOutput()
    records: list[logging.LogRecord] = []
    original_handle = logging.Handler.handle
    root_logger = logging.getLogger()
    state = (
        root_logger.level,
        tuple(root_logger.handlers),
        tuple(root_logger.filters),
        root_logger.disabled,
    )

    def record_handle(handler: logging.Handler, record: logging.LogRecord) -> Any:
        records.append(record)
        return original_handle(handler, record)

    with monkeypatch.context() as patch:
        patch.setattr(terraform_hooks.sys, "stdout", output)
        patch.setattr(logging.Handler, "handle", record_handle)
        previous_disable = root_logger.manager.disable
        try:
            logging.disable(logging.CRITICAL)
            result = invoke_progress_hook(hook, dispatched, tmp_path)
            assert root_logger.manager.disable == logging.CRITICAL
        finally:
            logging.disable(previous_disable)

    assert result == 0
    assert output.writes == [messages[hook], "\n"]
    assert [(record.name, record.levelno, record.getMessage()) for record in records] == [
        (terraform_hooks.__name__, logging.INFO, messages[hook])
    ]
    assert (
        root_logger.level,
        tuple(root_logger.handlers),
        tuple(root_logger.filters),
        root_logger.disabled,
    ) == state
    assert cli_commands == []
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("dispatched", (False, True))
def test_validation_progress_precedes_runner_and_preserves_status(
    dispatched: bool,
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Safe relative progress precedes init and preserves its nonzero status."""
    module = tmp_path / "mod"
    write_file(module / "main.tf")
    calls: list[tuple[list[str], Path]] = []

    def stop_at_init(command: list[str], *, cwd: Path, **_options: Any) -> SimpleNamespace:
        output = capsys.readouterr()
        assert output.out == "=== Validating 'mod' ===\n"
        assert output.err == ""
        calls.append((command, cwd))
        return SimpleNamespace(returncode=29)

    monkeypatch.setattr(subprocess, "run", stop_at_init)
    assert invoke_progress_hook("validate", dispatched, tmp_path) == 29
    assert calls == [(["terraform-bin", "init", "-backend=false"], module)]
    assert cli_commands == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("hook", CLI_HOOKS)
@pytest.mark.parametrize("dispatched", (False, True))
@pytest.mark.parametrize("fail_at", (None, 1, 2))
def test_progress_preserves_none_stdout_and_write_errors(
    hook: str,
    dispatched: bool,
    fail_at: int | None,
    tmp_path: Path,
    monkeypatch: Any,
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """Progress keeps silent None stdout and exact message/newline write-error identity."""
    output = ProgressOutput(fail_at)
    with monkeypatch.context() as patch:
        patch.setattr(terraform_hooks.sys, "stdout", None if fail_at is None else output)
        if fail_at is None:
            assert invoke_progress_hook(hook, dispatched, tmp_path) == 0
            assert output.writes == []
        else:
            with pytest.raises(OSError) as observed:
                invoke_progress_hook(hook, dispatched, tmp_path)
            assert observed.value is output.failure
            assert len(output.writes) == fail_at
            if fail_at == 2:
                assert output.writes[1] == "\n"
    assert cli_commands == []


def test_tflint_exact_name_wins_over_coexisting_alias(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: CaptureFixture[str],
    cli_commands: list[tuple[list[str], Path]],
) -> None:
    """The observed literal file wins over a real alias regardless of enumeration order."""
    write_file(tmp_path / "main.tf")
    config = tmp_path / ".tflint.hcl"
    alias = tmp_path / ".t\ufb02int.hcl"
    write_file(config)
    write_file(alias)
    native_names = {entry.name for entry in tmp_path.iterdir()}
    if not {config.name, alias.name}.issubset(native_names):
        pytest.skip("Fixture filesystem does not retain both literal and Unicode config names")
    assert config.is_file()
    assert alias.is_file()

    original_iterdir = Path.iterdir
    original_which = terraform_hooks.shutil.which
    lookup_calls: list[str] = []
    observed_orders: list[tuple[str, ...]] = []
    ranks: dict[str, int] = {}

    def observe_lookup(name: str) -> Any:
        lookup_calls.append(name)
        return original_which(name)

    def order_actual_entries(path: Path) -> Any:
        entries = list(original_iterdir(path))
        if path == tmp_path and lookup_calls:
            entries.sort(key=lambda entry: ranks.get(entry.name, 2))
            observed_orders.append(tuple(entry.name for entry in entries if entry.name in ranks))
        yield from entries

    root = tmp_path.resolve()
    expected_commands = [
        (["tflint-bin", "--init"], root),
        (["tflint-bin", "--recursive", "--config", str(root / config.name)], root),
    ]
    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", order_actual_entries)
        patch.setattr(terraform_hooks.shutil, "which", observe_lookup)
        for order in ((config.name, alias.name), (alias.name, config.name)):
            ranks.clear()
            ranks.update({name: index for index, name in enumerate(order)})
            lookup_calls.clear()
            observed_orders.clear()
            cli_commands.clear()
            capsys.readouterr()
            assert terraform_hooks.main(["tflint"]) == 0, order
            assert lookup_calls == ["tflint"]
            assert observed_orders == [order]
            assert cli_commands == expected_commands
            assert capsys.readouterr().err == ""

    # Native alias-only rejection is independent of the ordered-listing adapter.
    config.unlink()
    assert alias.name in {entry.name for entry in tmp_path.iterdir()}
    cli_commands.clear()
    capsys.readouterr()
    message = assert_cli_discovery_failure(
        "tflint", capsys, cli_commands, "expected exact spelling"
    )
    assert ascii(alias.name) in message
