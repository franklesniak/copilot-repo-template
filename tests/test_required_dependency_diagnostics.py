"""Exercise dependency diagnostics for each independently retained production caller."""

from __future__ import annotations

import json
import os
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

from tests._pytest_compat import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
STARTUP_PATHS = (
    ".template-sync/scripts/validate_instruction_contracts.py",
    ".github/scripts/validate_instruction_profile.py",
    ".template-sync/scripts/materialize_downstream_adoption.py",
)
SUPPORT_PATH = ".github/scripts/instruction_contract_support.py"
INVALID_PATH = ".github/scripts/validate-placeholder-schema-examples.py"
ALL_PATHS = (*STARTUP_PATHS, SUPPORT_PATH, INVALID_PATH)
HOOK_COMMAND = "pre-commit run validate-template-placeholders-invalid-examples"

STARTUP_DRIVER = r"""
import builtins
import json
import runpy
import sys
from pathlib import Path

path = Path(sys.argv[1])
mode, failure = sys.argv[2:4]
arguments = sys.argv[4:]
if mode in {"executable", "executable-json"}:
    value = arguments.pop(0)
    sys.executable = json.loads(value) if mode == "executable-json" else value
    if mode == "executable-json":
        sys.stderr.reconfigure(encoding="ascii", errors="backslashreplace")
sys.path.insert(0, str(path.parent))
original_import = builtins.__import__

def controlled_import(name, *args, **kwargs):
    if name == "yaml" and failure == "missing":
        raise ModuleNotFoundError("controlled missing yaml", name="yaml")
    if name == "yaml" and failure == "unrelated":
        raise RuntimeError("controlled unrelated startup failure")
    if name in {"yaml", "jsonschema"} and failure == "both":
        raise ModuleNotFoundError("controlled missing dependency", name=name)
    if name == "jsonschema" and failure == "jsonschema":
        raise ModuleNotFoundError("controlled missing jsonschema", name=name)
    if name in {"validate_marker", "instruction_contract_core", "instruction_profile_migration"} and failure == "later":
        raise ModuleNotFoundError("controlled missing local module", name=name)
    return original_import(name, *args, **kwargs)

builtins.__import__ = controlled_import
if failure == "both":
    sys.modules["yaml"] = None
if failure in {"both", "jsonschema"}:
    sys.modules["jsonschema"] = None
sys.argv = [str(path), *arguments]
if mode == "library":
    try:
        runpy.run_path(str(path), run_name="dependency_library_control")
    except ModuleNotFoundError as error:
        assert error.name == "yaml"
        assert str(error) == "controlled missing yaml"
        print(json.dumps({"preserved": type(error).__name__}))
    else:
        raise AssertionError("Library import swallowed the missing dependency")
else:
    runpy.run_path(str(path), run_name="__main__")
"""

DEFERRED_DRIVER = r"""
import builtins
import json
import runpy
import sys
from pathlib import Path

path = Path(sys.argv[1])
route, failure, target = sys.argv[2:5]
sys.path.insert(0, str(path.parent))
namespace = runpy.run_path(str(path), run_name="dependency_deferred_control")
root = path.parents[2]
if len(sys.argv) > 5:
    sys.executable = json.loads(sys.argv[5])
original_import = builtins.__import__
injected = (ModuleNotFoundError("controlled missing jsonschema", name="jsonschema")
            if failure == "missing" else RuntimeError("controlled unrelated deferred failure"))

def controlled_import(name, *args, **kwargs):
    if name == "jsonschema":
        raise injected
    return original_import(name, *args, **kwargs)

builtins.__import__ = controlled_import
sys.modules.pop("jsonschema", None)
# importlib bypasses __import__ for the primary module lookup.
if route != "materializer":
    original_import_module = namespace["importlib"].import_module
    def controlled_import_module(name, *args, **kwargs):
        if name == "jsonschema":
            raise injected
        return original_import_module(name, *args, **kwargs)
    namespace["importlib"].import_module = controlled_import_module

try:
    if route == "shared":
        namespace["validate_schema"]({}, {}, root / "document.json", root)
    elif route == "materializer":
        namespace["render_workflow_contract"](root, (), {"github-actions"})
    else:
        selected = root if target == "own" else (root / "external" if target == "external" else None)
        namespace["import_jsonschema_validator"](selected)
except Exception as error:
    if failure == "unrelated":
        assert error is injected
    else:
        expected = (namespace["MaterializationError"] if route == "materializer"
                    else namespace["TemplateSyncMaterializationError"] if route == "shared"
                    else namespace["PlaceholderExampleValidationError"])
        assert type(error) is expected
        assert error.__cause__ is injected
    print(json.dumps({"type": type(error).__name__, "message": str(error)}))
else:
    raise AssertionError("Missing or unrelated dependency failure was swallowed")
"""


@pytest.fixture(scope="module")
def script_tree(tmp_path_factory: Any) -> Path:
    """Copy present script closures without requiring deliberately omitted modules."""
    root: Path = tmp_path_factory.mktemp("required-dependency-scripts")
    for relative in (".github/scripts", ".template-sync/scripts"):
        if (REPO_ROOT / relative).is_dir():
            shutil.copytree(
                REPO_ROOT / relative,
                root / relative,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
    if (REPO_ROOT / ".pre-commit-config.yaml").is_file():
        shutil.copyfile(REPO_ROOT / ".pre-commit-config.yaml", root / ".pre-commit-config.yaml")
    return root


def _require_path(relative: str) -> Path:
    """Skip only a test whose own module-controlled input is deliberately absent."""
    path = REPO_ROOT / relative
    if not path.exists():
        pytest.skip(f"Module selection omits {relative}")
    assert path.is_file(), f"Expected a regular input file: {relative}"
    return path


def _script(root: Path, relative: str) -> Path:
    """A retained caller must also have been copied into its test fixture."""
    _require_path(relative)
    path = root / relative
    assert path.is_file(), f"Retained caller missing from fixture: {relative}"
    return path


def _requirement(declarations: object, distribution: str) -> str:
    """Select one owned declaration; malformed present declarations are failures."""
    assert isinstance(declarations, list)
    assert all(isinstance(item, str) for item in declarations)
    matches: list[str] = []
    for declaration in declarations:
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)(.*)", declaration)
        assert match is not None, f"Malformed dependency declaration: {declaration!r}"
        name = re.sub(r"[-_.]+", "-", match[1]).casefold()
        if name == distribution.casefold():
            assert match[2].startswith(("==", ">=")), declaration
            assert re.fullmatch(r"(?:==|>=)\d+(?:\.\d+)*", match[2]), declaration
            matches.append(declaration)
    if not matches:
        pytest.skip(f"Module selection omits the {distribution} declaration")
    assert len(matches) == 1, f"Ambiguous {distribution} declarations: {matches}"
    return matches[0]


def _declared_requirement(relative: str, distribution: str) -> str:
    """Read the profile hook's own pin or the common development requirement."""
    if relative == STARTUP_PATHS[1] and distribution == "PyYAML":
        import yaml  # type: ignore[import-untyped]

        config = yaml.safe_load(
            _require_path(".pre-commit-config.yaml").read_text(encoding="utf-8")
        )
        assert isinstance(config, dict) and isinstance(config["repos"], list)
        hooks = []
        for repository in config["repos"]:
            assert isinstance(repository, dict) and isinstance(repository["hooks"], list)
            for hook in repository["hooks"]:
                assert isinstance(hook, dict) and isinstance(hook["id"], str)
                if hook["id"] == "validate-instruction-profile":
                    hooks.append(hook)
        if not hooks:
            pytest.skip("Module selection omits the profile hook declaration")
        assert len(hooks) == 1, "Ambiguous profile hook declarations"
        return _requirement(hooks[0]["additional_dependencies"], distribution)
    project = tomllib.loads(_require_path("pyproject.toml").read_text(encoding="utf-8"))
    return _requirement(project["project"]["optional-dependencies"]["dev"], distribution)


def _write_default_invalid_hook(root: Path) -> None:
    """Build a known default from its declaration, independent of the recovery predicate."""
    _require_path(".pre-commit-config.yaml")
    hook = {
        "id": "validate-template-placeholders-invalid-examples",
        "entry": "python .github/scripts/validate-placeholder-schema-examples.py",
        "language": "python",
        "additional_dependencies": [_declared_requirement(INVALID_PATH, "jsonschema")],
        "pass_filenames": False,
        "always_run": True,
    }
    config = {"repos": [{"repo": "local", "hooks": [hook]}]}
    (root / ".pre-commit-config.yaml").write_text(json.dumps(config), encoding="utf-8")


def _run_driver(driver: str, script: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run a bounded fresh interpreter with no inherited Python startup configuration."""
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONSTARTUP", None)
    return subprocess.run(
        [sys.executable, "-B", "-c", driver, str(script), *arguments],
        cwd=script.parents[2],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        check=False,
        timeout=30,
    )


def _assert_remedy(message: str, requirement: str) -> None:
    """Check distribution, version, actual interpreter and same-environment recovery."""
    assert requirement in message
    assert sys.executable in message
    assert "-m" in message and "pip" in message
    assert "install" in message and "--upgrade" in message
    assert "externally managed" in message
    assert "virtual environment" in message
    assert "that environment's Python for both installation and this command" in message
    final_argument = f"'{requirement}'" if sys.platform == "win32" else shlex.quote(requirement)
    assert message.rstrip("\r\n").endswith(final_argument)


@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_startup_missing_yaml_is_one_domain_line(script_tree: Path, relative: str) -> None:
    """Each direct entrypoint diagnoses its first unavailable import without a traceback."""
    script = _script(script_tree, relative)
    requirement = _declared_requirement(relative, "PyYAML")
    result = _run_driver(STARTUP_DRIVER, script, "main", "missing", "--help")
    assert result.returncode == 1, result.stderr
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith(f"ERROR: {Path(relative).name} requires PyYAML (import yaml).")
    assert "Traceback" not in result.stderr
    _assert_remedy(result.stderr, requirement)
    assert "pre-commit" not in result.stderr


@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_startup_library_import_preserves_missing_yaml(script_tree: Path, relative: str) -> None:
    """Library imports propagate the original missing-module exception without output."""
    result = _run_driver(STARTUP_DRIVER, _script(script_tree, relative), "library", "missing")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert json.loads(result.stdout) == {"preserved": "ModuleNotFoundError"}


@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_startup_unrelated_error_is_not_dependency_diagnostic(
    script_tree: Path, relative: str
) -> None:
    """Unexpected initialization failures retain their normal exception behavior."""
    result = _run_driver(
        STARTUP_DRIVER, _script(script_tree, relative), "main", "unrelated", "--help"
    )
    assert result.returncode == 1
    assert "RuntimeError: controlled unrelated startup failure" in result.stderr
    assert "Traceback" in result.stderr
    assert "requires PyYAML" not in result.stderr


@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_later_import_error_is_not_attributed_to_yaml(script_tree: Path, relative: str) -> None:
    """A broken local module after the guard retains its actual import failure."""
    result = _run_driver(STARTUP_DRIVER, _script(script_tree, relative), "main", "later", "--help")
    assert result.returncode == 1
    assert "ModuleNotFoundError: controlled missing local module" in result.stderr
    assert "Traceback" in result.stderr
    assert "requires PyYAML" not in result.stderr


@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_startup_positive_control_reaches_help(script_tree: Path, relative: str) -> None:
    """Installed dependencies still allow every original help path."""
    result = _run_driver(
        STARTUP_DRIVER, _script(script_tree, relative), "main", "present", "--help"
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "usage:" in result.stdout.lower()


@pytest.mark.parametrize(
    ("route", "relative", "domain"),
    (
        ("shared", SUPPORT_PATH, "TemplateSyncMaterializationError"),
        ("invalid", INVALID_PATH, "PlaceholderExampleValidationError"),
        ("materializer", STARTUP_PATHS[2], "MaterializationError"),
    ),
)
@pytest.mark.parametrize("failure", ("missing", "unrelated"))
def test_deferred_failure_preserves_domain_and_cause(
    script_tree: Path, route: str, relative: str, domain: str, failure: str
) -> None:
    """Only import failures get a contextual remedy; arbitrary failures propagate."""
    script = _script(script_tree, relative)
    requirement = _declared_requirement(relative, "jsonschema") if failure == "missing" else None
    if (
        route == "invalid"
        and failure == "missing"
        and (script_tree / ".pre-commit-config.yaml").is_file()
    ):
        _write_default_invalid_hook(script_tree)
    result = _run_driver(DEFERRED_DRIVER, script, route, failure, "own")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    if failure == "unrelated":
        assert payload == {
            "type": "RuntimeError",
            "message": "controlled unrelated deferred failure",
        }
    else:
        assert payload["type"] == domain
        assert requirement is not None
        _assert_remedy(payload["message"], requirement)
        if route != "invalid":
            assert "pre-commit" not in payload["message"]
        elif (script_tree / ".pre-commit-config.yaml").is_file():
            assert HOOK_COMMAND in payload["message"]


@pytest.mark.parametrize("target", ("external", "unknown"))
def test_invalid_external_or_unknown_target_has_no_hook_advice(
    script_tree: Path, target: str
) -> None:
    """A tool bundle's hook does not establish one in a different validation target."""
    script = _script(script_tree, INVALID_PATH)
    requirement = _declared_requirement(INVALID_PATH, "jsonschema")
    result = _run_driver(DEFERRED_DRIVER, script, "invalid", "missing", target)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    _assert_remedy(payload["message"], requirement)
    assert "pre-commit" not in payload["message"]


def test_invalid_without_hook_configuration_has_no_hook_advice(tmp_path: Path) -> None:
    """The independently usable stdlib script does not invent a missing hook file."""
    script = tmp_path / INVALID_PATH
    script.parent.mkdir(parents=True)
    shutil.copyfile(_require_path(INVALID_PATH), script)
    result = _run_driver(DEFERRED_DRIVER, script, "invalid", "missing", "own")
    assert result.returncode == 0, result.stderr
    assert "pre-commit" not in json.loads(result.stdout)["message"]


def test_invalid_help_needs_no_third_party_packages(tmp_path: Path) -> None:
    """An isolated invalid-example copy reaches help with both dependencies unavailable."""
    script = tmp_path / INVALID_PATH
    script.parent.mkdir(parents=True)
    shutil.copyfile(_require_path(INVALID_PATH), script)
    result = _run_driver(STARTUP_DRIVER, script, "main", "both", "--help")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "usage:" in result.stdout.lower()
    help_text = " ".join(result.stdout.split())
    assert "literal jsonschema>=4.18.0 dependency" in help_text
    assert "Customized hooks can remain valid" in help_text


def test_invalid_external_target_cli_keeps_one_line(tmp_path: Path) -> None:
    """The supported external-root CLI fails at its deferred import without hook advice."""
    script = tmp_path / INVALID_PATH
    script.parent.mkdir(parents=True)
    shutil.copyfile(_require_path(INVALID_PATH), script)
    external = tmp_path / "external"
    external.mkdir()
    result = _run_driver(STARTUP_DRIVER, script, "main", "both", "--repo-root", str(external))
    assert result.returncode == 1, result.stderr
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    _assert_remedy(result.stderr, _declared_requirement(INVALID_PATH, "jsonschema"))
    assert "pre-commit" not in result.stderr


@pytest.fixture
def invalid_hook_tree(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """Load an isolated stdlib script with a known independent default hook configuration."""
    script = tmp_path / INVALID_PATH
    script.parent.mkdir(parents=True)
    shutil.copyfile(_require_path(INVALID_PATH), script)
    _write_default_invalid_hook(tmp_path)
    return tmp_path, runpy.run_path(str(script), run_name="invalid_hook_control")


@pytest.mark.parametrize(
    "change",
    (
        "entry",
        "language",
        "dependency",
        "pinned-dependency",
        "spaced-dependency",
        "case-dependency",
        "marked-dependency",
        "arguments",
        "filenames",
        "not-always",
        "manual-stage",
        "inherited-manual-stage",
        "foreign-repository",
        "different-id",
    ),
)
def test_customized_hook_does_not_get_default_remedy(
    invalid_hook_tree: tuple[Path, dict[str, Any]], change: str
) -> None:
    """Custom definitions omit automatic advice without declaring the hook unusable."""
    import yaml  # type: ignore[import-untyped]

    root, namespace = invalid_hook_tree
    path = root / ".pre-commit-config.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    repository = next(
        item
        for item in config["repos"]
        if item.get("repo") == "local"
        and any(
            hook["id"] == "validate-template-placeholders-invalid-examples"
            for hook in item["hooks"]
        )
    )
    hook = repository["hooks"][0]
    requirement = _declared_requirement(INVALID_PATH, "jsonschema")
    changes: dict[str, tuple[str, object]] = {
        "entry": ("entry", "python different.py"),
        "language": ("language", "system"),
        "dependency": ("additional_dependencies", []),
        "pinned-dependency": ("additional_dependencies", [requirement.replace(">=", "==", 1)]),
        "spaced-dependency": ("additional_dependencies", [requirement.replace(">=", " >=", 1)]),
        "case-dependency": (
            "additional_dependencies",
            [requirement.replace("jsonschema", "JSONSchema", 1)],
        ),
        "marked-dependency": (
            "additional_dependencies",
            [requirement + '; python_version < "3.0"'],
        ),
        "arguments": ("args", ["--schema", "other.json"]),
        "filenames": ("pass_filenames", True),
        "not-always": ("always_run", False),
        "manual-stage": ("stages", ["manual"]),
        "different-id": ("id", "another-hook"),
    }
    if change in changes:
        field, value = changes[change]
        hook[field] = value
    elif change == "inherited-manual-stage":
        config["default_stages"] = ["manual"]
    else:
        repository["repo"] = "https://example.invalid/foreign"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert namespace["retains_invalid_examples_hook"](root) is False
    result = _run_driver(DEFERRED_DRIVER, root / INVALID_PATH, "invalid", "missing", "own")
    assert result.returncode == 0, result.stderr
    message = json.loads(result.stdout)["message"]
    _assert_remedy(message, requirement)
    assert "pre-commit" not in message


@pytest.mark.parametrize("stages", (None, ["pre-commit"], ["commit"]))
def test_retained_default_hook_gets_applicable_remedy(
    invalid_hook_tree: tuple[Path, dict[str, Any]], stages: list[str] | None
) -> None:
    """Default stages and the pinned pre-commit version's legacy stage remain supported."""
    import yaml  # type: ignore[import-untyped]

    root, namespace = invalid_hook_tree
    path = root / ".pre-commit-config.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    for repository in config["repos"]:
        for hook in repository["hooks"]:
            if (
                hook["id"] == "validate-template-placeholders-invalid-examples"
                and stages is not None
            ):
                hook["stages"] = stages
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert namespace["retains_invalid_examples_hook"](root) is True


@pytest.mark.parametrize(
    "content",
    (b"repos: [", b"\xff", b"[]", b"repos: {}", b" " * (128 * 1024 + 1)),
)
def test_unusable_hook_configuration_omits_optional_advice(
    invalid_hook_tree: tuple[Path, dict[str, Any]], content: bytes
) -> None:
    """Malformed, wrongly typed, undecodable and oversized configuration cannot hide recovery."""
    root, namespace = invalid_hook_tree
    (root / ".pre-commit-config.yaml").write_bytes(content)
    assert namespace["retains_invalid_examples_hook"](root) is False


@pytest.mark.parametrize("failure", ("permission", "unexpected"))
def test_hook_read_failure_preserves_its_meaning(
    invalid_hook_tree: tuple[Path, dict[str, Any]], monkeypatch: Any, failure: str
) -> None:
    """Hook inspection returns False for OSError and propagates unexpected read failures."""
    root, namespace = invalid_hook_tree
    original_open = Path.open

    def denied(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == root / ".pre-commit-config.yaml":
            if failure == "unexpected":
                raise RuntimeError("controlled unrelated hook failure")
            raise PermissionError("controlled hook read refusal")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    if failure == "permission":
        assert namespace["retains_invalid_examples_hook"](root) is False
    else:
        with pytest.raises(RuntimeError, match="controlled unrelated hook failure"):
            namespace["retains_invalid_examples_hook"](root)


def test_symlink_hook_configuration_is_not_read(
    invalid_hook_tree: tuple[Path, dict[str, Any]],
) -> None:
    """A linked optional configuration is rejected while its target remains intact."""
    root, namespace = invalid_hook_tree
    path = root / ".pre-commit-config.yaml"
    target = root / "ordinary-hook-config.yaml"
    path.rename(target)
    original = target.read_bytes()
    try:
        path.symlink_to(target)
    except OSError as error:
        pytest.skip(f"Native fixture symlinks unavailable: {type(error).__name__}")
    assert path.is_symlink()
    assert namespace["retains_invalid_examples_hook"](root) is False
    assert target.read_bytes() == original


def test_optional_hook_inspection_needs_no_yaml(
    invalid_hook_tree: tuple[Path, dict[str, Any]],
) -> None:
    """Missing optional YAML support does not replace the required dependency's diagnostic."""
    root, _namespace = invalid_hook_tree
    result = _run_driver(STARTUP_DRIVER, root / INVALID_PATH, "main", "both")
    assert result.returncode == 1, result.stderr
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    _assert_remedy(result.stderr, _declared_requirement(INVALID_PATH, "jsonschema"))
    assert "Traceback" not in result.stderr
    assert "pre-commit" not in result.stderr
    assert "PyYAML" not in result.stderr


@pytest.mark.parametrize(
    "feature",
    [
        "loader",
        "loader-class",
        "registry",
        "integer",
        "integer-callable",
        "registration",
        "load",
        "constructor",
        "exception",
        "exception-callable",
        "exception-family",
        "registration-runtime",
    ],
)
def test_optional_hook_missing_yaml_feature_is_unavailable(
    invalid_hook_tree: tuple[Path, dict[str, Any]], monkeypatch: Any, caplog: Any, feature: str
) -> None:
    """Missing optional features refuse advice; the same complete fake remains usable."""
    import types

    import yaml  # type: ignore[import-untyped]

    root, namespace = invalid_hook_tree
    inspect_hook = namespace["retains_invalid_examples_hook"]
    caplog.set_level("DEBUG", logger=inspect_hook.__module__)
    assert inspect_hook(root) is True
    loads: list[str] = []

    def observed_load(text: str, **kwargs: Any) -> Any:
        loads.append(text)
        return yaml.load(text, **kwargs)

    constructors = yaml.SafeLoader.yaml_constructors.copy()
    loader = type("ControlledLoader", (yaml.SafeLoader,), {"yaml_constructors": constructors})
    fake = types.SimpleNamespace(
        YAMLError=yaml.YAMLError,
        safe_load=yaml.safe_load,
        load=observed_load,
        SafeLoader=loader,
        constructor=types.SimpleNamespace(ConstructorError=yaml.constructor.ConstructorError),
    )
    with monkeypatch.context() as module_patch:
        module_patch.setitem(sys.modules, "yaml", fake)
        assert inspect_hook(root) is True
        assert len(loads) == 1
        with monkeypatch.context() as patch:
            if feature == "loader":
                patch.delattr(fake, "SafeLoader")
            elif feature == "loader-class":
                patch.setattr(fake, "SafeLoader", None)
            elif feature == "registry":
                patch.setattr(fake, "SafeLoader", type("UnavailableRegistryLoader", (), {}))
            elif feature == "integer":
                patch.delitem(constructors, "tag:yaml.org,2002:int")
            elif feature == "integer-callable":
                patch.setitem(constructors, "tag:yaml.org,2002:int", None)
            elif feature == "registration":
                patch.setattr(loader, "add_constructor", None)
            elif feature == "load":
                patch.setattr(fake, "load", None)
            elif feature == "constructor":
                patch.delattr(fake, "constructor")
            elif feature == "exception":
                patch.delattr(fake.constructor, "ConstructorError")
            elif feature == "exception-callable":
                patch.setattr(fake.constructor, "ConstructorError", None)
            elif feature == "exception-family":
                patch.setattr(fake.constructor, "ConstructorError", RuntimeError)
            else:

                def unexpected_registration(*_args: Any, **_kwargs: Any) -> None:
                    raise RuntimeError("controlled unexpected registration failure")

                patch.setattr(loader, "add_constructor", unexpected_registration)
            if feature == "registration-runtime":
                with pytest.raises(
                    RuntimeError, match="controlled unexpected registration failure"
                ):
                    inspect_hook(root)
            else:
                assert inspect_hook(root) is False
            assert len(loads) == 1
            records = [
                record
                for record in caplog.records
                if record.name == inspect_hook.__module__
                and record.getMessage().startswith("Optional YAML features are unavailable")
            ]
            expected = feature not in {
                "integer-callable",
                "load",
                "exception-family",
                "registration-runtime",
            }
            assert len(records) == int(expected)
            if expected:
                record = records[0]
                assert record.exc_info is not None and record.exc_info[1] is not None
                cause = record.exc_info[1]
                assert record.args[1] is cause
                assert (
                    type(cause).__name__ in record.getMessage()
                    and str(cause) in record.getMessage()
                )
        assert inspect_hook(root) is True
        assert len(loads) == 2
    assert inspect_hook(root) is True


def test_default_invalid_example_cli_offers_retained_hook(
    invalid_hook_tree: tuple[Path, dict[str, Any]],
) -> None:
    """The real no-argument command preserves eligible advice with only jsonschema absent."""
    root, _namespace = invalid_hook_tree
    result = _run_driver(STARTUP_DRIVER, root / INVALID_PATH, "main", "jsonschema")
    assert result.returncode == 1, result.stderr
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert "Traceback" not in result.stderr
    _assert_remedy(result.stderr, _declared_requirement(INVALID_PATH, "jsonschema"))
    assert f"`{HOOK_COMMAND}`" in result.stderr


@pytest.mark.parametrize("custom", ("schema", "examples"))
def test_custom_invalid_example_inputs_do_not_offer_default_hook(
    invalid_hook_tree: tuple[Path, dict[str, Any]], monkeypatch: Any, custom: str
) -> None:
    """A default hook does not reproduce a failed validation of custom inputs."""
    root, namespace = invalid_hook_tree
    injected = ModuleNotFoundError("controlled missing jsonschema", name="jsonschema")
    original_import = namespace["importlib"].import_module

    def unavailable(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "jsonschema":
            raise injected
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(namespace["importlib"], "import_module", unavailable)
    schema = root / ("custom.json" if custom == "schema" else namespace["DEFAULT_SCHEMA_PATH"])
    examples = root / (
        "custom-examples" if custom == "examples" else namespace["DEFAULT_INVALID_EXAMPLES_DIR"]
    )
    with pytest.raises(namespace["PlaceholderExampleValidationError"]) as caught:
        namespace["validate_invalid_examples"](
            repo_root=root, schema_path=schema, examples_dir=examples
        )
    assert caught.value.__cause__ is injected
    _assert_remedy(str(caught.value), _declared_requirement(INVALID_PATH, "jsonschema"))
    assert "pre-commit" not in str(caught.value)


def test_successful_validation_never_inspects_hook_configuration(
    invalid_hook_tree: tuple[Path, dict[str, Any]], monkeypatch: Any
) -> None:
    """The recovery helper has no effect on an installed validator's successful path."""
    _root, namespace = invalid_hook_tree
    _require_path(namespace["DEFAULT_SCHEMA_PATH"])
    if not (REPO_ROOT / namespace["DEFAULT_INVALID_EXAMPLES_DIR"]).exists():
        pytest.skip("Module selection omits the default invalid examples")
    assert (REPO_ROOT / namespace["DEFAULT_INVALID_EXAMPLES_DIR"]).is_dir()

    def forbidden(_path: Path) -> bool:
        raise AssertionError("Successful validation consulted optional recovery configuration")

    monkeypatch.setitem(
        namespace["import_jsonschema_validator"].__globals__,
        "retains_invalid_examples_hook",
        forbidden,
    )
    assert (
        namespace["validate_invalid_examples"](
            repo_root=REPO_ROOT,
            schema_path=REPO_ROOT / namespace["DEFAULT_SCHEMA_PATH"],
            examples_dir=REPO_ROOT / namespace["DEFAULT_INVALID_EXAMPLES_DIR"],
        )
        == ()
    )


RENDER_DRIVER = r"""
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

path = Path(sys.argv[1])
sys.path.insert(0, str(path.parent))
namespace = runpy.run_path(str(path), run_name="dependency_render_control")
render = namespace["_dependency_install_command"]
stderr_mode = len(sys.argv) > 5 and sys.argv[5] == "stderr"
executable = json.loads(sys.argv[3]) if stderr_mode else sys.argv[3]
render.__globals__["sys"] = SimpleNamespace(platform=sys.argv[2], executable=executable)
rendered = render(sys.argv[4])
if stderr_mode:
    sys.stderr.reconfigure(encoding="ascii", errors="backslashreplace")
    print(rendered, file=sys.stderr)
else:
    print(json.dumps(rendered))
"""


@pytest.mark.parametrize("relative", ALL_PATHS)
def test_posix_command_preserves_invoking_interpreter_and_requirement(
    script_tree: Path, relative: str
) -> None:
    """Shell parsing preserves spaces, apostrophes and metacharacters as literal arguments."""
    executable = "/tmp/Python O'Brien $shell;control/python"
    requirement = "jsonschema>=4.18.0"
    result = _run_driver(
        RENDER_DRIVER, _script(script_tree, relative), "linux", executable, requirement
    )
    assert result.returncode == 0, result.stderr
    rendered = json.loads(result.stdout)
    label, command = rendered.split(": ", 1)
    assert label == "POSIX shell"
    assert shlex.split(command) == [executable, "-m", "pip", "install", "--upgrade", requirement]


IMPORT_PRESERVATION_DRIVER = r"""
import builtins
import importlib
import json
import runpy
import sys
from pathlib import Path

path = Path(sys.argv[1])
route, mode, failure, note = sys.argv[2:6]
sys.path.insert(0, str(path.parent))
namespace = None if route == "startup" else runpy.run_path(str(path), run_name="deferred_import_control")
module = "yaml" if route == "startup" else "jsonschema"
if failure == "internal":
    injected = ModuleNotFoundError("controlled internal import failure", name=module + ".internal")
elif failure == "named":
    injected = ImportError("controlled named import failure", name=module)
elif failure == "unknown":
    injected = ImportError("controlled unnamed import failure")
else:
    injected = ModuleNotFoundError("controlled companion failure", name="owned_missing_companion")
cause = ValueError("controlled original cause")
injected.__cause__ = cause
injected.add_note("original controlled note")
original_name, original_args = injected.name, injected.args
original_import = builtins.__import__
original_import_module = importlib.import_module

def controlled_import(name, *args, **kwargs):
    if name == module:
        raise injected
    return original_import(name, *args, **kwargs)

def controlled_import_module(name, *args, **kwargs):
    if name == module:
        raise injected
    return original_import_module(name, *args, **kwargs)

builtins.__import__ = controlled_import
importlib.import_module = controlled_import_module
try:
    if route == "startup":
        runpy.run_path(str(path), run_name="library_control" if mode == "library" else "__main__")
    else:
        root = path.parents[2]
        if route == "shared":
            namespace["validate_schema"]({}, {}, root / "document.json", root)
        elif route == "invalid":
            namespace["import_jsonschema_validator"](None)
        else:
            namespace["render_workflow_contract"](root, (), {"github-actions"})
except ImportError as error:
    if mode == "uncaught":
        # Scope the injected failure to the import, not interpreter exception rendering.
        builtins.__import__ = original_import
        importlib.import_module = original_import_module
        raise
    assert error is injected
    assert error.name == original_name and error.args == original_args
    assert error.__cause__ is cause
    expected = ["original controlled note"]
    if route != "startup" or mode != "library":
        expected.append(note)
    assert error.__notes__ == expected, error.__notes__
    frames = []
    traceback = error.__traceback__
    while traceback is not None:
        frames.append(traceback.tb_frame.f_code.co_name)
        traceback = traceback.tb_next
    assert "controlled_import" in frames or "controlled_import_module" in frames
    print(json.dumps({"preserved": type(error).__name__, "notes": error.__notes__}))
else:
    raise AssertionError("Import failure disappeared")
"""


def _import_note(
    relative: str, distribution: str, context: str, dependency: str = "jsonschema"
) -> str:
    """Use the owning declaration and controlled import as the external note contract."""
    requirement = _declared_requirement(relative, distribution)
    if distribution == "jsonschema" and relative in {SUPPORT_PATH, INVALID_PATH}:
        return (
            f"{context} could not load the required {requirement} "
            f"dependency bundle while importing {dependency}."
        )
    module = "yaml" if distribution == "PyYAML" else "jsonschema"
    return f"{context} could not load required {requirement} (import {module})."


@pytest.mark.parametrize("relative", STARTUP_PATHS)
@pytest.mark.parametrize("mode", ("main", "library"))
@pytest.mark.parametrize("failure", ("internal", "named", "unknown", "companion"))
def test_startup_import_failures_keep_original_objects_and_context(
    script_tree: Path, relative: str, mode: str, failure: str
) -> None:
    """Broken imports stay distinct from absence and library objects remain untouched."""
    note = _import_note(relative, "PyYAML", Path(relative).name)
    result = _run_driver(
        IMPORT_PRESERVATION_DRIVER,
        _script(script_tree, relative),
        "startup",
        mode,
        failure,
        note,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    payload = json.loads(result.stdout)
    assert payload["notes"] == (
        ["original controlled note"] if mode == "library" else ["original controlled note", note]
    )


@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_direct_broken_import_keeps_traceback_and_context(script_tree: Path, relative: str) -> None:
    """The actual uncaught command exposes its original import failure and caller note."""
    note = _import_note(relative, "PyYAML", Path(relative).name)
    result = _run_driver(
        IMPORT_PRESERVATION_DRIVER,
        _script(script_tree, relative),
        "startup",
        "uncaught",
        "internal",
        note,
    )
    assert result.returncode == 1
    assert not result.stdout
    assert "Traceback" in result.stderr
    assert "ModuleNotFoundError: controlled internal import failure" in result.stderr
    assert note in result.stderr
    assert "Install or upgrade" not in result.stderr


@pytest.mark.parametrize(
    ("route", "relative", "context"),
    (
        ("shared", SUPPORT_PATH, "Instruction schema validation"),
        ("invalid", INVALID_PATH, "Invalid placeholder example validation"),
        ("materializer", STARTUP_PATHS[2], "Workflow contract rendering"),
    ),
)
@pytest.mark.parametrize("failure", ("internal", "named", "unknown", "companion"))
def test_deferred_import_failures_keep_original_objects_and_context(
    script_tree: Path, route: str, relative: str, context: str, failure: str
) -> None:
    """Keep each caller's required boundary and the original cause, traceback and notes."""
    note = _import_note(relative, "jsonschema", context)
    result = _run_driver(
        REQUIRED_BUNDLE_DRIVER if route in {"shared", "invalid"} else IMPORT_PRESERVATION_DRIVER,
        _script(script_tree, relative),
        route,
        "jsonschema" if route in {"shared", "invalid"} else "function",
        failure,
        note,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    assert json.loads(result.stdout)["notes"] == ["original controlled note", note]


REQUIRED_BUNDLE_DRIVER = r"""
import importlib
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

path = Path(sys.argv[1])
route, target, failure, note = sys.argv[2:6]
sys.path.insert(0, str(path.parent))
namespace = runpy.run_path(str(path), run_name="required_bundle_control")
if len(sys.argv) > 6:
    sys.executable = json.loads(sys.argv[6])
if failure == "internal":
    injected = ModuleNotFoundError("controlled internal import failure", name=target + ".internal")
elif failure == "named":
    injected = ImportError("controlled named import failure", name=target)
elif failure == "cross-named":
    injected = ImportError(
        "controlled cross-named import failure",
        name="referencing.exceptions" if target == "jsonschema" else "jsonschema",
    )
elif failure == "unknown":
    injected = ImportError("controlled unnamed import failure")
elif failure == "companion":
    injected = ModuleNotFoundError("controlled companion failure", name="owned_missing_companion")
elif failure == "transitive":
    injected = ModuleNotFoundError("controlled transitive failure", name="referencing.jsonschema")
elif failure == "primary":
    injected = ModuleNotFoundError("controlled primary failure", name="jsonschema")
else:
    injected = ModuleNotFoundError("controlled absent import", name=target)
cause = ValueError("controlled original cause")
injected.__cause__ = cause
injected.add_note("original controlled note")
original_name, original_args = injected.name, injected.args
state = {"validation_calls": 0, "tail": None, "attempts": []}
class UnexpectedSchemaError(Exception):
    pass
class TripwireValidator:
    def __init__(self, schema, *, registry):
        state["validation_calls"] += 1
        raise AssertionError("Validator construction reached before dependency resolution")
    @classmethod
    def check_schema(cls, schema):
        state["validation_calls"] += 1
        raise AssertionError("Schema check reached before dependency resolution")
fake = SimpleNamespace(
    Draft202012Validator=TripwireValidator,
    exceptions=SimpleNamespace(SchemaError=UnexpectedSchemaError),
)
known = {"jsonschema", "referencing", "referencing.jsonschema", "referencing.exceptions"}
original_import = importlib.import_module
def controlled_import(name, *args, **kwargs):
    if name in known:
        state["attempts"].append(name)
    if name == target:
        try:
            raise injected
        except ImportError as error:
            state["tail"] = error.__traceback__
            raise
    if name == "jsonschema":
        return fake
    return original_import(name, *args, **kwargs)
importlib.import_module = controlled_import
domain = namespace["TemplateSyncMaterializationError" if route == "shared" else "PlaceholderExampleValidationError"]
try:
    root = path.parents[2]
    if route == "shared":
        namespace["validate_schema"]({}, {}, root / "document.json", root)
    else:
        namespace["import_jsonschema_validator"](None)
except domain as error:
    importlib.import_module = original_import
    assert error is not injected and error.__cause__ is injected
    assert injected.__cause__ is cause
    assert injected.name == original_name and injected.args == original_args
    absent = failure in {"absent", "transitive", "primary"}
    expected_notes = ["original controlled note"] + ([] if absent else [note])
    assert injected.__notes__ == expected_notes, injected.__notes__
    frames = []
    tail_retained = False
    traceback = injected.__traceback__
    while traceback is not None:
        frames.append(traceback.tb_frame.f_code.co_name)
        tail_retained |= traceback is state["tail"]
        traceback = traceback.tb_next
    assert tail_retained and "controlled_import" in frames
    assert state["validation_calls"] == 0
    print(json.dumps({
        "domain": type(error).__name__, "notes": injected.__notes__, "name": injected.name,
        "message": str(error), "attempts": state["attempts"], "before_validation": True,
    }))
else:
    raise AssertionError("Required import failure disappeared")
"""


@pytest.mark.parametrize(
    ("route", "relative", "target", "context"),
    [
        ("shared", SUPPORT_PATH, target, "Instruction schema validation")
        for target in (
            "jsonschema",
            "referencing",
            "referencing.jsonschema",
            "referencing.exceptions",
        )
    ]
    + [
        ("invalid", INVALID_PATH, target, "Invalid placeholder example validation")
        for target in ("jsonschema", "referencing", "referencing.exceptions")
    ],
)
@pytest.mark.parametrize("failure", ("absent", "named", "internal", "unknown", "companion"))
def test_required_schema_bundle_imports_preserve_domain_and_original_failure(
    script_tree: Path, route: str, relative: str, target: str, context: str, failure: str
) -> None:
    """Each used import fails before validation with its exact original object as cause."""
    note = _import_note(relative, "jsonschema", context, target)
    result = _run_driver(
        REQUIRED_BUNDLE_DRIVER, _script(script_tree, relative), route, target, failure, note
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    payload = json.loads(result.stdout)
    assert payload["domain"] == (
        "TemplateSyncMaterializationError"
        if route == "shared"
        else "PlaceholderExampleValidationError"
    )
    assert payload["before_validation"]
    imports = ["jsonschema", "referencing"]
    if route == "shared":
        imports.append("referencing.jsonschema")
    imports.append("referencing.exceptions")
    assert payload["attempts"] == imports[: imports.index(target) + 1]
    message = payload["message"]
    assert len(message.splitlines()) == 1
    assert "does not support the registry" not in message
    assert "pre-commit" not in message
    if failure == "absent":
        assert (
            ("(import jsonschema)." if target == "jsonschema" else f"Unable to import {target}.")
            in message
            if route == "shared"
            else f"Unable to import {target}." in message
        )
        assert "loading failed" not in message
    else:
        assert f"loading failed while importing {target}." in message
        assert "already installed" in message and "broken or shadowed dependency" in message
    _assert_remedy(message, _declared_requirement(relative, "jsonschema"))


@pytest.mark.parametrize(
    ("route", "relative", "context"),
    (
        ("shared", SUPPORT_PATH, "Instruction schema validation"),
        ("invalid", INVALID_PATH, "Invalid placeholder example validation"),
    ),
)
@pytest.mark.parametrize(
    ("target", "failure", "named"),
    (
        ("jsonschema", "transitive", "referencing.jsonschema"),
        ("referencing", "primary", "jsonschema"),
    ),
)
def test_required_schema_bundle_names_known_transitive_imports(
    script_tree: Path,
    route: str,
    relative: str,
    context: str,
    target: str,
    failure: str,
    named: str,
) -> None:
    """A known unavailable module keeps its identity even when another import encounters it."""
    result = _run_driver(
        REQUIRED_BUNDLE_DRIVER,
        _script(script_tree, relative),
        route,
        target,
        failure,
        _import_note(relative, "jsonschema", context),
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    payload = json.loads(result.stdout)
    assert payload["name"] == named
    expected = (
        "Schema validation requires jsonschema>=4.18.0 (import jsonschema)."
        if route == "shared" and named == "jsonschema"
        else f"Unable to import {named}."
    )
    assert expected in payload["message"]
    assert payload["notes"] == ["original controlled note"]


@pytest.mark.parametrize(
    ("route", "relative", "context"),
    (
        ("shared", SUPPORT_PATH, "Instruction schema validation"),
        ("invalid", INVALID_PATH, "Invalid placeholder example validation"),
    ),
)
@pytest.mark.parametrize(
    ("target", "named", "attempts"),
    (
        ("jsonschema", "referencing.exceptions", ["jsonschema"]),
        ("referencing", "jsonschema", ["jsonschema", "referencing"]),
    ),
)
def test_required_schema_bundle_names_known_failed_imports(
    script_tree: Path,
    route: str,
    relative: str,
    context: str,
    target: str,
    named: str,
    attempts: list[str],
) -> None:
    """A named loading failure identifies the known module, not only the attempted import."""
    note = _import_note(relative, "jsonschema", context, named)
    result = _run_driver(
        REQUIRED_BUNDLE_DRIVER,
        _script(script_tree, relative),
        route,
        target,
        "cross-named",
        note,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    payload = json.loads(result.stdout)
    assert payload["name"] == named and payload["attempts"] == attempts
    assert payload["notes"] == ["original controlled note", note]
    assert payload["before_validation"]
    assert f"loading failed while importing {named}." in payload["message"]
    assert "Unable to import" not in payload["message"]
    assert len(payload["message"].splitlines()) == 1


LATER_VALIDATION_DRIVER = r"""
import importlib
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

path = Path(sys.argv[1])
route, stage, kind = sys.argv[2:5]
sys.path.insert(0, str(path.parent))
namespace = runpy.run_path(str(path), run_name="later_validation_control")
injected = (ImportError("controlled later import failure", name="later.validation")
            if kind == "import" else RuntimeError("controlled later runtime failure"))
cause = ValueError("original later cause")
injected.__cause__ = cause
injected.add_note("original later note")
calls = []
class SchemaError(Exception):
    pass
class Validator:
    @classmethod
    def check_schema(cls, schema):
        calls.append("check")
        if stage == "check":
            raise injected
    def __init__(self, schema, *, registry):
        calls.append("construct")
        if stage == "construct":
            raise injected
    def iter_errors(self, document):
        calls.append("iterate")
        raise injected
fake = SimpleNamespace(Draft202012Validator=Validator, exceptions=SimpleNamespace(SchemaError=SchemaError))
original_import = importlib.import_module
def controlled_import(name, *args, **kwargs):
    return fake if name == "jsonschema" else original_import(name, *args, **kwargs)
importlib.import_module = controlled_import
root = path.parents[2]
try:
    if route == "shared":
        namespace["validate_schema"]({}, {}, root / "document.json", root)
    else:
        validate = namespace["validate_invalid_examples"]
        validate.__globals__["load_json_object"] = lambda *args: {}
        validate.__globals__["iter_invalid_examples"] = lambda *args: (root / "example.json",)
        validate(repo_root=root, schema_path=root / "schema.json", examples_dir=root / "invalid")
except Exception as error:
    importlib.import_module = original_import
    assert error is injected
    assert error.__cause__ is cause
    assert error.__notes__ == ["original later note"]
    assert error.args == ("controlled later import failure" if kind == "import" else "controlled later runtime failure",)
    assert getattr(error, "name", None) == ("later.validation" if kind == "import" else None)
    assert calls[-1] == stage
    print(json.dumps({"preserved": type(error).__name__, "calls": calls}))
else:
    raise AssertionError("Later validation failure disappeared")
"""


@pytest.mark.parametrize(
    ("route", "relative", "stage"),
    (
        ("shared", SUPPORT_PATH, "check"),
        ("shared", SUPPORT_PATH, "construct"),
        ("shared", SUPPORT_PATH, "iterate"),
        ("invalid", INVALID_PATH, "construct"),
        ("invalid", INVALID_PATH, "iterate"),
    ),
)
@pytest.mark.parametrize("kind", ("import", "runtime"))
def test_later_validation_failures_stay_outside_required_import_guard(
    script_tree: Path, route: str, relative: str, stage: str, kind: str
) -> None:
    """Schema checks, construction and iteration retain unrelated original errors."""
    result = _run_driver(
        LATER_VALIDATION_DRIVER, _script(script_tree, relative), route, stage, kind
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    payload = json.loads(result.stdout)
    assert payload["preserved"] == ("ImportError" if kind == "import" else "RuntimeError")
    assert payload["calls"][-1] == stage


@pytest.mark.parametrize(
    ("route", "relative", "context"),
    (
        ("shared", SUPPORT_PATH, "Instruction schema validation"),
        ("invalid", INVALID_PATH, "Invalid placeholder example validation"),
    ),
)
@pytest.mark.parametrize("failure", ("absent", "named"))
@pytest.mark.parametrize("executable", (None, "", "/owned/Greek-α/control\n/python"))
def test_required_bundle_messages_preserve_encoded_or_unknown_interpreter(
    script_tree: Path,
    route: str,
    relative: str,
    context: str,
    failure: str,
    executable: str | None,
) -> None:
    """Both domain message families retain truthful ASCII-safe interpreter recovery."""
    result = _run_driver(
        REQUIRED_BUNDLE_DRIVER,
        _script(script_tree, relative),
        route,
        "jsonschema",
        failure,
        _import_note(relative, "jsonschema", context),
        json.dumps(executable),
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    message = json.loads(result.stdout)["message"]
    assert message.isascii() and message.isprintable()
    requirement = _declared_requirement(relative, "jsonschema")
    if executable:
        expected = json.loads(
            _run_driver(
                RENDER_DRIVER, _script(script_tree, relative), sys.platform, executable, requirement
            ).stdout
        )
        assert expected in message
    else:
        _assert_unknown_executable_guidance(message, sys.platform, requirement)
    assert ("loading failed" in message) == (failure == "named")


@pytest.mark.parametrize("relative", ALL_PATHS)
@pytest.mark.parametrize("platform", ("linux", "win32"))
def test_ascii_controls_are_encoded_for_human_output(
    script_tree: Path, relative: str, platform: str
) -> None:
    """All controls are representable without terminal effects; NUL is not a native filename."""
    executable = "/owned/" + "".join(chr(value) for value in range(32)) + chr(127) + "/python"
    command = _render_command_with_ascii_stderr(
        _script(script_tree, relative), platform, executable
    )
    assert command.isascii() and command.isprintable()


def _assert_unknown_executable_guidance(message: str, platform: str, requirement: str) -> None:
    """Unknown-path output gives a quoted argument suffix and a complete-command route."""
    assert "sys.executable is unavailable" in message
    assert "verified absolute Python path" in message
    assert "relaunch validation and obtain a complete shell command" in message
    shell = "PowerShell" if platform == "win32" else "POSIX shell"
    suffix = message.split(f"Alternatively, pass these {shell} arguments to it: ", 1)[1]
    assert shlex.split(suffix) == ["-m", "pip", "install", "--upgrade", requirement]
    if ">" in requirement:
        assert f"'{requirement}'" in suffix
    assert "PowerShell: &" not in message and "POSIX shell:" not in message
    assert len(message.splitlines()) == 1


@pytest.mark.parametrize("relative", ALL_PATHS)
@pytest.mark.parametrize("platform", ("linux", "win32"))
@pytest.mark.parametrize("executable", ("", None))
def test_unknown_executable_returns_truthful_argument_guidance(
    script_tree: Path, relative: str, platform: str, executable: str | None
) -> None:
    """Empty and None discovery cannot become an invented path or formatter exception."""
    requirement = "jsonschema>=4.18.0"
    result = _run_driver(
        RENDER_DRIVER,
        _script(script_tree, relative),
        platform,
        json.dumps(executable),
        requirement,
        "stderr",
    )
    assert result.returncode == 0, result.stderr
    assert not result.stdout
    _assert_unknown_executable_guidance(result.stderr.rstrip("\r\n"), platform, requirement)


@pytest.mark.parametrize("relative", STARTUP_PATHS)
@pytest.mark.parametrize("executable", ("", None))
def test_startup_unknown_executable_preserves_domain_diagnostic(
    script_tree: Path, relative: str, executable: str | None
) -> None:
    """The unavailable executable never masks a real startup dependency error."""
    result = _run_driver(
        STARTUP_DRIVER,
        _script(script_tree, relative),
        "executable-json",
        "missing",
        json.dumps(executable),
        "--help",
    )
    assert result.returncode == 1
    assert not result.stdout
    assert result.stderr.startswith(f"ERROR: {Path(relative).name} requires PyYAML")
    assert "Traceback" not in result.stderr
    _assert_unknown_executable_guidance(
        result.stderr.rstrip("\r\n"), sys.platform, _declared_requirement(relative, "PyYAML")
    )


@pytest.mark.parametrize(
    ("route", "relative", "domain"),
    (
        ("shared", SUPPORT_PATH, "TemplateSyncMaterializationError"),
        ("invalid", INVALID_PATH, "PlaceholderExampleValidationError"),
        ("materializer", STARTUP_PATHS[2], "MaterializationError"),
    ),
)
@pytest.mark.parametrize("executable", ("", None))
def test_deferred_unknown_executable_preserves_domain_and_cause(
    script_tree: Path, route: str, relative: str, domain: str, executable: str | None
) -> None:
    """All deferred absence handlers preserve their errors without guessing an interpreter."""
    result = _run_driver(
        DEFERRED_DRIVER,
        _script(script_tree, relative),
        route,
        "missing",
        "external",
        json.dumps(executable),
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    payload = json.loads(result.stdout)
    assert payload["type"] == domain
    _assert_unknown_executable_guidance(
        payload["message"], sys.platform, _declared_requirement(relative, "jsonschema")
    )


@pytest.mark.skipif(sys.platform != "linux", reason="Native Linux interpreter discovery control")
@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_startup_native_empty_executable_discovery(script_tree: Path, relative: str) -> None:
    """A real unresolved argv[0] must produce usable guidance without inventing Python's path."""
    script = _script(script_tree, relative)
    environment = dict(os.environ, PATH="")
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONSTARTUP", None)
    driver = "import sys\nassert sys.executable == ''\n" + STARTUP_DRIVER
    arguments = [
        "dependency-interpreter-not-discoverable",
        "-B",
        "-c",
        driver,
        str(script),
        "main",
        "missing",
    ]
    result = subprocess.run(
        arguments,
        executable=sys.executable,
        cwd=script.parents[2],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        check=False,
        timeout=30,
    )
    assert result.returncode == 1, result.stderr
    assert not result.stdout
    assert "Traceback" not in result.stderr
    assert len(result.stderr.splitlines()) == 1
    _assert_unknown_executable_guidance(
        result.stderr, sys.platform, _declared_requirement(relative, "PyYAML")
    )
    # An absolute argv[0] in the same environment remains a complete-command control.
    arguments[0] = sys.executable
    arguments[3] = STARTUP_DRIVER
    control = subprocess.run(
        arguments,
        executable=sys.executable,
        cwd=script.parents[2],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        check=False,
        timeout=30,
    )
    assert control.returncode == 1, control.stderr
    _assert_remedy(control.stderr, _declared_requirement(relative, "PyYAML"))


POWERSHELL_COMMAND_PARSER = r"""
$ErrorActionPreference = 'Stop'
function Read-Executable($node) {
    if ($node -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
        return $node.Value
    }
    if ($node -is [System.Management.Automation.Language.ParenExpressionAst]) {
        $pipeline = $node.Pipeline
        if ($pipeline -isnot [System.Management.Automation.Language.PipelineAst] -or
            $pipeline.PipelineElements.Count -ne 1) { throw 'Unexpected nested pipeline' }
        if ($null -ne $pipeline.PSObject.Properties['Background'] -and $pipeline.Background) {
            throw 'Unexpected nested background pipeline'
        }
        $element = $pipeline.PipelineElements[0]
        if ($element -isnot [System.Management.Automation.Language.CommandExpressionAst] -or
            $element.Redirections.Count -ne 0) { throw 'Unexpected nested command' }
        return Read-Executable $element.Expression
    }
    if ($node -is [System.Management.Automation.Language.BinaryExpressionAst]) {
        if ($node.Operator.ToString() -ne 'Plus') { throw 'Unexpected literal operator' }
        return (Read-Executable $node.Left) + (Read-Executable $node.Right)
    }
    if ($node -is [System.Management.Automation.Language.ConvertExpressionAst]) {
        if ($node.Type.TypeName.FullName -ne 'char') { throw 'Unexpected character cast' }
        if ($node.Child -isnot [System.Management.Automation.Language.ConstantExpressionAst] -or
            $node.Child.Value -isnot [int] -or
            $node.Child.Value -lt 0 -or $node.Child.Value -gt 65535) {
            throw 'Unexpected character value'
        }
        return [string][char]$node.Child.Value
    }
    throw 'Unexpected executable expression'
}
function Read-ProcessArguments($node) {
    if ($node -isnot [System.Management.Automation.Language.ParenExpressionAst]) {
        throw 'Unexpected process invocation'
    }
    $pipeline = $node.Pipeline
    if ($pipeline -isnot [System.Management.Automation.Language.PipelineAst] -or
        $pipeline.PipelineElements.Count -ne 1 -or
        ($null -ne $pipeline.PSObject.Properties['Background'] -and $pipeline.Background)) {
        throw 'Unexpected process pipeline'
    }
    $element = $pipeline.PipelineElements[0]
    if ($element -isnot [System.Management.Automation.Language.CommandExpressionAst] -or
        $element.Redirections.Count -ne 0) { throw 'Unexpected process expression' }
    $call = $element.Expression
    if ($call -isnot [System.Management.Automation.Language.InvokeMemberExpressionAst] -or
        -not $call.Static -or
        $call.Expression -isnot [System.Management.Automation.Language.TypeExpressionAst] -or
        $call.Expression.TypeName.FullName -ne 'System.Diagnostics.Process' -or
        $call.Member -isnot [System.Management.Automation.Language.StringConstantExpressionAst] -or
        $call.Member.Value -cne 'Start' -or $call.Arguments.Count -ne 1) {
        throw 'Unexpected process invocation'
    }
    $conversion = $call.Arguments[0]
    if ($conversion -isnot [System.Management.Automation.Language.ConvertExpressionAst] -or
        $conversion.Type.TypeName.FullName -ne 'System.Diagnostics.ProcessStartInfo' -or
        $conversion.Child -isnot [System.Management.Automation.Language.HashtableAst] -or
        $conversion.Child.KeyValuePairs.Count -ne 3) { throw 'Unexpected process configuration' }
    $fields = @{}
    foreach ($pair in $conversion.Child.KeyValuePairs) {
        $key = $pair.Item1
        $value = $pair.Item2
        if ($key -isnot [System.Management.Automation.Language.StringConstantExpressionAst] -or
            $key.Value -cnotin @('FileName', 'Arguments', 'UseShellExecute') -or
            $fields.ContainsKey($key.Value)) { throw 'Unexpected process field' }
        $statement = $value
        if ($statement -isnot [System.Management.Automation.Language.PipelineAst] -or
            $statement.PipelineElements.Count -ne 1 -or
            ($null -ne $statement.PSObject.Properties['Background'] -and $statement.Background)) {
            throw 'Unexpected process field pipeline'
        }
        $expression = $statement.PipelineElements[0]
        if ($expression -isnot [System.Management.Automation.Language.CommandExpressionAst] -or
            $expression.Redirections.Count -ne 0) { throw 'Unexpected process field expression' }
        $fields[$key.Value] = $expression.Expression
    }
    $shell = $fields['UseShellExecute']
    if ($shell -isnot [System.Management.Automation.Language.VariableExpressionAst] -or
        $shell.Extent.Text -cne '$false') { throw 'Shell execution must be disabled' }
    return @((Read-Executable $fields['FileName']),
        'NATIVE-WINDOWS-ARGUMENTS', (Read-Executable $fields['Arguments']))
}
$commands = ConvertFrom-Json ([Console]::In.ReadToEnd())
$results = @()
foreach ($command in $commands) {
    $tokens = $null
    $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseInput($command, [ref]$tokens, [ref]$errors)
    if ($errors.Count -ne 0) { throw 'Invalid PowerShell syntax' }
    if ($ast.Attributes.Count -ne 0 -or $ast.UsingStatements.Count -ne 0 -or
        $null -ne $ast.ParamBlock -or $null -ne $ast.BeginBlock -or
        $null -ne $ast.ProcessBlock -or $null -ne $ast.DynamicParamBlock -or
        $null -ne $ast.ScriptRequirements -or
        ($null -ne $ast.PSObject.Properties['CleanBlock'] -and $null -ne $ast.CleanBlock) -or
        $null -eq $ast.EndBlock -or -not $ast.EndBlock.Unnamed -or
        $ast.EndBlock.Traps.Count -ne 0) { throw 'Unexpected additional script structure' }
    if ($ast.EndBlock.Statements.Count -ne 1) { throw 'Unexpected additional statement' }
    $statement = $ast.EndBlock.Statements[0]
    if ($statement -isnot [System.Management.Automation.Language.PipelineAst] -or
        $statement.PipelineElements.Count -ne 1) { throw 'Unexpected pipeline' }
    if ($null -ne $statement.PSObject.Properties['Background'] -and $statement.Background) {
        throw 'Unexpected background pipeline'
    }
    $pipeline = $statement.PipelineElements[0]
    if ($pipeline -isnot [System.Management.Automation.Language.CommandAst] -or
        $pipeline.Redirections.Count -ne 0) { throw 'Unexpected command or redirection' }
    if ($pipeline.InvocationOperator.ToString() -ne 'Ampersand') { throw 'Missing call operator' }
    if ($pipeline.CommandElements[0] -is
        [System.Management.Automation.Language.ScriptBlockExpressionAst]) {
        $wrapper = '{ param($process) try { $process.WaitForExit(); ' +
            '$global:LASTEXITCODE = $process.ExitCode; if ($process.ExitCode -ne 0) ' +
            "{ throw 'Python dependency installation failed.' } } finally { " +
            '$process.Dispose() } }'
        if ($pipeline.CommandElements.Count -ne 2 -or
            $pipeline.CommandElements[0].Extent.Text -cne $wrapper) {
            throw 'Unexpected process wrapper'
        }
        $values = @(Read-ProcessArguments $pipeline.CommandElements[1])
    } else {
        $values = @((Read-Executable $pipeline.CommandElements[0]))
        foreach ($argument in $pipeline.CommandElements | Select-Object -Skip 1) {
            if ($argument -isnot [System.Management.Automation.Language.StringConstantExpressionAst]) {
                throw 'Argument is not a literal string'
            }
            $values += $argument.Value
        }
    }
    $arguments = @()
    foreach ($value in $values) {
        $units = @()
        foreach ($character in ([string]$value).ToCharArray()) { $units += [int]$character }
        $arguments += ,$units
    }
    $results += ,$arguments
}
ConvertTo-Json -InputObject $results -Depth 6 -Compress
"""


def _render_command_with_ascii_stderr(script: Path, platform: str, executable: str) -> str:
    """Read the actual ASCII diagnostic transport without reconstructing JSON strings."""
    result = _run_driver(
        RENDER_DRIVER, script, platform, json.dumps(executable), "jsonschema>=4.18.0", "stderr"
    )
    assert result.returncode == 0, result.stderr
    assert not result.stdout
    rendered = result.stderr.removesuffix("\n")
    assert rendered.isascii()
    assert len(rendered.splitlines()) == 1
    label, command = rendered.split(": ", 1)
    assert label in (
        {"PowerShell", "PowerShell (FullLanguage)"} if platform == "win32" else {"POSIX shell"}
    )
    return command


def _parse_powershell_commands(
    engine: str, commands: list[str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [engine, "-NoProfile", "-NonInteractive", "-Command", POWERSHELL_COMMAND_PARSER],
        input=json.dumps(commands),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def _assert_powershell_rejection(engine: str, command: str, reason: str) -> None:
    rejected = _parse_powershell_commands(engine, [command])
    assert rejected.returncode == 1, rejected.stdout
    assert reason in rejected.stderr


def _assert_powershell_arguments(
    engine: str, commands: list[str], expected: list[list[str]]
) -> None:
    """Compare native UTF-16 values without losing lone surrogates in console output."""
    result = _parse_powershell_commands(engine, commands)
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    expected_units = []
    for command, arguments in zip(commands, expected, strict=True):
        if command.startswith("& { param($process)"):
            arguments = [
                arguments[0],
                "NATIVE-WINDOWS-ARGUMENTS",
                subprocess.list2cmdline(arguments[1:]),
            ]
        argument_units = []
        for argument in arguments:
            encoded = argument.encode("utf-16-le", errors="surrogatepass")
            argument_units.append(
                [
                    int.from_bytes(encoded[offset : offset + 2], "little")
                    for offset in range(0, len(encoded), 2)
                ]
            )
        expected_units.append(argument_units)
    assert json.loads(result.stdout) == expected_units
    command = commands[0]
    for suffix, reason in (
        ("; 'extra'", "Unexpected additional statement"),
        (" | Out-Null", "Unexpected pipeline"),
        (" > never-written.txt", "Unexpected command or redirection"),
    ):
        _assert_powershell_rejection(engine, command + suffix, reason)
    structures = [
        command + "; trap { continue }",
        "param(); " + command,
        "[CmdletBinding()]param(); " + command,
        "using namespace System\n" + command,
        "#requires -Version 5.1\n" + command,
        "begin {} end { " + command + " }",
        "process {} end { " + command + " }",
        "dynamicparam {} end { " + command + " }",
        "end { " + command + " }",
    ]
    if engine == "pwsh.exe":
        structures.append("end { " + command + " } clean {}")
    for source in structures:
        # The specific structural reason also proves parsing succeeded before the guard.
        _assert_powershell_rejection(engine, source, "Unexpected additional script structure")
    if engine == "pwsh.exe":
        _assert_powershell_rejection(engine, command + " &", "Unexpected background pipeline")
        nested = "& ('native-executable' &) '-m' 'pip'"
        _assert_powershell_rejection(engine, nested, "Unexpected nested background pipeline")


@pytest.mark.parametrize("relative", ALL_PATHS)
@pytest.mark.parametrize("platform", ("linux", "win32"))
def test_unicode_command_survives_actual_ascii_stderr(
    script_tree: Path, relative: str, platform: str
) -> None:
    """Unicode and a lone surrogate cannot turn into a different printed filename."""
    executable = "/Python \u03b1-\U0001f600-" + chr(0xDCFF) + "/python"
    _render_command_with_ascii_stderr(_script(script_tree, relative), platform, executable)


@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_startup_unicode_recovery_survives_ascii_stderr(script_tree: Path, relative: str) -> None:
    """The real startup error preserves an ASCII recovery command through stderr."""
    executable = "Python \u03b1-\U0001f600-" + chr(0xDCFF)
    result = _run_driver(
        STARTUP_DRIVER,
        _script(script_tree, relative),
        "executable-json",
        "missing",
        json.dumps(executable),
        "--help",
    )
    assert result.returncode == 1
    assert not result.stdout
    assert result.stderr.isascii()
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith(f"ERROR: {Path(relative).name} requires PyYAML")
    assert "Traceback" not in result.stderr
    assert _declared_requirement(relative, "PyYAML") in result.stderr
    assert not any(value in result.stderr for value in (r"\u03b1", r"\U0001f600", r"\udcff"))


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows PowerShell parser control")
@pytest.mark.parametrize("engine", ("powershell.exe", "pwsh.exe"))
def test_windows_commands_preserve_literal_arguments(script_tree: Path, engine: str) -> None:
    """The native parser confirms ordinary and typographic paths through ASCII stderr."""
    if shutil.which(engine) is None:
        pytest.skip(f"Native PowerShell parser unavailable: {engine}")
    executables = [
        f"C:\\Python O{quote}Brien $shell;control\\python.exe"
        for quote in ("'", "\u2018", "\u2019", "\u201a", "\u201b")
    ]
    executables.append("C:\\Mixed '\u2018\u2019\u201a\u201b`$($shell);control\\python.exe")
    commands = []
    expected = []
    for relative in ALL_PATHS:
        if not (REPO_ROOT / relative).exists():
            continue
        for executable in executables:
            commands.append(
                _render_command_with_ascii_stderr(
                    _script(script_tree, relative), "win32", executable
                )
            )
            expected.append([executable, "-m", "pip", "install", "--upgrade", "jsonschema>=4.18.0"])
    if not commands:
        pytest.skip("Module selection omits all command renderers")
    _assert_powershell_arguments(engine, commands, expected)


@pytest.fixture(scope="module")
def windows_argument_recorder(tmp_path_factory: Any) -> Path:
    """Compile an owned argv-only executable; no Python or package installer is launched."""
    if sys.platform != "win32":
        pytest.skip("Native Windows executable control")
    if not any((REPO_ROOT / relative).exists() for relative in ALL_PATHS):
        pytest.skip("Module selection omits all command renderers")
    engine = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    root: Path = tmp_path_factory.mktemp("owned-dependency-recorder")
    executable = root / "recorder.exe"
    source = r"""
using System;
using System.Globalization;
public static class OwnedDependencyRecorder {
    public static int Main(string[] args) {
        string[] values = Environment.GetCommandLineArgs();
        Console.Write("OWNED-RECORDER:[");
        for (int index = 0; index < values.Length; index++) {
            if (index > 0) Console.Write(",");
            Console.Write("[");
            for (int unit = 0; unit < values[index].Length; unit++) {
                if (unit > 0) Console.Write(",");
                Console.Write(((int)values[index][unit]).ToString(CultureInfo.InvariantCulture));
            }
            Console.Write("]");
        }
        Console.WriteLine("]");
        return Environment.GetEnvironmentVariable("CODEX_OWNED_DEPENDENCY_EXIT") == "7" ? 7 : 0;
    }
}
"""
    quoted = "'" + str(executable).replace("'", "''") + "'"
    result = subprocess.run(
        [
            str(engine),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                f"$ErrorActionPreference='Stop'; Add-Type -TypeDefinition "
                f"([Console]::In.ReadToEnd()) -Language CSharp -OutputType ConsoleApplication "
                f"-OutputAssembly {quoted}"
            ),
        ],
        input=source,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert executable.is_file()
    return executable


def _run_owned_windows_command(
    engine: str, command: str, *, fail_child: bool = False
) -> subprocess.CompletedProcess[str]:
    """Execute only a rendered command directed to the fixture's owned executable."""
    environment = dict(os.environ, CODEX_OWNED_DEPENDENCY_EXIT="7" if fail_child else "0")
    return subprocess.run(
        [
            engine,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$ErrorActionPreference='Stop'; " + command,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        check=False,
        timeout=30,
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows executable lookup control")
@pytest.mark.parametrize("engine", ("powershell.exe", "pwsh.exe"))
def test_windows_commands_execute_exact_owned_path(
    script_tree: Path, windows_argument_recorder: Path, tmp_path: Path, engine: str
) -> None:
    """Actual shell execution must reach the intended file, even beside wildcard matches."""
    if shutil.which(engine) is None:
        pytest.skip(f"Native PowerShell unavailable: {engine}")
    names = (
        "[abc].exe",
        "tick`[abc].exe",
        "tick``[abc].exe",
        "tick`plain.exe",
        "[abc]/python.exe",
        "Unicode-\u03b1-\U0001f600 O'Brien $();-\x7f.exe",
    )
    for name in (
        *names,
        "plain.exe",
        "a.exe",
        "tick`a.exe",
        "tick``a.exe",
        "tickplain.exe",
        "a/python.exe",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(windows_argument_recorder, target)
    requirements = ["-m", "pip", "install", "--upgrade", "jsonschema>=4.18.0"]
    expected_units = [
        [
            int.from_bytes(value.encode("utf-16-le")[offset : offset + 2], "little")
            for offset in range(0, len(value.encode("utf-16-le")), 2)
        ]
        for value in requirements
    ]
    targets = [tmp_path / name for name in names]
    # The plain extended path tests execution without requiring a defensive dispatch form.
    targets.append(Path("\\\\?\\" + str(tmp_path / "plain.exe")))
    for relative in ALL_PATHS:
        if not (REPO_ROOT / relative).exists():
            continue
        script = _script(script_tree, relative)
        commands = []
        for target in targets:
            commands.append(_render_command_with_ascii_stderr(script, "win32", str(target)))
        result = _run_owned_windows_command(engine, "\n".join(commands))
        assert result.returncode == 0, (relative, result.stdout, result.stderr)
        lines = result.stdout.splitlines()
        assert len(lines) == len(targets), result.stdout
        for target, line in zip(targets, lines, strict=True):
            assert line.startswith("OWNED-RECORDER:"), line
            values = json.loads(line.removeprefix("OWNED-RECORDER:"))
            actual = b"".join(unit.to_bytes(2, "little") for unit in values[0]).decode("utf-16-le")
            assert os.path.samefile(actual, target), (actual, str(target))
            assert values[1:] == expected_units
        absent = _render_command_with_ascii_stderr(script, "win32", str(tmp_path / "[ab].exe"))
        result = _run_owned_windows_command(engine, absent)
        assert result.returncode != 0
        assert "OWNED-RECORDER:" not in result.stdout
        failing = _render_command_with_ascii_stderr(script, "win32", str(tmp_path / names[0]))
        # The status is observed in the same host scope; the wrapper throws on failure.
        result = _run_owned_windows_command(
            engine,
            "try { " + failing + " } catch { 'CHILD-STATUS:' + $global:LASTEXITCODE; throw }",
            fail_child=True,
        )
        assert result.returncode != 0
        assert "OWNED-RECORDER:" in result.stdout
        assert "CHILD-STATUS:7" in result.stdout
        assert "Python dependency installation failed." in result.stderr


@pytest.mark.upstream_template_only
def test_actual_upstream_invalid_example_hook_remains_available() -> None:
    """Detect drift in the real upstream hook without constraining adopter customizations."""
    script = _require_path(INVALID_PATH)
    _require_path(".pre-commit-config.yaml")
    namespace = runpy.run_path(str(script), run_name="actual_upstream_hook_control")
    assert namespace["retains_invalid_examples_hook"](REPO_ROOT)


@pytest.mark.parametrize("failure", ("present", "jsonschema"))
def test_profile_command_preserves_jsonschema_diagnostic(
    tmp_path: Path, script_tree: Path, failure: str
) -> None:
    """Exercise the real profile command and its documented dependency error boundary."""
    import yaml  # type: ignore[import-untyped]

    script = _script(script_tree, STARTUP_PATHS[1])
    root = tmp_path / "profile-inputs"
    for relative in (".github/instruction-profile.yml", "schemas/instruction-profile.schema.json"):
        source = _require_path(relative)
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    profile = yaml.safe_load((root / ".github/instruction-profile.yml").read_text(encoding="utf-8"))
    assert isinstance(profile, dict)
    expected_mode = profile.get("required_phrase_mode", "structural")
    assert expected_mode in {"structural", "rendered"}
    result = _run_driver(
        STARTUP_DRIVER,
        script,
        "main",
        failure,
        "--repo-root",
        str(root),
        "--print-required-phrase-mode",
    )
    if failure == "present":
        assert result.returncode == 0, result.stderr
        assert result.stdout == expected_mode + "\n"
        assert not result.stderr
    else:
        assert result.returncode == 1
        assert not result.stdout
        assert len(result.stderr.splitlines()) == 1
        assert result.stderr.startswith("ERROR: Schema validation requires jsonschema")
        assert "Traceback" not in result.stderr
        assert "pre-commit" not in result.stderr
        _assert_remedy(result.stderr, _declared_requirement(SUPPORT_PATH, "jsonschema"))


@pytest.mark.parametrize("relative", STARTUP_PATHS)
def test_startup_separator_path_stays_one_domain_line(script_tree: Path, relative: str) -> None:
    """Line separators in the invoking interpreter cannot split the direct diagnostic."""
    executable = "Python O'Brien $() `;\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029\n"
    result = _run_driver(
        STARTUP_DRIVER,
        _script(script_tree, relative),
        "executable",
        "missing",
        executable,
        "--help",
    )
    assert result.returncode == 1
    assert not result.stdout
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith(f"ERROR: {Path(relative).name} requires PyYAML")
    assert "Traceback" not in result.stderr
    assert _declared_requirement(relative, "PyYAML") in result.stderr
    assert "that environment's Python for both installation and this command" in result.stderr


@pytest.mark.parametrize("relative", ALL_PATHS)
def test_separator_command_rendering_keeps_one_line(script_tree: Path, relative: str) -> None:
    """Every independent copy renders all separator code points without physical lines."""
    executable = "/Python O'Brien $() `;\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029/python\n"
    for platform in ("linux", "win32"):
        result = _run_driver(
            RENDER_DRIVER,
            _script(script_tree, relative),
            platform,
            executable,
            "jsonschema>=4.18.0",
        )
        assert result.returncode == 0, result.stderr
        rendered = json.loads(result.stdout)
        assert len(rendered.splitlines()) == 1
        assert rendered.startswith(
            "PowerShell (FullLanguage): & " if platform == "win32" else "POSIX shell: "
        )


@pytest.mark.skipif(os.name != "posix", reason="Native POSIX shell executable/argv control")
@pytest.mark.parametrize("relative", ALL_PATHS)
@pytest.mark.parametrize(
    "payload",
    (
        pytest.param("python\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029tail", id="separators"),
        pytest.param("python O'Brien $() `;\\\n\n", id="trailing-newlines"),
        pytest.param("python-\u03b1-\U0001f600", id="unicode"),
        pytest.param(
            "python-controls-" + "".join(chr(value) for value in range(1, 32)) + chr(127),
            id="legal-ascii-controls",
        ),
        pytest.param(
            b"python-invalid-\xff\n",
            id="invalid-byte-newline",
            marks=pytest.mark.skipif(
                sys.platform == "darwin",
                reason="Apple rejects owned invalid-UTF8 filename creation, as CPython fixtures document",
            ),
        ),
        pytest.param(
            b"python-invalid-\xff",
            id="invalid-byte",
            marks=pytest.mark.skipif(
                sys.platform == "darwin",
                reason="Apple rejects owned invalid-UTF8 filename creation, as CPython fixtures document",
            ),
        ),
    ),
)
def test_posix_separator_command_preserves_native_argv(
    tmp_path: Path, script_tree: Path, relative: str, payload: str | bytes
) -> None:
    """An owned recorder verifies real stderr, exact filename bytes and caller state."""
    script = _script(script_tree, relative)
    # Keep byte parameters undecoded until this POSIX-only body; Windows must collect safely.
    executable = tmp_path / (os.fsdecode(payload) if isinstance(payload, bytes) else payload)
    program = "import json,sys; print(json.dumps(sys.argv[1:]))"
    recorder = "#!/bin/sh\nexec " + shlex.join([sys.executable, "-c", program]) + ' "$0" "$@"\n'
    executable.write_text(recorder, encoding="utf-8")
    executable.chmod(0o700)
    command = _render_command_with_ascii_stderr(script, "linux", str(executable))
    source = (
        f"readonly dependency_python=unchanged; set -- caller-argument; "
        f"{command}; result=$?; "
        f'test "$dependency_python" = unchanged && test "$1" = caller-argument || exit 91; '
        f'exit "$result"'
    )
    observed = subprocess.run(
        ["/bin/sh"],
        input=source,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert observed.returncode == 0, observed.stderr
    assert not observed.stderr
    assert json.loads(observed.stdout) == [
        str(executable),
        "-m",
        "pip",
        "install",
        "--upgrade",
        "jsonschema>=4.18.0",
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows PowerShell expression control")
@pytest.mark.parametrize("engine", ("powershell.exe", "pwsh.exe"))
def test_windows_separator_commands_preserve_literal_arguments(
    script_tree: Path, engine: str
) -> None:
    """The bounded grammar preserves separators, non-BMP values and unpaired UTF-16 units."""
    if shutil.which(engine) is None:
        pytest.skip(f"Native PowerShell parser unavailable: {engine}")
    executables = [
        "C:\\Python\x85\u2028\u2029 O'Brien $() `;\\python.exe",
        "\u2028C:\\Python\u2018\u2019\u201a\u201b\\python.exe\u2029",
        "C:\\Python-\u03b1-\U0001f600\\python.exe",
        "C:\\Python-" + chr(0xDCFF) + "\\python.exe",
    ]
    commands = []
    expected = []
    for relative in ALL_PATHS:
        if not (REPO_ROOT / relative).exists():
            continue
        for executable in executables:
            commands.append(
                _render_command_with_ascii_stderr(
                    _script(script_tree, relative), "win32", executable
                )
            )
            expected.append([executable, "-m", "pip", "install", "--upgrade", "jsonschema>=4.18.0"])
    if not commands:
        pytest.skip("Module selection omits all renderer callers")
    _assert_powershell_arguments(engine, commands, expected)
    for old, new, rejection in (
        ("[char]133", "[int]133", "Unexpected character cast"),
        ("[char]133", "[char]65536", "Unexpected character value"),
        (" + ", " - ", "Unexpected literal operator"),
        ("[char]133", "[char](Get-Item never-read)", "Unexpected character value"),
        ("[char]133", "(Get-Item never-read)", "Unexpected nested command"),
        ("[char]133", "('x' | Out-Null)", "Unexpected nested pipeline"),
        ("[char]133", "('x' > never-written.txt)", "Unexpected nested command"),
        ("[char]133", "([char]133).ToString()", "Unexpected executable expression"),
        ("[char]133", "-[char]133", "Unexpected executable expression"),
    ):
        assert old in commands[0]
        _assert_powershell_rejection(engine, commands[0].replace(old, new, 1), rejection)
    _assert_powershell_rejection(
        engine, "& 'native-executable' ([char]45 + 'm')", "Argument is not a literal string"
    )
    for old, new, rejection in (
        ("$process.WaitForExit(); ", "", "Unexpected process wrapper"),
        ("$global:LASTEXITCODE = $process.ExitCode; ", "", "Unexpected process wrapper"),
        (
            "if ($process.ExitCode -ne 0) { throw 'Python dependency installation failed.' } ",
            "",
            "Unexpected process wrapper",
        ),
        ("$process.Dispose()", "'extra'", "Unexpected process wrapper"),
        ("::Start(", "::StartInfo(", "Unexpected process invocation"),
        (
            "[System.Diagnostics.Process]",
            "[System.Diagnostics.ProcessStartInfo]",
            "Unexpected process invocation",
        ),
        (
            "[System.Diagnostics.ProcessStartInfo]@",
            "[hashtable]@",
            "Unexpected process configuration",
        ),
        ("UseShellExecute=$false", "UseShellExecute=$true", "Shell execution must be disabled"),
        (
            "UseShellExecute=$false",
            "UseShellExecute=(Get-Item never-read)",
            "Shell execution must be disabled",
        ),
        (
            "UseShellExecute=$false",
            "UseShellExecute=$false; Extra='x'",
            "Unexpected process configuration",
        ),
        ("Arguments=", "FileName=", "Invalid PowerShell syntax"),
        ("FileName=", "Other=", "Unexpected process field"),
        ("Arguments='", "Arguments=Get-Item '", "Unexpected process field expression"),
        ("Arguments='", "Arguments='extra'; '", "Invalid PowerShell syntax"),
    ):
        assert old in commands[0]
        _assert_powershell_rejection(engine, commands[0].replace(old, new, 1), rejection)


def test_invalid_example_importer_preserves_validator_class_contract() -> None:
    """The existing no-argument importer still returns the installed validator class."""
    script = _require_path(INVALID_PATH)
    import jsonschema

    namespace = runpy.run_path(str(script), run_name="validator_class_contract_control")
    assert namespace["import_jsonschema_validator"]() is jsonschema.Draft202012Validator


def test_optional_hook_import_preserves_cause(
    invalid_hook_tree: tuple[Path, dict[str, Any]], monkeypatch: Any, caplog: Any
) -> None:
    """A healthy optional predicate precedes a real caught import object."""
    import builtins

    root, namespace = invalid_hook_tree
    inspect_hook = namespace["retains_invalid_examples_hook"]
    caplog.set_level("DEBUG", logger=inspect_hook.__module__)
    assert inspect_hook(root) is True
    original = builtins.__import__
    cause = ModuleNotFoundError("controlled optional YAML absence", name="yaml")

    def unavailable(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "yaml":
            raise cause
        return original(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", unavailable)
        assert inspect_hook(root) is False
    records = [r for r in caplog.records if r.name == inspect_hook.__module__]
    assert len(records) == 1 and records[0].exc_info[1] is cause
    assert "Optional YAML import failed" in records[0].getMessage()


@pytest.mark.parametrize("state", ["numeric", "controlled", "unexpected"])
def test_optional_hook_parser_preserves_cause(
    invalid_hook_tree: tuple[Path, dict[str, Any]], monkeypatch: Any, caplog: Any, state: str
) -> None:
    """The same observed loader works before numeric/parser faults or RuntimeError."""
    import yaml  # type: ignore[import-untyped]

    root, namespace = invalid_hook_tree
    inspect_hook = namespace["retains_invalid_examples_hook"]
    caplog.set_level("DEBUG", logger=inspect_hook.__module__)
    original = yaml.load
    fault = False
    causes = []

    def observed_load(*args: Any, **kwargs: Any) -> Any:
        if fault and state != "numeric":
            error = (
                RuntimeError("controlled parser runtime failure")
                if state == "unexpected"
                else yaml.YAMLError("controlled parser refusal")
            )
            causes.append(error)
            raise error
        try:
            return original(*args, **kwargs)
        except yaml.YAMLError as error:
            causes.append(error)
            raise

    with monkeypatch.context() as patch:
        patch.setattr(yaml, "load", observed_load)
        assert inspect_hook(root) is True
        if state == "numeric":
            path = root / ".pre-commit-config.yaml"
            config = json.loads(path.read_text(encoding="utf-8"))
            prefix = yaml.safe_dump(config) + "value: 1"
            path.write_text(prefix + ":00" * 999 + "\n", encoding="utf-8")
            assert inspect_hook(root) is True
            path.write_text(prefix + ":00" * 1000 + "\n", encoding="utf-8")
        fault = True
        if state == "unexpected":
            with pytest.raises(RuntimeError, match="controlled parser runtime failure"):
                inspect_hook(root)
        else:
            assert inspect_hook(root) is False
    assert len(causes) == 1
    if state == "numeric":
        assert isinstance(causes[0], yaml.constructor.ConstructorError)
        assert causes[0].problem == "exceeded maximum (1000) places"
    records = [r for r in caplog.records if r.name == inspect_hook.__module__]
    if state == "unexpected":
        assert records == []
    else:
        assert len(records) == 1 and records[0].exc_info[1] is causes[0]
        assert "Optional YAML configuration is unusable" in records[0].getMessage()
