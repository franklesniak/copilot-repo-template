"""Assert invalid template-placeholder schema examples are rejected."""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import logging
import os
import shlex
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, cast

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCHEMA_PATH = "schemas/template-placeholders.schema.json"
DEFAULT_INVALID_EXAMPLES_DIR = "schemas/examples/template-placeholders/invalid"
DIAGNOSTIC_LIMIT = 10
HOOK_CONFIG_LIMIT = 128 * 1024
INVALID_EXAMPLES_HOOK = "validate-template-placeholders-invalid-examples"


class PlaceholderExampleValidationError(RuntimeError):
    """Raised when placeholder example validation cannot complete."""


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


def load_json_object(path: Path, display_path: str) -> dict[str, Any]:
    """Load a JSON file that must contain an object."""
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
        raise PlaceholderExampleValidationError(
            f"{display_path}: unable to read file ({error_summary})."
        ) from error
    except json.JSONDecodeError as error:
        raise PlaceholderExampleValidationError(
            f"{display_path}: invalid JSON ({error})."
        ) from error
    if not isinstance(parsed, dict):
        raise PlaceholderExampleValidationError(f"{display_path}: JSON document must be an object.")
    return cast(dict[str, Any], parsed)


def repository_path(repo_root: Path, raw_path: str, field_name: str) -> Path:
    """Resolve a repository-relative path without allowing traversal."""
    candidate = repo_root / raw_path
    resolved = candidate.resolve()
    try:
        resolved.relative_to(repo_root.resolve())
    except ValueError as error:
        raise PlaceholderExampleValidationError(
            f"{field_name} must stay inside the repository: {raw_path}"
        ) from error
    return resolved


def iter_invalid_examples(examples_dir: Path, repo_root: Path) -> tuple[Path, ...]:
    """Return regular invalid example files below ``examples_dir``."""
    if not examples_dir.is_dir():
        raise PlaceholderExampleValidationError(
            f"Invalid example directory does not exist: {examples_dir.relative_to(repo_root).as_posix()}"
        )
    examples: list[Path] = []
    for path in sorted(examples_dir.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        examples.append(path)
    if not examples:
        raise PlaceholderExampleValidationError(
            f"No invalid template-placeholder examples found in {examples_dir.relative_to(repo_root).as_posix()}."
        )
    return tuple(examples)


def retains_invalid_examples_hook(repo_root: Path) -> bool:
    """Return whether repo_root retains the supported default invalid-example hook.

    For example, recognize the literal jsonschema>=4.18.0 dependency and default
    entry, arguments and execution settings. This is not general hook validation.
    Return False for absent, symlinked, oversized or unsupported configuration,
    unavailable optional YAML, filesystem OSError, or handled decoding/parser errors.
    Unexpected failures, such as RuntimeError while reading, propagate.
    """
    path = repo_root / ".pre-commit-config.yaml"
    try:
        if path.is_symlink() or not path.is_file():
            return False
    except OSError:
        return False

    try:
        import yaml as yaml_module  # type: ignore[import-untyped]
        from yaml import YAMLError  # type: ignore[import-untyped]
    except ImportError as error:
        logging.getLogger(__name__).debug(
            "Optional YAML import failed; omit hook advice (%s: %s).",
            type(error).__name__,
            error,
            exc_info=True,
        )
        return False

    # Keep this local constructor aligned with the integer guard in
    # instruction_contract_support.py; standalone copies have an AST parity test.
    # The 1000-place bound follows PyYAML 6.0.5's SafeConstructor.
    try:
        loader_type = yaml_module.SafeLoader
        _ORIGINAL_INTEGER_CONSTRUCTOR = loader_type.yaml_constructors["tag:yaml.org,2002:int"]
        if not callable(_ORIGINAL_INTEGER_CONSTRUCTOR) or not callable(yaml_module.load):
            return False
        if not issubclass(yaml_module.constructor.ConstructorError, YAMLError):
            return False

        class BoundedIntegerSafeLoader(loader_type):
            """Limit base-60 integers while retaining the installed integer constructor."""

            def construct_bounded_yaml_int(self, node: Any) -> Any:
                """Refuse more than 1000 base-60 places before numeric construction."""
                value = self.construct_scalar(node).replace("_", "")
                if value and value[0] in "+-":
                    value = value[1:]
                # Preserve the installed constructor's zero/binary/hex/octal priority.
                if (
                    value
                    and value[0] != "0"
                    and ":" in value
                    and len(value.split(":", maxsplit=1000)) > 1000
                ):
                    raise yaml_module.constructor.ConstructorError(
                        "while constructing a sexagesimal int",
                        node.start_mark,
                        "exceeded maximum (1000) places",
                    )
                return _ORIGINAL_INTEGER_CONSTRUCTOR(self, node)

        BoundedIntegerSafeLoader.add_constructor(
            "tag:yaml.org,2002:int", BoundedIntegerSafeLoader.construct_bounded_yaml_int
        )
    except (AttributeError, LookupError, TypeError) as error:
        # Preserve the optional False policy and the actual unavailable-feature cause.
        logging.getLogger(__name__).debug(
            "Optional YAML features are unavailable; omit hook advice (%s: %s).",
            type(error).__name__,
            error,
            exc_info=True,
        )
        return False

    try:
        with path.open("rb") as stream:
            content = stream.read(HOOK_CONFIG_LIMIT + 1)
    except OSError:
        return False
    if len(content) > HOOK_CONFIG_LIMIT:
        return False
    try:
        config = yaml_module.load(content.decode("utf-8-sig"), Loader=BoundedIntegerSafeLoader)
    except (
        AttributeError,
        LookupError,
        OverflowError,
        RecursionError,
        ValueError,
        YAMLError,
    ) as error:
        logging.getLogger(__name__).debug(
            "Optional YAML configuration is unusable; omit hook advice (%s: %s).",
            type(error).__name__,
            error,
            exc_info=True,
        )
        return False

    repositories = config.get("repos") if isinstance(config, dict) else None
    if not isinstance(repositories, list):
        return False
    for repository in repositories:
        if not isinstance(repository, dict) or repository.get("repo") != "local":
            continue
        hooks = repository.get("hooks")
        if not isinstance(hooks, list):
            continue
        for hook in hooks:
            if not isinstance(hook, dict) or hook.get("id") != INVALID_EXAMPLES_HOOK:
                continue
            dependencies = hook.get("additional_dependencies")
            stages = hook.get("stages", [])
            if stages == []:
                stages = config.get("default_stages", ["pre-commit"])
            return (
                hook.get("entry")
                == "python .github/scripts/validate-placeholder-schema-examples.py"
                and hook.get("language") == "python"
                and isinstance(dependencies, list)
                and "jsonschema>=4.18.0" in dependencies
                and hook.get("args", []) == []
                and hook.get("pass_filenames") is False
                and hook.get("always_run") is True
                and isinstance(stages, list)
                and ("pre-commit" in stages or "commit" in stages)
            )
    return False


def jsonschema_accepts_registry(jsonschema_module: Any) -> bool:
    """Return whether jsonschema_module accepts registry as a validator keyword.

    Inspect Draft202012Validator without constructing it. Accept a keyword-capable
    registry parameter or arbitrary keyword arguments; reject a missing constructor
    or a positional-only registry without keyword support. Return False when
    inspect.signature raises TypeError or ValueError; other failures propagate.
    """
    validator = getattr(jsonschema_module, "Draft202012Validator", None)
    if validator is None:
        return False
    try:
        parameters = inspect.signature(validator).parameters
    except TypeError, ValueError:
        return False
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        or (
            parameter.name == "registry"
            and parameter.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        )
        for parameter in parameters.values()
    )


def _jsonschema_install_steps(repo_root: Path | None) -> str:
    """Describe recovery using the invoking interpreter and only an applicable local hook."""
    hook_remedy = ""
    if repo_root == REPO_ROOT and retains_invalid_examples_hook(REPO_ROOT):
        hook_remedy = (
            "From this repository's root, you can also run the pre-commit hook with "
            "`pre-commit run validate-template-placeholders-invalid-examples`; "
            "that hook declares this dependency. "
        )
    return (
        f"Invalid placeholder example validation requires jsonschema>=4.18.0. "
        f"If this interpreter is externally managed, create a virtual environment and use "
        f"that environment's Python for both installation and this command. "
        f"{hook_remedy}Install or upgrade with "
        f"{_dependency_install_command('jsonschema>=4.18.0')}"
    )


def _import_jsonschema_dependencies(repo_root: Path | None = None) -> tuple[Any, Any, Any]:
    """Resolve the required validator and all companions before validation."""
    dependency = "jsonschema"
    try:
        jsonschema_module = cast(Any, importlib.import_module(dependency))
        dependency = "referencing"
        referencing_module = cast(Any, importlib.import_module(dependency))
        dependency = "referencing.exceptions"
        referencing_errors = cast(Any, importlib.import_module(dependency))
    except ImportError as error:
        known_imports = {
            "jsonschema",
            "referencing",
            "referencing.jsonschema",
            "referencing.exceptions",
        }
        missing_name = error.name
        if missing_name is not None and missing_name in known_imports:
            dependency = missing_name
        if isinstance(error, ModuleNotFoundError) and missing_name in known_imports:
            detail = f"Unable to import {dependency}. "
        else:
            error.add_note(
                f"Invalid placeholder example validation could not load the required jsonschema>=4.18.0 "
                f"dependency bundle while importing {dependency}."
            )
            detail = (
                f"Required dependency loading failed while importing {dependency}. "
                f"If the requirement is already installed, inspect the active environment "
                f"for a broken or shadowed dependency. "
            )
        raise PlaceholderExampleValidationError(
            detail + _jsonschema_install_steps(repo_root)
        ) from error
    if not jsonschema_accepts_registry(jsonschema_module):
        raise PlaceholderExampleValidationError(
            "jsonschema Draft202012Validator is unavailable or does not support the registry keyword. "
            + _jsonschema_install_steps(repo_root)
        )
    return jsonschema_module.Draft202012Validator, referencing_module, referencing_errors


def import_jsonschema_validator(repo_root: Path | None = None) -> Any:
    """Resolve the required dependency bundle and return Draft202012Validator.

    Load jsonschema and used referencing companions, then check registry keyword
    support without constructing a validator. Raise PlaceholderExampleValidationError
    for guarded ImportErrors or unavailable capability. Preserve original import
    failures as causes when constructing their domain errors. ModuleNotFoundError for
    a known bundle name keeps absence wording; other guarded ImportErrors receive a
    context note. Unexpected hook-inspection errors propagate before domain error
    construction. Other failures propagate. repo_root enables hook advice
    only for this script's root with the supported default hook; None disables it.
    Successful imports do not inspect hooks.
    """
    return _import_jsonschema_dependencies(repo_root)[0]


def validation_errors_for(
    validator: Any,
    example: dict[str, Any],
    referencing_errors: Any,
) -> tuple[str, ...]:
    """Return bounded error messages from validator for the supplied example mapping.

    Use the already loaded referencing_errors module to translate Unresolvable into
    PlaceholderExampleValidationError. Return an empty tuple for an accepted example;
    other iteration failures propagate.
    """
    try:
        errors = sorted(validator.iter_errors(example), key=lambda error: error.json_path)
    except referencing_errors.Unresolvable as error:
        raise PlaceholderExampleValidationError(
            "Unable to resolve a placeholder example schema reference."
        ) from error
    return tuple(f"{error.json_path}: {error.message}" for error in errors[:DIAGNOSTIC_LIMIT])


def validate_invalid_examples(
    *,
    repo_root: Path,
    schema_path: Path,
    examples_dir: Path,
) -> tuple[str, ...]:
    """Return failure messages for examples that unexpectedly pass schema validation.

    Expect caller-provided schema_path and examples_dir beneath repo_root; return an
    empty tuple when all examples are rejected. Default paths permit hook advice only
    when the dependency resolver verifies this script's root and supported hook.
    Raise PlaceholderExampleValidationError for required-import/capability failures,
    handled file-read, JSON/object-shape, missing/empty example-directory, or unresolved
    example-reference failures. Domain errors for failed imports retain the original
    ImportError as cause. Unexpected hook-inspection errors propagate before domain
    error construction. Other decoding, later schema-library and unexpected failures
    propagate.
    """
    uses_default_inputs = (
        schema_path == repo_root / DEFAULT_SCHEMA_PATH
        and examples_dir == repo_root / DEFAULT_INVALID_EXAMPLES_DIR
    )
    validator_class, referencing_module, referencing_errors = _import_jsonschema_dependencies(
        repo_root if uses_default_inputs else None
    )
    schema = load_json_object(schema_path, schema_path.relative_to(repo_root).as_posix())
    validator = validator_class(schema, registry=referencing_module.Registry())
    failures: list[str] = []
    for example_path in iter_invalid_examples(examples_dir, repo_root):
        relative_example_path = example_path.relative_to(repo_root).as_posix()
        example = load_json_object(example_path, relative_example_path)
        errors = validation_errors_for(validator, example, referencing_errors)
        if not errors:
            failures.append(f"{relative_example_path}: expected rejection but validation passed.")
    return tuple(failures)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    """Parse the explicit argv sequence into repository, schema and example options.

    Return an argparse Namespace with unresolved path strings and repo_root set to
    None when --repo-root is omitted. Help explains the default-hook advice limit;
    parsing loads no schema validation dependency. argparse raises SystemExit for
    help or invalid arguments.
    """
    parser = argparse.ArgumentParser(
        description="Assert invalid template-placeholder schema examples are rejected.",
        epilog=(
            "Hook advice is limited to the template's default hook definition, including the "
            "literal jsonschema>=4.18.0 dependency. Customized hooks can remain valid; use the "
            "direct installation command when automatic advice is unavailable."
        ),
    )
    parser.add_argument("--repo-root", default=None, help="Repository root.")
    parser.add_argument(
        "--schema",
        default=DEFAULT_SCHEMA_PATH,
        help=f"Schema path relative to the repository root. Default: {DEFAULT_SCHEMA_PATH}",
    )
    parser.add_argument(
        "--invalid-examples",
        default=DEFAULT_INVALID_EXAMPLES_DIR,
        help=(
            "Invalid examples directory relative to the repository root. "
            f"Default: {DEFAULT_INVALID_EXAMPLES_DIR}"
        ),
    )
    return parser.parse_args(argv)


def print_failures(failures: Iterable[str]) -> None:
    """Print validation failures."""
    failure_items = tuple(failures)
    if not failure_items:
        print("Invalid template-placeholder examples were rejected.")
        return
    print("Invalid template-placeholder example validation failed:")
    for failure in failure_items:
        print(f"  - {failure}")


def main(argv: Sequence[str] | None = None) -> int:
    """Run invalid-example validation."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        repo_root = Path(args.repo_root).expanduser().resolve() if args.repo_root else REPO_ROOT
        if not repo_root.is_dir():
            raise PlaceholderExampleValidationError("Repository root does not exist.")
        schema_path = repository_path(repo_root, args.schema, "--schema")
        examples_dir = repository_path(repo_root, args.invalid_examples, "--invalid-examples")
        failures = validate_invalid_examples(
            repo_root=repo_root,
            schema_path=schema_path,
            examples_dir=examples_dir,
        )
    except PlaceholderExampleValidationError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    print_failures(failures)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
