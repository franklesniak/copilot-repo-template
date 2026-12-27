"""Reject ambiguous policy inputs without requiring downstream YAML linting."""

from __future__ import annotations

import ast
import importlib.util
import json
import locale
import os
import platform
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import IO, Any

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
sys.path.insert(0, str(ROOT / ".template-sync/scripts"))

import instruction_contract_core as core  # noqa: E402
import instruction_contract_support as support  # noqa: E402
import materialize_downstream_adoption as materializer  # noqa: E402
import template_sync_materialization_helpers as helpers  # noqa: E402

pytestmark = pytest.mark.upstream_template_only

YAML_LOADER_SELECTION = (
    "loader = InstructionProfileSafeLoader if instruction_profile else UniqueKeySafeLoader"
)

RUNTIME = (
    ".github/scripts/instruction_contract_core.py",
    ".github/scripts/instruction_contract_support.py",
    ".github/scripts/validate_instruction_profile.py",
    "schemas/instruction-profile.schema.json",
    "schemas/instruction-contracts.schema.json",
)
PROFILE = (
    "version: 1\n"
    "mode: standalone\n"
    "modules: [agent-instructions, instruction-enforcement, github-actions, agent-codex]\n"
    "exceptions: []\n"
)
CATALOG = (
    "instruction_contracts:\n"
    "  - path: AGENTS.md\n"
    "    requires_modules: [agent-codex]\n"
    '    required_phrases: ["Agents MUST validate.", "Agents MUST preserve authority."]\n'
)
WEAK_CATALOG = (
    "instruction_contracts:\n"
    "  - path: AGENTS.md\n"
    "    requires_modules: [agent-codex]\n"
    '    required_phrases: ["Agents MUST validate."]\n'
)


def write(root: Path, relative: str, text: str) -> Path:
    """Write a fixture file with deterministic encoding."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def deploy(root: Path) -> None:
    """Copy only the retained standalone runtime, without sync or baseline files."""
    for relative in RUNTIME:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    write(root, ".github/instruction-profile.yml", PROFILE)
    write(root, ".github/instruction-contracts.yml", CATALOG)
    write(root, "AGENTS.md", "Agents MUST validate.\nAgents MUST preserve authority.\n")
    assert not (root / ".template-sync").exists()
    assert not (root / ".pre-commit-config.yaml").exists()
    assert not (root / "pyproject.toml").exists()


def run_profile(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the physically independent validator and preserve its native result."""
    return subprocess.run(
        [sys.executable, str(root / RUNTIME[2]), "--repo-root", str(root)],
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("one: {value: 1}\ntwo: {value: 2}\n", {"one": {"value": 1}, "two": {"value": 2}}),
        ("one: &name value\ntwo: *name\n", {"one": "value", "two": "value"}),
        (
            "base: &base {value: 1}\ncopy: {<<: *base, value: 2}\n",
            {"base": {"value": 1}, "copy": {"value": 2}},
        ),
        (
            "base: &base {value: 1}\ncopy: {value: 2, <<: *base}\n",
            {"base": {"value": 1}, "copy": {"value": 2}},
        ),
        (
            "one: &one {value: 1}\ntwo: &two {value: 2, other: 3}\ncopy: {<<: [*one, *two]}\n",
            {
                "one": {"value": 1},
                "two": {"value": 2, "other": 3},
                "copy": {"value": 1, "other": 3},
            },
        ),
        (
            (
                "base: &base {value: 1}\nnext: &next {<<: *base, value: 2}\n"
                "copy: {<<: *next}\nalias: *next\n"
            ),
            {
                "base": {"value": 1},
                "next": {"value": 2},
                "copy": {"value": 2},
                "alias": {"value": 2},
            },
        ),
        (
            'base: &base {value: 1}\ncopy: {<<: *base, "<<": literal}\n',
            {"base": {"value": 1}, "copy": {"value": 1, "<<": "literal"}},
        ),
        ("=: value\n", {"=": "value"}),
        ("items: [{value: 1}, {value: 2}]\n", {"items": [{"value": 1}, {"value": 2}]}),
    ],
)
def test_yaml_preserves_safe_mapping_semantics(text: str, expected: dict[str, Any]) -> None:
    """Fixed outputs protect merge precedence, aliases and independent mappings."""
    assert support.parse_yaml_mapping(text, "policy.yml") == expected


@pytest.mark.parametrize(
    "text",
    [
        "value: 1\nvalue: 2\n",
        "value: 1\nvalue: 1\n",
        'value: 1\n"value": 2\n',
        "outer:\n  value: 1\n  value: 2\n",
        "{value: 1, value: 2}",
        "items:\n  - value: 1\n    value: 2\n",
        "base: &base {value: 1, value: 2}\ncopy: {<<: *base}\n",
        "copy: {<<: {value: 1, value: 2}}\n",
        "copy: {<<: {one: 1}, <<: {two: 2}}\n",
        "true: first\n1: second\n",
        "0xB: first\n11: second\n",
        "&name value: first\n*name: second\n",
        '=: first\n"=": second\n',
    ],
)
def test_yaml_rejects_duplicate_explicit_keys(text: str) -> None:
    """Duplicates fail before a later key can discard the first value."""
    with pytest.raises(
        support.TemplateSyncMaterializationError, match="duplicate explicit"
    ) as error:
        support.parse_yaml_mapping(text, "policy.yml")
    assert "policy.yml" in str(error.value)
    assert "line " in str(error.value)
    assert isinstance(error.value.__cause__, yaml.YAMLError)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("? [one, two]\n: value\n", "unhashable key"),
        ("value: !Custom value\n", "constructor"),
        ("value: !!python/object/apply:builtins.str []\n", "constructor"),
        ("value: [\n", "Invalid YAML"),
        ("value: 1\n---\nvalue: 2\n", "Invalid YAML"),
        ("", "must contain a YAML mapping"),
        ("[]", "must contain a YAML mapping"),
        ("scalar", "must contain a YAML mapping"),
    ],
)
def test_yaml_retains_safe_loader_and_shape_failures(text: str, message: str) -> None:
    """A duplicate check must not enable unsafe tags or bypass mapping validation."""
    with pytest.raises(support.TemplateSyncMaterializationError, match=message):
        support.parse_yaml_mapping(text, "policy.yml")


def test_yaml_loader_isolation_and_input_limit(tmp_path: Path) -> None:
    """Custom parsing leaves global loaders unchanged and retains pre-decode bounds."""
    assert yaml.safe_load("value: 1\nvalue: 2\n") == {"value": 2}
    text = "\ufeffvalue: 1\n"
    path = write(tmp_path, "policy.yml", text)
    length = len(text.encode("utf-8"))
    assert support.load_yaml_mapping(path, tmp_path, maximum_bytes=length) == {"value": 1}
    with pytest.raises(support.TemplateSyncMaterializationError, match="input limit"):
        support.load_yaml_mapping(path, tmp_path, maximum_bytes=length - 1)
    with pytest.raises(support.TemplateSyncMaterializationError, match="Unable to read"):
        support.load_yaml_mapping(tmp_path / "missing.yml", tmp_path)


def test_standalone_positive_and_missing_obligation(tmp_path: Path) -> None:
    """An independent native control proves that the retained obligation matters."""
    deploy(tmp_path)
    valid = run_profile(tmp_path)
    assert valid.returncode == 0, valid.stderr
    assert "Contracts checked: 1" in valid.stdout
    write(tmp_path, "AGENTS.md", "Agents MUST validate.\n")
    invalid = run_profile(tmp_path)
    assert invalid.returncode == 1, invalid.stderr
    assert "missing required phrase: Agents MUST preserve authority." in invalid.stdout


@pytest.mark.parametrize("case", ["modules", "catalog", "nested-phrases"])
def test_standalone_duplicate_guard_and_restoration_mutant(tmp_path: Path, case: str) -> None:
    """Restoring the old loader makes the fixed native failure oracle detect a bypass."""
    deploy(tmp_path)
    write(tmp_path, "AGENTS.md", "Agents MUST validate.\n")
    if case == "modules":
        write(
            tmp_path,
            ".github/instruction-profile.yml",
            PROFILE + "modules: [agent-instructions, instruction-enforcement, github-actions]\n",
        )
    elif case == "catalog":
        write(tmp_path, ".github/instruction-contracts.yml", CATALOG + WEAK_CATALOG)
    else:
        write(
            tmp_path,
            ".github/instruction-contracts.yml",
            CATALOG + '    required_phrases: ["Agents MUST validate."]\n',
        )
    invalid = run_profile(tmp_path)
    assert invalid.returncode == 1, (invalid.stdout, invalid.stderr)
    assert "duplicate explicit mapping key" in invalid.stderr

    path = tmp_path / RUNTIME[1]
    original = path.read_text(encoding="utf-8")
    active_loader = "InstructionProfileSafeLoader" if case == "modules" else "UniqueKeySafeLoader"
    restored = YAML_LOADER_SELECTION.replace(active_loader, "yaml.SafeLoader")
    assert original.count(YAML_LOADER_SELECTION) == 1
    path.write_text(original.replace(YAML_LOADER_SELECTION, restored, 1), encoding="utf-8")
    mutant = run_profile(tmp_path)
    assert mutant.returncode == 0, (mutant.stdout, mutant.stderr)
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1, "Duplicate policy must fail."


def test_schema_checks_remain_after_yaml_loading(tmp_path: Path) -> None:
    """Unique schema-invalid inputs fail, while malformed YAML fails before the schema read."""
    deploy(tmp_path)
    write(tmp_path, ".github/instruction-profile.yml", PROFILE.replace("version: 1", "version: 2"))
    result = run_profile(tmp_path)
    assert result.returncode == 1
    assert "Schema validation failed" in result.stderr
    path = write(tmp_path, "duplicate.yml", "key: one\nkey: two\n")
    with pytest.raises(support.TemplateSyncMaterializationError, match="duplicate explicit"):
        core.load_schema_validated_yaml(path, tmp_path / "absent-schema.json", tmp_path)


def test_marker_consumer_rejects_duplicate_modules(tmp_path: Path) -> None:
    """The shared marker ingress rejects ambiguity without a YAML lint invocation."""
    text = (
        "template_sync:\n"
        "  source_repo: https://github.com/franklesniak/copilot-repo-template.git\n"
        "  included_modules: [baseline]\n"
    )
    marker = write(tmp_path, ".template-sync/marker.yml", text)
    schema = tmp_path / "schemas/template-sync-marker.schema.json"
    schema.parent.mkdir()
    shutil.copyfile(ROOT / "schemas/template-sync-marker.schema.json", schema)
    document = core.load_schema_validated_yaml(marker, schema, tmp_path)
    assert document["template_sync"]["included_modules"] == ["baseline"]
    marker.write_text(text + "  included_modules: [github-actions]\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / ".template-sync/scripts/validate_marker.py"),
            "--repo-root",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "duplicate explicit mapping key" in result.stderr


@pytest.mark.parametrize("field", ["included_modules", "included_modules_csv"])
def test_materializer_yaml_duplicates_fail_before_writes(tmp_path: Path, field: str) -> None:
    """Native argument parsing cannot silently discard a selected enforcement module."""
    value = "[baseline]" if field == "included_modules" else "baseline"
    path = write(tmp_path, "operator.yaml", f"{field}: {value}\n{field}: {value}\n")
    target = tmp_path / "uncreated-target"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / ".template-sync/scripts/materialize_downstream_adoption.py"),
            "--args-file",
            str(path),
            "--target-root",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "--args-file" in result.stderr
    assert "duplicate explicit mapping key" in result.stderr
    assert not target.exists()


def test_materializer_yaml_args_preserve_bom_paths_and_cli_precedence(tmp_path: Path) -> None:
    """External operator files keep their read contract and family-level CLI override."""
    path = write(tmp_path, "operator.yaml", "\ufeffincluded_modules: [baseline]\n")
    assert materializer.load_yaml_args_file(path) == {"included_modules": ["baseline"]}
    parsed = materializer.parse_args(
        ["--args-file", str(path), "--included-module", "github-actions"]
    )
    assert parsed.included_modules == ["github-actions"]


@pytest.mark.parametrize(
    "text",
    [
        '{"value":1,"value":2}',
        '{"outer":{"value":1,"value":2}}',
        '{"items":[{"value":1,"value":2}]}',
        '{"value":1,"v\\u0061lue":2}',
    ],
)
def test_json_rejects_duplicate_decoded_names(text: str) -> None:
    """JSON object pairs are checked before a later name overwrites the first."""
    with pytest.raises(support.TemplateSyncMaterializationError, match="duplicate object key"):
        support.parse_json_mapping(text, "schema.json")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('{"value":1,}', "Invalid JSON"),
        ("value: 1", "Invalid JSON"),
        ('{"value": /* comment */ 1}', "Invalid JSON"),
        ("[]", "must contain a JSON object"),
        ("null", "must contain a JSON object"),
    ],
)
def test_json_preserves_syntax_and_object_errors(text: str, message: str) -> None:
    """The YAML adapter must not broaden the strict JSON input dialect."""
    with pytest.raises(support.TemplateSyncMaterializationError, match=message):
        support.parse_json_mapping(text, "schema.json")


def test_json_valid_keys_order_and_read_bound(tmp_path: Path) -> None:
    """Independent objects, escaped names and byte limits retain their meaning."""
    text = '{"second":{"value":2},"first":{"value":1},"\\u0061":true}'
    expected = {"second": {"value": 2}, "first": {"value": 1}, "a": True}
    assert support.parse_json_mapping(text, "schema.json") == expected
    assert list(support.parse_json_mapping(text, "schema.json")) == ["second", "first", "a"]
    path = write(tmp_path, "schema.json", text)
    assert support.load_json_mapping(path, tmp_path, maximum_bytes=len(text)) == expected
    with pytest.raises(support.TemplateSyncMaterializationError, match="input limit"):
        support.load_json_mapping(path, tmp_path, maximum_bytes=len(text) - 1)


def test_standalone_duplicate_schema_guard_and_restoration_mutant(tmp_path: Path) -> None:
    """The real standalone schema path cannot silently discard required constraints."""
    deploy(tmp_path)
    schema = write(
        tmp_path,
        "schemas/instruction-contracts.schema.json",
        '{"type":"object","required":["mandatory"]}',
    )
    missing = run_profile(tmp_path)
    assert missing.returncode == 1
    assert "Schema validation failed" in missing.stderr
    schema.write_text('{"type":"object","required":["mandatory"],"required":[]}', encoding="utf-8")
    duplicate = run_profile(tmp_path)
    assert duplicate.returncode == 1
    assert "duplicate object key 'required'" in duplicate.stderr
    path = tmp_path / RUNTIME[1]
    original = path.read_text(encoding="utf-8")
    guarded = "json.loads(text, object_pairs_hook=unique_object)"
    assert original.count(guarded) == 1
    path.write_text(original.replace(guarded, "json.loads(text)"), encoding="utf-8")
    mutant = run_profile(tmp_path)
    assert mutant.returncode == 0, (mutant.stdout, mutant.stderr)
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1, "Duplicate schema constraints must fail."


@pytest.mark.parametrize("field", ["included_modules", "included_modules_csv"])
def test_materializer_json_duplicates_fail_before_writes(tmp_path: Path, field: str) -> None:
    """The JSON argument route must reject the same ambiguous module selection."""
    value = '["baseline"]' if field == "included_modules" else '"baseline"'
    path = write(tmp_path, "operator.json", f'{{"{field}":{value},"{field}":{value}}}')
    target = tmp_path / "uncreated-target"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / ".template-sync/scripts/materialize_downstream_adoption.py"),
            "--args-file",
            str(path),
            "--target-root",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "--args-file" in result.stderr
    assert "duplicate object key" in result.stderr
    assert not target.exists()


def test_materializer_json_args_preserve_bom_paths_and_cli_precedence(tmp_path: Path) -> None:
    """JSON operator files keep their read contract and family-level CLI override."""
    path = write(tmp_path, "operator.json", '\ufeff{"included_modules":["baseline"]}')
    assert materializer.load_json_args_file(path) == {"included_modules": ["baseline"]}
    parsed = materializer.parse_args(
        ["--args-file", str(path), "--included-module", "github-actions"]
    )
    assert parsed.included_modules == ["github-actions"]


@pytest.mark.parametrize("file_format", ["yaml", "json"])
def test_materializer_args_loader_restoration_mutant(tmp_path: Path, file_format: str) -> None:
    """An independent selected-module oracle detects either shared decoder's removal."""
    scripts = tmp_path / ".template-sync/scripts"
    shutil.copytree(
        ROOT / ".template-sync/scripts", scripts, ignore=shutil.ignore_patterns("__pycache__")
    )
    for relative in RUNTIME[:2]:
        write(tmp_path, relative, (ROOT / relative).read_text(encoding="utf-8"))
    retained = "[agent-instructions, instruction-enforcement, github-actions, agent-codex]"
    omitted = "[agent-instructions, github-actions]"
    if file_format == "yaml":
        text = f"included_modules: {retained}\nincluded_modules: {omitted}\n"
        guarded = YAML_LOADER_SELECTION
        restored = guarded.replace("UniqueKeySafeLoader", "yaml.SafeLoader")
    else:
        text = (
            '{"included_modules":["agent-instructions","instruction-enforcement",'
            '"github-actions","agent-codex"],'
            '"included_modules":["agent-instructions","github-actions"]}'
        )
        guarded = "json.loads(text, object_pairs_hook=unique_object)"
        restored = "json.loads(text)"
    path = write(tmp_path, f"operator.{file_format}", text)
    command = [
        sys.executable,
        "-c",
        (
            "import json,sys; sys.path.insert(0,sys.argv[1]); "
            "import materialize_downstream_adoption as m; "
            "print(json.dumps(m.parse_args(['--args-file',sys.argv[2]]).included_modules))"
        ),
        str(scripts),
        str(path),
    ]
    rejected = subprocess.run(command, capture_output=True, text=True, check=False)
    assert rejected.returncode == 1
    assert "duplicate" in rejected.stderr
    support_path = tmp_path / RUNTIME[1]
    original = support_path.read_text(encoding="utf-8")
    assert original.count(guarded) == 1
    support_path.write_text(original.replace(guarded, restored), encoding="utf-8")
    mutant = subprocess.run(command, capture_output=True, text=True, check=False)
    assert mutant.returncode == 0, mutant.stderr
    assert json.loads(mutant.stdout) == ["agent-instructions", "github-actions"]
    with pytest.raises(AssertionError):
        assert mutant.returncode == 1, "Ambiguous applicability must fail."


@pytest.mark.parametrize("kind", ["json", "yaml"])
def test_caller_resolved_external_mapping_preserves_loading_and_guards(
    tmp_path: Path, kind: str
) -> None:
    """External shared schemas still load, while duplicate rejection remains active."""
    marker_root = tmp_path / "marker-repository"
    marker_root.mkdir()
    source = tmp_path / f"external-schema.{kind}"
    loader = support.load_json_mapping if kind == "json" else support.load_yaml_mapping
    valid = '{"required": ["mandatory"]}' if kind == "json" else "required: [mandatory]\n"
    source.write_text(valid, encoding="utf-8")
    assert loader(source, marker_root) == {"required": ["mandatory"]}
    duplicate = (
        '{"required": ["mandatory"], "required": []}'
        if kind == "json"
        else "required: [mandatory]\nrequired: []\n"
    )
    source.write_text(duplicate, encoding="utf-8")
    with pytest.raises(support.TemplateSyncMaterializationError, match="duplicate") as caught:
        loader(source, marker_root)
    assert source.name in str(caught.value)
    assert str(tmp_path) not in str(caught.value)


def test_merge_preserves_typed_keys_and_overridden_value_errors() -> None:
    """Check distinct typed keys and diagnostics on overwritten values."""
    result = support.parse_yaml_mapping(
        "a: &a {1: number, '1': text}\nsettings: {<<: *a}\n", "policy.yml"
    )
    assert list(result["settings"].items()) == [(1, "number"), ("1", "text")]
    with pytest.raises(support.TemplateSyncMaterializationError, match="!unknown") as caught:
        support.parse_yaml_mapping(
            "settings: {<<: [{label: final}, {label: !unknown ignored}]}\n", "policy.yml"
        )
    native = caught.value.__cause__
    assert isinstance(native, yaml.constructor.ConstructorError)
    assert native.problem_mark is not None
    assert native.problem_mark.column == 40


@pytest.mark.parametrize("tag", ["pairs", "omap"])
def test_merge_preserves_marked_item_count_on_verified_runtime(tag: str, monkeypatch: Any) -> None:
    """Preserve marked counts through the 6.0.3 bypass and 6.0.4/6.0.5 projection."""
    assert yaml.__version__ in ("6.0.3", "6.0.4", "6.0.5")
    source = (
        "defaults: &defaults {<<: {group: shared}, team: tools, mode: review, label: fixture}\n"
        f"ordered: !!{tag} [*defaults]\n"
    )
    with pytest.raises(support.TemplateSyncMaterializationError) as native:
        support.parse_yaml_mapping(source, "policy.yml")
    original = native.value.__cause__
    assert isinstance(original, yaml.constructor.ConstructorError)
    assert original.problem == "expected a single mapping item, but found 4 items"

    shared = (
        "field: &field status\n"
        "value: &value ready\n"
        "profile: &profile {<<: [{*field : *value}, {*field : *value}, {*field : *value}]}\n"
        f"ordered: !!{tag} [*profile]\n"
    )
    with pytest.raises(support.TemplateSyncMaterializationError) as finite:
        support.parse_yaml_mapping(shared, "policy.yml")
    corrected = finite.value.__cause__
    assert isinstance(corrected, yaml.constructor.ConstructorError)
    assert corrected.problem == "expected a single mapping item, but found 3 items"
    assert corrected.args[2] == corrected.problem
    assert corrected.context_mark is not None and corrected.problem_mark is not None
    assert corrected.context_mark.line == 3
    assert corrected.problem_mark.line == 2

    # Use ordinary data with a low simulated reporting limit.
    monkeypatch.setattr(support, "_YAML_COUNT_OVERFLOW", 3)
    with pytest.raises(support.TemplateSyncMaterializationError) as bounded:
        support.parse_yaml_mapping(source, "policy.yml")
    repaired = bounded.value.__cause__
    assert isinstance(repaired, yaml.constructor.ConstructorError)
    # The legacy loader bypasses the projection and its simulated reporting limit.
    expected = (
        "expected a single mapping item, but found 4 items"
        if yaml.__version__ == "6.0.3"
        else "expected a single mapping item, but found more than the supported item count"
    )
    assert repaired.problem == expected
    assert repaired.args[2] == repaired.problem
    assert original.context_mark is not None and original.problem_mark is not None
    assert repaired.context_mark is not None
    assert repaired.context_mark.line == original.context_mark.line
    assert repaired.problem_mark is not None
    assert repaired.problem_mark.column == original.problem_mark.column


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("reader", ["strict", "profile", "permissive", "replacement"])
def test_merge_keeps_first_source_value_for_shared_aliased_key(
    reverse: bool, reader: str, integer_reader_modules: dict[str, Any]
) -> None:
    """Distinct source values sharing one key node keep declared merge precedence."""
    sources = "*second, *first" if reverse else "*first, *second"
    text = (
        "key: &key setting\n"
        "first: &first {*key : first}\n"
        "second: &second {*key : second}\n"
        f"result: {{<<: [{sources}]}}\n"
    )
    if reader == "replacement":
        result = integer_reader_modules["replacement"].parse_unique_yaml(text, yaml)
    elif reader == "permissive":
        result = support.load_permissive_yaml(text)
    else:
        result = support.parse_yaml_mapping(
            text, "operator.yml", instruction_profile=reader == "profile"
        )
    assert result["first"] == {"setting": "first"}
    assert result["second"] == {"setting": "second"}
    assert result["result"] == {"setting": "second" if reverse else "first"}


def test_permissive_merge_refuses_malformed_discarded_source() -> None:
    """A later merge directive cannot hide an invalid original source."""
    assert support.load_permissive_yaml("settings: {<<: {label: final}}\n") == {
        "settings": {"label": "final"}
    }
    with pytest.raises(yaml.constructor.ConstructorError, match="expected a mapping.*scalar"):
        support.load_permissive_yaml("settings: {<<: [ordinary], <<: {label: final}}\n")


def test_merge_admission_keeps_one_plan_record_per_directive() -> None:
    """A sequence of merge sources is held by reference in the plan."""
    root = yaml.compose(
        "settings: {<<: [{role: review}, {owner: tools}, {status: ready}]}",
        Loader=yaml.SafeLoader,
    )
    assert isinstance(root, yaml.nodes.MappingNode)
    mapping = root.value[0][1]
    assert isinstance(mapping, yaml.nodes.MappingNode)
    key, sources = mapping.value[0]
    reader = support._YamlMergeCompatibilityLoader()
    reader._yaml = yaml
    reader._prepare_merges(root)
    own, directives = reader._merge_plans[mapping]
    assert own == []
    assert directives == [(sources, key.start_mark)]


def test_merge_dependency_diagnostic_marks_abstract_graph_edge(monkeypatch: Any) -> None:
    """Check the guard without giving recursive YAML to a loader."""

    class Vertex:
        def __init__(self, mark: Any) -> None:
            self.start_mark = mark

    first = yaml.error.Mark("fixture", 0, 0, 0, "", 0)
    second = yaml.error.Mark("fixture", 0, 1, 1, "", 0)
    owner, dependency = Vertex(first), Vertex(second)
    reader = support._YamlMergeCompatibilityLoader()
    reader._yaml = yaml
    reader._merge_plans = {
        owner: ([], [(dependency, first)]),
        dependency: ([], [(owner, second)]),
    }
    monkeypatch.setattr(reader, "_merge_sources", iter)
    with pytest.raises(
        support.YamlMergeCompatibilityError, match="recursive YAML merges"
    ) as caught:
        reader._reject_recursive_merges()
    assert isinstance(caught.value, yaml.constructor.ConstructorError)
    assert caught.value.problem_mark is second


@pytest.mark.parametrize("read_error", [OSError, KeyError])
def test_unreadable_yaml_version_preserves_parse_error_precedence(
    read_error: type[Exception],
) -> None:
    """One failed version read is an unknown runtime only for semantic merges."""

    class UnreadableVersion:
        reads = 0

        def __getattr__(self, name: str) -> Any:
            if name == "__version__":
                self.reads += 1
                raise read_error("unavailable")
            return getattr(yaml, name)

    module = UnreadableVersion()
    load = support._load_yaml_with_merge_compatibility
    assert load(
        "key: {'<<': literal}",
        module,
        support.UniqueKeySafeLoader,
        dependency_error=support.TemplateSyncMaterializationError,
    ) == {"key": {"<<": "literal"}}
    assert module.reads == 1
    with pytest.raises(yaml.YAMLError, match="expected"):
        load(
            "[",
            module,
            support.UniqueKeySafeLoader,
            dependency_error=support.TemplateSyncMaterializationError,
        )
    assert module.reads == 2
    with pytest.raises(support.YamlMergeCompatibilityError, match="PyYAML unknown") as caught:
        load(
            "first: {<<: {name: plain}}\nsecond: {<<: {name: other}}\n",
            module,
            support.UniqueKeySafeLoader,
            dependency_error=support.TemplateSyncMaterializationError,
        )
    assert caught.value.problem_mark.line == 0
    assert module.reads == 3


def load_integer_reader_modules() -> dict[str, Any]:
    """Load real standalone readers without invoking their CLI entry points."""
    modules = {}
    for name, relative in {
        "replacement": ".github/scripts/replace-template-placeholders.py",
        "workflow": ".github/scripts/validate_workflow_security.py",
        "hook": ".github/scripts/validate-placeholder-schema-examples.py",
    }.items():
        spec = importlib.util.spec_from_file_location(f"integer_limit_{name}", ROOT / relative)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        modules[name] = module
    return modules


@pytest.fixture(scope="module")
def integer_reader_modules() -> dict[str, Any]:
    """Share the ordinary module builder with isolated real-runtime checks."""
    return load_integer_reader_modules()


@pytest.mark.parametrize(
    "route",
    [
        "strict",
        "profile",
        "permissive",
        "sync-strict",
        "sync-permissive",
        "replacement",
        "args",
        "workflow",
    ],
)
def test_bounded_integer_public_reader_boundaries(
    tmp_path: Path, integer_reader_modules: dict[str, Any], route: str
) -> None:
    """Every public route accepts 1000 places and refuses 1001 with its existing wrapper."""
    source = tmp_path / "operator.yaml"
    replacement = integer_reader_modules["replacement"]
    readers = {
        "strict": lambda text: support.parse_yaml_mapping(text, "operator.yaml"),
        "profile": lambda text: support.parse_yaml_mapping(
            text, "operator.yaml", instruction_profile=True
        ),
        "permissive": support.load_permissive_yaml,
        "sync-strict": lambda text: helpers.parse_yaml_mapping(text, "operator.yaml"),
        "sync-permissive": helpers.load_permissive_yaml,
        "replacement": lambda _text: replacement.load_yaml_mapping(source, "operator.yaml"),
        "args": lambda _text: replacement.load_yaml_args_file(source),
        "workflow": integer_reader_modules["workflow"].parse_yaml,
    }
    read = readers[route]
    registry = yaml.SafeLoader.yaml_constructors
    contents = registry.copy()
    for prefix in ("", "-", "+", "!!int "):
        scalar = prefix + "1" + ":00" * 999
        text = f"value: {scalar}\n"
        source.write_text(text, encoding="utf-8")
        expected = -(60**999) if prefix == "-" else 60**999
        assert read(text) == {"value": expected}
        text = f"value: {scalar}:00\n"
        source.write_text(text, encoding="utf-8")
        error_types = (
            yaml.YAMLError,
            support.TemplateSyncMaterializationError,
            replacement.PlaceholderError,
            integer_reader_modules["workflow"].PolicyError,
        )
        with pytest.raises(error_types, match=r"exceeded maximum \(1000\) places") as caught:
            read(text)
        native = caught.value.__cause__ or caught.value
        assert isinstance(native, yaml.constructor.ConstructorError)
        assert native.context == "while constructing a sexagesimal int"
        assert native.context_mark is not None
        assert native.context_mark.line == 0 and native.context_mark.column == 7
        assert yaml.SafeLoader.yaml_constructors is registry
        assert yaml.SafeLoader.yaml_constructors == contents
    # Interleave a later ordinary document and the unrelated global constructor.
    source.write_text("value: 61\n", encoding="utf-8")
    assert read("value: 61\n") == {"value": 61}
    # The unmodified global loader follows its actual installed package version.
    global_text = "value: 1" + ":00" * 1000
    if yaml.__version__ in ("6.0.3", "6.0.4"):
        assert yaml.safe_load(global_text) == {"value": 60**1000}
    else:
        assert yaml.__version__ == "6.0.5"
        with pytest.raises(
            yaml.constructor.ConstructorError, match=r"exceeded maximum \(1000\) places"
        ):
            yaml.safe_load(global_text)


@pytest.mark.parametrize("style", ["alias", "merge"])
def test_bounded_integer_alias_and_merge_boundaries(
    style: str,
) -> None:
    """Aliases and merge sources retain the same numeric boundary on public readers."""
    for places in (1000, 1001):
        scalar = "1" + ":00" * (places - 1)
        if style == "alias":
            text = f"anchor: &value {scalar}\nresult: *value\n"
            expected: dict[str, int] | dict[str, dict[str, int]] = {
                "anchor": 60**999,
                "result": 60**999,
            }
        else:
            text = f"base: &base {{value: {scalar}}}\nresult: {{<<: *base}}\n"
            expected = {"base": {"value": 60**999}, "result": {"value": 60**999}}
        if places == 1000:
            assert support.parse_yaml_mapping(text, "operator.yaml") == expected
        else:
            with pytest.raises(
                (yaml.YAMLError, support.TemplateSyncMaterializationError),
                match=r"exceeded maximum \(1000\) places",
            ):
                support.parse_yaml_mapping(text, "operator.yaml")


@pytest.mark.parametrize(
    ("scalar", "expected"),
    [
        ("42", 42),
        ("-0x2a", -42),
        ("0b11", 3),
        ("012", 10),
        ("1_234", 1234),
        ("-1:01", -61),
        ("+1:0_1", "+1:0_1"),
        ("!!int +1:0_1", 61),
        ("!!int --1:01", 59),
        ("1_0:01", 601),
        ("0", 0),
        ("1:01.5", 61.5),
        ('"1:01"', "1:01"),
    ],
)
def test_bounded_integer_preserves_other_scalar_branches(
    integer_reader_modules: dict[str, Any], scalar: str, expected: Any
) -> None:
    """Independent fixed values protect prefix, sign, underscore, float and quoted branches."""
    text = f"value: {scalar}\n"
    assert support.parse_yaml_mapping(text, "operator.yaml") == {"value": expected}
    assert support.load_permissive_yaml(text) == {"value": expected}
    assert integer_reader_modules["replacement"].parse_unique_yaml(text, yaml) == {
        "value": expected
    }
    assert integer_reader_modules["workflow"].parse_yaml(text) == {"value": expected}


def test_bounded_integer_marker_validation_keeps_its_own_loader(tmp_path: Path) -> None:
    """A caller-supplied schema allows numeric inspection after actual marker parsing."""
    schema = {
        "type": "object",
        "required": ["template_sync", "value"],
        "properties": {"value": {"type": "integer"}},
    }
    write(tmp_path, "reader-schema.json", json.dumps(schema))
    prefix = "template_sync: {included_modules: []}\nvalue: 1"
    accepted = prefix + ":00" * 999 + "\n"
    result = helpers.validate_marker_yaml_text(
        accepted, repo_root=tmp_path, marker_schema_path="reader-schema.json"
    )
    assert result["value"] == 60**999
    with pytest.raises(
        support.TemplateSyncMaterializationError, match=r"exceeded maximum \(1000\) places"
    ) as caught:
        helpers.validate_marker_yaml_text(
            prefix + ":00" * 1000 + "\n",
            repo_root=tmp_path,
            marker_schema_path="reader-schema.json",
        )
    assert isinstance(caught.value.__cause__, yaml.constructor.ConstructorError)
    # Raw SafeLoader accepts duplicate keys here; strict support parsing does not.
    ordinary = "template_sync: {included_modules: []}\nvalue: 1\nvalue: 2\n"
    assert (
        helpers.validate_marker_yaml_text(
            ordinary, repo_root=tmp_path, marker_schema_path="reader-schema.json"
        )["value"]
        == 2
    )


def test_standalone_hook_merge_policy_matches_the_shared_reader() -> None:
    """Baseline-only delivery must retain the exact bounded merge classes and constants."""
    marker = "# BEGIN TEMPORARY PYYAML 6.0.4/6.0.5 COMPATIBILITY"
    support_text = (ROOT / RUNTIME[1]).read_text(encoding="utf-8")
    hook = ROOT / ".github/scripts/validate-placeholder-schema-examples.py"
    hook_text = hook.read_text(encoding="utf-8")
    assert support_text.count(marker) == hook_text.count(marker) == 1
    policy = support_text.split(marker)[1].split("def _load_yaml_with_merge_compatibility(")[0]
    hook_policy = hook_text.split(marker)[1].split("# END TEMPORARY PYYAML")[0]
    assert "class _YamlMergeCompatibilityLoader" in policy
    assert policy.rstrip() == hook_policy.rstrip()


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("always_run: true", True),
        ("<<: [{&key always_run: true}, {*key : false}]", True),
        ("<<: [{&key always_run: false}, {*key : true}]", False),
        ("<<: [ordinary]\n        <<: {always_run: true}", False),
        ('!!merge "<<": {always_run: true}', True),
        ('"<<": {}\n        always_run: true', True),
        ("<<: {always_run: false}\n        always_run: true", True),
    ],
)
def test_hook_preserves_merge_results_and_qualifies_advice(
    tmp_path: Path,
    monkeypatch: Any,
    integer_reader_modules: dict[str, Any],
    setting: str,
    expected: bool,
) -> None:
    """A different pre-commit parser cannot change the retained validator's answer."""
    hook = integer_reader_modules["hook"]
    monkeypatch.setattr(hook, "REPO_ROOT", tmp_path)
    write(
        tmp_path,
        ".pre-commit-config.yaml",
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: validate-template-placeholders-invalid-examples\n"
        "        name: Validate placeholder examples\n"
        "        entry: python .github/scripts/validate-placeholder-schema-examples.py\n"
        "        language: python\n"
        "        additional_dependencies: [jsonschema>=4.18.0]\n"
        "        pass_filenames: false\n"
        f"        {setting}\n",
    )
    registry = yaml.SafeLoader.yaml_constructors
    original = registry.copy()
    assert hook.retains_invalid_examples_hook(tmp_path) is expected
    advice = hook._jsonschema_install_steps(tmp_path)
    assert "Install or upgrade with" in advice
    assert ("pre-commit run validate-template-placeholders-invalid-examples" in advice) is expected
    assert ("different merge rules or skips the hook" in advice) is expected
    assert yaml.SafeLoader.yaml_constructors is registry
    assert registry == original


def test_hook_refuses_unverified_merges_and_propagates_parser_import_errors(
    tmp_path: Path, monkeypatch: Any, integer_reader_modules: dict[str, Any]
) -> None:
    """Unreadable metadata allows ordinary hooks but cannot authorize a merge."""
    hook = integer_reader_modules["hook"]
    plain = (
        "repos: [{repo: local, hooks: [{id: validate-template-placeholders-invalid-examples, "
        "entry: python .github/scripts/validate-placeholder-schema-examples.py, "
        "language: python, additional_dependencies: [jsonschema>=4.18.0], "
        "pass_filenames: false, always_run: true}]}]\n"
    )
    path = write(tmp_path, ".pre-commit-config.yaml", plain)
    assert hook.retains_invalid_examples_hook(tmp_path)
    metadata_error = RuntimeError("unavailable version")

    class UnknownYaml:
        reads = 0

        def __getattr__(self, name: str) -> Any:
            if name == "__version__":
                self.reads += 1
                raise metadata_error
            return getattr(yaml, name)

    merged = plain.replace("always_run: true", "<<: {always_run: true}")
    path.write_text(merged, encoding="utf-8")
    assert hook.retains_invalid_examples_hook(tmp_path)
    unknown = UnknownYaml()
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "yaml", unknown)
        assert not hook.retains_invalid_examples_hook(tmp_path)
        path.write_text(plain, encoding="utf-8")
        assert hook.retains_invalid_examples_hook(tmp_path)
        assert unknown.reads == 2
    assert hook.retains_invalid_examples_hook(tmp_path)
    parser_error = ImportError("controlled failure after successful import")

    def fail_parse(*args: Any, **kwargs: Any) -> Any:
        raise parser_error

    monkeypatch.setattr(yaml, "load", fail_parse)
    with pytest.raises(ImportError) as caught:
        hook.retains_invalid_examples_hook(tmp_path)
    assert caught.value is parser_error


def test_bounded_integer_optional_hook_keeps_false_failure_policy(
    tmp_path: Path, integer_reader_modules: dict[str, Any]
) -> None:
    """A valid retained hook survives 1000 places; over-limit YAML yields False."""
    config = {
        "repos": [
            {
                "repo": "local",
                "hooks": [
                    {
                        "id": "validate-template-placeholders-invalid-examples",
                        "entry": "python .github/scripts/validate-placeholder-schema-examples.py",
                        "language": "python",
                        "additional_dependencies": ["jsonschema>=4.18.0"],
                        "pass_filenames": False,
                        "always_run": True,
                    }
                ],
            }
        ]
    }
    path = tmp_path / ".pre-commit-config.yaml"
    inspect = integer_reader_modules["hook"].retains_invalid_examples_hook
    prefix = yaml.safe_dump(config) + "value: 1"
    registry = yaml.SafeLoader.yaml_constructors
    contents = registry.copy()
    for places, expected in [(1000, True), (1001, False)]:
        path.write_text(prefix + ":00" * (places - 1) + "\n", encoding="utf-8")
        assert inspect(tmp_path) is expected
        assert yaml.SafeLoader.yaml_constructors is registry
        assert yaml.SafeLoader.yaml_constructors == contents
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert inspect(tmp_path) is True


def test_bounded_integer_refuses_before_original_numeric_callback(
    integer_reader_modules: dict[str, Any],
) -> None:
    """The public lazy-parser seam exposes whether refused input reaches conversion."""
    calls = []
    original = yaml.SafeLoader.yaml_constructors["tag:yaml.org,2002:int"]

    class CountedLoader(yaml.SafeLoader):
        """Keep the independent counting callback in a private registry."""

    def count_integer(loader: Any, node: Any) -> Any:
        calls.append(node.start_mark.line)
        return original(loader, node)

    CountedLoader.add_constructor("tag:yaml.org,2002:int", count_integer)

    class CountedYaml:
        SafeLoader = CountedLoader

        def __getattr__(self, name: str) -> Any:
            return getattr(yaml, name)

    read = integer_reader_modules["replacement"].parse_unique_yaml
    with pytest.raises(
        yaml.constructor.ConstructorError, match=r"exceeded maximum \(1000\) places"
    ):
        read("value: 1" + ":00" * 1000, CountedYaml())
    assert calls == []
    assert read("value: 1" + ":00" * 999, CountedYaml()) == {"value": 60**999}
    assert calls == [0]


def test_bounded_integer_constructor_copies_have_exact_ast_parity() -> None:
    """Standalone constructor bodies, original dispatch and registration match support."""

    class NormalizeYamlModule(ast.NodeTransformer):
        def visit_Name(self, node: ast.Name) -> ast.Name:
            if node.id == "yaml_module":
                node.id = "yaml"
            return node

    copies = []
    for relative in (
        ".github/scripts/instruction_contract_support.py",
        ".github/scripts/replace-template-placeholders.py",
        ".github/scripts/validate-placeholder-schema-examples.py",
    ):
        tree = NormalizeYamlModule().visit(ast.parse((ROOT / relative).read_text(encoding="utf-8")))
        classes = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name == "BoundedIntegerSafeLoader"
        ]
        originals = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "_ORIGINAL_INTEGER_CONSTRUCTOR"
                for target in node.targets
            )
        ]
        registrations = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and isinstance(node.value.func.value, ast.Name)
            and node.value.func.value.id == "BoundedIntegerSafeLoader"
            and node.value.func.attr == "add_constructor"
        ]
        assert len(classes) == len(originals) == len(registrations) == 1, relative
        copies.append(
            tuple(
                ast.dump(node, include_attributes=False)
                for node in [originals[0], classes[0], registrations[0]]
            )
        )
    assert copies[0] == copies[1] == copies[2]


def test_bounded_integer_guard_and_upstream_cap_refusal_oracles(tmp_path: Path) -> None:
    """Actual legacy packages expose guard removal; 6.0.5 retains its independent cap."""
    source = (ROOT / RUNTIME[1]).read_text(encoding="utf-8")
    guard = 'and len(value.split(":", maxsplit=1000)) > 1000'
    assert source.count(guard) == 1
    copy = write(tmp_path, "instruction_contract_support.py", source)
    driver = (
        "import runpy,sys; reader=runpy.run_path(sys.argv[1]); "
        "reader['load_permissive_yaml']('value: 1'+':00'*1000); print('accepted')"
    )
    command = [sys.executable, "-c", driver, str(copy)]
    original = run_test_command(command)
    assert original.returncode == 1, (original.stdout, original.stderr)
    assert "exceeded maximum (1000) places" in original.stderr
    assert original.stdout == ""
    copy.write_text(source.replace(guard, "and False", 1), encoding="utf-8")
    mutant = run_test_command(command)
    if yaml.__version__ == "6.0.5":
        # Removing our guard still delegates to the actual package's independent cap.
        assert mutant.returncode == 1, (mutant.stdout, mutant.stderr)
        assert "exceeded maximum (1000) places" in mutant.stderr
        assert mutant.stdout == ""
    else:
        assert yaml.__version__ in ("6.0.3", "6.0.4")
        assert mutant.returncode == 0, mutant.stderr
        assert mutant.stdout.strip() == "accepted"


def test_bounded_integer_public_callback_detects_guard_removal(tmp_path: Path) -> None:
    """A sentinel callback exposes guard removal independently of the package's cap."""
    source = (ROOT / ".github/scripts/replace-template-placeholders.py").read_text(encoding="utf-8")
    guard = 'and len(value.split(":", maxsplit=1000)) > 1000'
    assert source.count(guard) == 1
    copy = write(tmp_path, ".github/scripts/replace-template-placeholders.py", source)
    for relative in (
        ".github/scripts/fixed_input_spelling.py",
        ".github/template-placeholders.json",
        "schemas/template-placeholders.schema.json",
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    driver = textwrap.dedent("""\
        import runpy, sys, yaml
        reader = runpy.run_path(sys.argv[1])["parse_unique_yaml"]
        calls = []
        class CountedLoader(yaml.SafeLoader):
            '''Keep the sentinel in a loader-local constructor registry.'''
        def sentinel(loader, node):
            '''Return a distinctive value without invoking numeric conversion.'''
            calls.append(node.start_mark.line)
            return "callback-sentinel"
        CountedLoader.add_constructor("tag:yaml.org,2002:int", sentinel)
        class CountedYaml:
            SafeLoader = CountedLoader
            def __getattr__(self, name):
                return getattr(yaml, name)
        bounded = "value: 1" + ":00" * 999
        oversized = bounded + ":00"
        expected = {"value": "callback-sentinel"}
        assert yaml.load(oversized, Loader=CountedLoader) == expected
        assert calls == [0]
        calls.clear()
        assert reader(bounded, CountedYaml()) == expected
        assert calls == [0]
        calls.clear()
        if sys.argv[2] == "original":
            try:
                reader(oversized, CountedYaml())
            except yaml.constructor.ConstructorError as error:
                assert error.problem == "exceeded maximum (1000) places"
            else:
                raise AssertionError("Unchanged local guard accepted oversized input")
            assert calls == []
        else:
            assert reader(oversized, CountedYaml()) == expected
            assert calls == [0]
        print(sys.argv[2] + "-pass")
        """)
    command = [sys.executable, "-I", "-c", driver, str(copy)]
    control = run_test_command([*command, "original"])
    assert control.returncode == 0, (control.stdout, control.stderr)
    assert control.stdout == "original-pass\n"
    assert control.stderr == ""
    copy.write_text(source.replace(guard, "and False", 1), encoding="utf-8")
    mutant = run_test_command([*command, "mutant"])
    assert mutant.returncode == 0, (mutant.stdout, mutant.stderr)
    assert mutant.stdout == "mutant-pass\n"
    assert mutant.stderr == ""


@pytest.mark.parametrize("scalar", ['!!int ""', "!!int 0:01", "!!int abc", "!!int [one]"])
def test_bounded_integer_preserves_malformed_explicit_tag_errors(
    integer_reader_modules: dict[str, Any], scalar: str
) -> None:
    """Malformed explicit tags retain the installed constructor's exception and marks."""
    text = f"value: {scalar}\n"
    with pytest.raises((IndexError, ValueError, yaml.YAMLError)) as original:
        yaml.safe_load(text)
    readers = [
        support.load_permissive_yaml,
        lambda value: integer_reader_modules["replacement"].parse_unique_yaml(value, yaml),
    ]
    for read in readers:
        with pytest.raises(type(original.value)) as actual:
            read(text)
        assert str(actual.value) == str(original.value)


def _required_integer_reader(
    monkeypatch: Any, fake: Any, route: str, source: Path
) -> tuple[Any, type[Exception]]:
    """Load actual reader entrypoints against the controlled dependency."""
    modules = {}
    selected = {"instruction_contract_support": ".github/scripts/instruction_contract_support.py"}
    if route in {"replacement", "args"}:
        selected["required_integer_replacement"] = (
            ".github/scripts/replace-template-placeholders.py"
        )
    elif route in {"workflow", "compose"}:
        selected["required_integer_workflow"] = ".github/scripts/validate_workflow_security.py"
    monkeypatch.setitem(sys.modules, "yaml", fake)
    for name, relative in selected.items():
        spec = importlib.util.spec_from_file_location(name, ROOT / relative)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        modules[name] = module
    shared = modules["instruction_contract_support"]
    if route == "strict":
        return (
            lambda: shared.parse_yaml_mapping("value: 61", "operator.yaml"),
            shared.TemplateSyncMaterializationError,
        )
    if route == "profile":
        return (
            lambda: shared.parse_yaml_mapping(
                "value: 61", "operator.yaml", instruction_profile=True
            ),
            shared.TemplateSyncMaterializationError,
        )
    if route == "permissive":
        return (
            lambda: shared.load_permissive_yaml("value: 61"),
            shared.TemplateSyncMaterializationError,
        )
    if route in {"workflow", "compose"}:
        workflow = modules["required_integer_workflow"]
        if route == "compose":
            return (
                lambda: workflow.check_executable_annotations("jobs: {}", None),
                workflow.PolicyError,
            )
        return lambda: workflow.parse_yaml("value: 61"), workflow.PolicyError
    replacement = modules["required_integer_replacement"]
    if route == "args":
        return (
            lambda: replacement.load_yaml_args_file(source, yaml_module_loader=lambda _name: fake),
            replacement.PlaceholderError,
        )
    return (
        lambda: replacement.load_yaml_mapping(
            source, "operator.yaml", yaml_module_loader=lambda _name: fake
        ),
        replacement.PlaceholderError,
    )


@pytest.mark.parametrize(
    "route", ["strict", "profile", "permissive", "replacement", "args", "workflow"]
)
@pytest.mark.parametrize(
    "feature",
    [
        "loader",
        "loader-class",
        "registry",
        "integer",
        "integer-callable",
        "registration",
        "constructor",
        "exception",
        "exception-callable",
        "exception-family",
        "resolvers",
        "resolver-get",
        "registration-runtime",
    ],
)
def test_required_integer_features_use_actual_caller_domain(
    tmp_path: Path, monkeypatch: Any, route: str, feature: str
) -> None:
    """Reach a complete fake before removing one feature and requiring actionable failure."""
    import types

    source = write(tmp_path, "operator.yaml", "value: 61\n")
    calls: list[str] = []
    original = yaml.SafeLoader.yaml_constructors["tag:yaml.org,2002:int"]

    def counted(loader: Any, node: Any) -> Any:
        calls.append(node.value)
        return original(loader, node)

    constructors = yaml.SafeLoader.yaml_constructors.copy()
    constructors["tag:yaml.org,2002:int"] = counted
    loader = type("RequiredFeatureLoader", (yaml.SafeLoader,), {"yaml_constructors": constructors})
    fake = types.SimpleNamespace(**vars(yaml))
    fake.SafeLoader = loader
    fake.constructor = types.SimpleNamespace(**vars(yaml.constructor))
    read, _domain = _required_integer_reader(monkeypatch, fake, route, source)
    assert read() == {"value": 61}
    assert calls == ["61"]
    if feature == "loader":
        monkeypatch.delattr(fake, "SafeLoader")
    elif feature == "loader-class":
        monkeypatch.setattr(fake, "SafeLoader", None)
    elif feature == "registry":
        monkeypatch.setattr(loader, "yaml_constructors", None)
    elif feature == "integer":
        monkeypatch.delitem(constructors, "tag:yaml.org,2002:int")
    elif feature == "integer-callable":
        monkeypatch.setitem(constructors, "tag:yaml.org,2002:int", None)
    elif feature == "registration":
        monkeypatch.setattr(loader, "add_constructor", None)
    elif feature == "constructor":
        monkeypatch.delattr(fake, "constructor")
    elif feature == "exception":
        monkeypatch.delattr(fake.constructor, "ConstructorError")
    elif feature == "exception-callable":
        monkeypatch.setattr(fake.constructor, "ConstructorError", None)
    elif feature == "exception-family":
        monkeypatch.setattr(fake.constructor, "ConstructorError", RuntimeError)
    elif feature == "resolvers":
        monkeypatch.setattr(loader, "yaml_implicit_resolvers", None)
    elif feature == "resolver-get":
        monkeypatch.setattr(loader, "yaml_implicit_resolvers", types.SimpleNamespace(get=None))
    else:

        def unexpected_registration(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("controlled unexpected registration")

        monkeypatch.setattr(loader, "add_constructor", unexpected_registration)
    read, domain = _required_integer_reader(monkeypatch, fake, route, source)
    if feature == "registration-runtime":
        with pytest.raises(RuntimeError, match="controlled unexpected registration"):
            read()
    else:
        with pytest.raises(domain) as caught:
            read()
        message = str(caught.value)
        assert "PyYAML feature" in message
        assert "6.0.3/6.0.4/6.0.5" in message
        assert repr(sys.executable) in message
        assert "['-m', 'pip', 'install', 'PyYAML==6.0.5']" in message
        assert (
            "In a managed environment, restore the caller's retained PyYAML requirement." in message
        )
        assert caught.value.__cause__ is not None
    assert calls == ["61"]


def test_required_integer_feature_cli_has_one_domain_error(tmp_path: Path) -> None:
    """Actual standalone startup reaches a complete fake and handles the missing entry."""
    deploy(tmp_path)
    driver = """
import runpy,sys,types,yaml
from pathlib import Path
constructors=yaml.SafeLoader.yaml_constructors.copy()
loader=type("CliFeatureLoader",(yaml.SafeLoader,),{"yaml_constructors":constructors})
fake=types.SimpleNamespace(**vars(yaml));fake.SafeLoader=loader
sys.modules["yaml"]=fake
if sys.argv[2]=="missing":
    del constructors["tag:yaml.org,2002:int"]
path=Path(sys.argv[1])
sys.path.insert(0,str(path.parent))
sys.argv=[str(path),"--repo-root",str(path.parents[2])]
runpy.run_path(str(path),run_name="__main__")
"""
    command = [sys.executable, "-c", driver, str(tmp_path / RUNTIME[2])]
    control = run_test_command([*command, "complete"])
    assert control.returncode == 0, control.stdout + control.stderr
    failure = run_test_command([*command, "missing"])
    assert failure.returncode == 1
    assert failure.stdout == ""
    assert len(failure.stderr.splitlines()) == 1
    assert failure.stderr.startswith("ERROR: ")
    assert "Traceback" not in failure.stderr
    assert "integer constructor table entry" in failure.stderr
    assert "PyYAML" in failure.stderr and "6.0.3/6.0.4/6.0.5" in failure.stderr
    assert repr(sys.executable) in failure.stderr
    assert "['-m', 'pip', 'install', 'PyYAML==6.0.5']" in failure.stderr


@pytest.mark.parametrize("feature", ["loader", "resolvers"])
def test_required_workflow_composition_features_use_domain(
    tmp_path: Path, monkeypatch: Any, feature: str
) -> None:
    """Reach source composition before a missing base or resolver triggers PolicyError."""
    import types

    calls = []
    original = yaml.SafeLoader.compose_node

    def observed(loader: Any, parent: Any, index: Any) -> Any:
        calls.append(index)
        return original(loader, parent, index)

    loader = type("ComposeFeatureLoader", (yaml.SafeLoader,), {"compose_node": observed})
    fake = types.SimpleNamespace(**vars(yaml))
    fake.SafeLoader = loader
    source = write(tmp_path, "operator.yaml", "jobs: {}\n")
    read, _domain = _required_integer_reader(monkeypatch, fake, "compose", source)
    assert isinstance(read(), yaml.MappingNode)
    assert calls
    before = len(calls)
    if feature == "loader":
        monkeypatch.delattr(fake, "SafeLoader")
    else:
        monkeypatch.setattr(loader, "yaml_implicit_resolvers", None)
    read, domain = _required_integer_reader(monkeypatch, fake, "compose", source)
    with pytest.raises(domain, match="SafeLoader workflow policy construction"):
        read()
    assert len(calls) == before


@pytest.mark.parametrize("route", ["workflow", "marker"])
def test_owned_integer_reads_survive_unreadable_merge_version(
    tmp_path: Path, monkeypatch: Any, integer_reader_modules: dict[str, Any], route: str
) -> None:
    """Integer limits remain active when merge metadata cannot be read."""
    version_reads = []

    class UnreadableVersion:
        def __getattr__(self, name: str) -> Any:
            if name == "__version__":
                version_reads.append(name)
                raise RuntimeError("merge metadata unavailable")
            return getattr(yaml, name)

    if route == "workflow":
        module = integer_reader_modules["workflow"]
        monkeypatch.setattr(module, "yaml", UnreadableVersion())
        read = module.parse_yaml
        domain = module.PolicyError
        prefix = "value: "
    else:
        monkeypatch.setattr(helpers, "yaml", UnreadableVersion())
        write(tmp_path, "raw-schema.json", '{"type": "object"}')

        def read(text: str) -> Any:
            return helpers.validate_marker_yaml_text(
                text, repo_root=tmp_path, marker_schema_path="raw-schema.json"
            )

        domain = support.TemplateSyncMaterializationError
        prefix = "template_sync: {included_modules: []}\nvalue: "
    assert read(prefix + "61\n")["value"] == 61
    with pytest.raises(domain, match=r"exceeded maximum \(1000\) places"):
        read(prefix + "1" + ":00" * 1000 + "\n")
    assert version_reads == (["__version__", "__version__"] if route == "marker" else [])


def run_test_command(
    command: Sequence[str],
    *,
    timeout: float = 15,
    limit: int = 64 * 1024,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Capture owned test drivers with per-stream bounds and finite waits.

    A caller that creates descendants owns their teardown separately from the
    finite captured-stream wait.
    """
    if not 0 < timeout <= 60 or not 0 < limit <= 1024 * 1024:
        raise ValueError("Test capture requires finite positive execution/output limits.")
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, env=environment
    )
    assert process.stdout is not None and process.stderr is not None
    buffers = (bytearray(), bytearray())
    exceeded = threading.Event()
    lock = threading.Lock()
    errors: list[Exception] = []

    def drain(stream: IO[bytes], destination: bytearray) -> None:
        try:
            while chunk := stream.read(8192):
                with lock:
                    remaining = limit - len(destination)
                    destination.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    exceeded.set()
                # Continue draining until the supervisor stops/reaps the child.
        except Exception as error:  # noqa: BLE001 - Re-raise after bounded cleanup.
            with lock:
                errors.append(error)
            exceeded.set()
        finally:
            try:
                stream.close()
            except OSError as error:
                with lock:
                    errors.append(error)

    readers = [
        threading.Thread(target=drain, args=(stream, buffer), daemon=True)
        for stream, buffer in zip((process.stdout, process.stderr), buffers, strict=True)
    ]
    started: list[threading.Thread] = []
    timed_out = False
    try:
        for reader in readers:
            reader.start()
            started.append(reader)
        deadline = time.monotonic() + timeout
        while process.poll() is None and not exceeded.is_set():
            remaining_time = deadline - time.monotonic()
            if remaining_time <= 0:
                timed_out = True
                break
            exceeded.wait(min(0.05, remaining_time))
    finally:
        if process.poll() is None:
            process.kill()
        returncode = process.wait(timeout=5)
        collection_deadline = time.monotonic() + 2
        for reader in started:
            reader.join(timeout=max(0, collection_deadline - time.monotonic()))
    with lock:
        output, diagnostic = (bytes(buffer) for buffer in buffers)
    if any(reader.is_alive() for reader in started):
        error = subprocess.TimeoutExpired(command, 2, output=output, stderr=diagnostic)
        error.add_note("The child stopped; bounded captured-output collection is incomplete.")
        raise error
    if errors:
        raise RuntimeError("The test child output reader failed.") from errors[0]
    if exceeded.is_set():
        raise OverflowError(f"Test capture exceeded its {limit}-byte per-stream limit.")
    if timed_out:
        raise subprocess.TimeoutExpired(command, timeout, output=output, stderr=diagnostic)
    encoding = locale.getpreferredencoding(False)

    def text(data: bytes) -> str:
        return data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")

    return subprocess.CompletedProcess(command, returncode, text(output), text(diagnostic))


@pytest.mark.network_integration
@pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") != "true"
    or sys.platform != "linux"
    or platform.machine() != "x86_64"
    or sys.version_info[:2] != (3, 14),
    reason="Real legacy wheels run in Python CI's upstream Linux x86_64 Python 3.14 job.",
)
@pytest.mark.parametrize(
    ("version", "wheel_hash"),
    [
        ("6.0.3", "c458b6d084f9b935061bc36216e8a69a7e293a2f1e68bf956dcd9e6cbcd143f5"),
        ("6.0.4", "c604dc2613c417130479cdd6e55c2faa691b6365aa82b3dafddfcecc2eaf1ac7"),
    ],
    ids=["6.0.3", "6.0.4"],
)
def test_real_legacy_yaml_runtime_compatibility(
    tmp_path: Path, capsys: Any, version: str, wheel_hash: str
) -> None:
    """Keep actual legacy constructors enforced without downgrading the parent runtime."""
    # These are the immutable cp314 manylinux x86_64 wheels published by PyPI.
    requirement = write(tmp_path, "legacy.txt", f"PyYAML=={version} --hash=sha256:{wheel_hash}\n")
    target = tmp_path / "package"
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PIP_")}
    environment["PIP_CONFIG_FILE"] = os.devnull
    install = run_test_command(
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--keyring-provider",
            "disabled",
            "--index-url",
            "https://pypi.org/simple",
            "--retries",
            "0",
            "--timeout",
            "15",
            "--only-binary=:all:",
            "--no-deps",
            "--require-hashes",
            "--target",
            str(target),
            "-r",
            str(requirement),
        ],
        timeout=60,
        environment=environment,
    )
    assert install.returncode == 0, (install.stdout, install.stderr)
    driver = textwrap.dedent("""\
        import os, runpy, sys
        from pathlib import Path
        target, version, root, mutant = sys.argv[1:]
        sys.path[:0] = [target, root]
        import yaml
        assert yaml.__version__ == version
        installed = Path(yaml.__file__).resolve().relative_to(Path(target).resolve())
        from pytest import MonkeyPatch
        from tests import test_instruction_yaml_duplicates as checks
        readers = checks.load_integer_reader_modules()
        for tag in ("pairs", "omap"):
            with MonkeyPatch.context() as patch:
                checks.test_merge_preserves_marked_item_count_on_verified_runtime(tag, patch)
        for reverse in (False, True):
            for reader in ("strict", "profile", "permissive", "replacement"):
                checks.test_merge_keeps_first_source_value_for_shared_aliased_key(
                    reverse, reader, readers)
        for first, second in (("first", "second"), ("second", "first")):
            checks.test_marker_default_schema_preserves_aliased_merge_source_order(
                f"https://{first}.example", f"https://{second}.example")
        checks.test_permissive_merge_refuses_malformed_discarded_source()
        checks.test_marker_default_schema_refuses_discarded_malformed_merge()
        fixtures = Path(mutant).parent / "routes"
        fixtures.mkdir(exist_ok=True)
        for setting, expected_hook in (
            ("<<: [{&key always_run: true}, {*key : false}]", True),
            ("<<: [{&key always_run: false}, {*key : true}]", False),
            ("<<: [ordinary]\\n        <<: {always_run: true}", False),
        ):
            with MonkeyPatch.context() as patch:
                checks.test_hook_preserves_merge_results_and_qualifies_advice(
                    fixtures, patch, readers, setting, expected_hook)
        checks.test_bounded_integer_optional_hook_keeps_false_failure_policy(fixtures, readers)
        checks.test_bounded_integer_public_reader_boundaries(fixtures, readers, "replacement")
        oversized = "value: 1" + ":00" * 1000
        expected = {"value": 60**1000}
        assert yaml.safe_load(oversized) == expected
        try:
            checks.support.load_permissive_yaml(oversized)
        except yaml.constructor.ConstructorError as error:
            assert error.problem == "exceeded maximum (1000) places"
        else:
            raise AssertionError("Unchanged guard accepted oversized input")
        source = Path(checks.support.__file__).read_text(encoding="utf-8")
        guard = 'and len(value.split(":", maxsplit=1000)) > 1000'
        assert source.count(guard) == 1
        Path(mutant).write_text(source.replace(guard, "and False", 1), encoding="utf-8")
        assert runpy.run_path(mutant)["load_permissive_yaml"](oversized) == expected
        assert yaml.safe_load(oversized) == expected
        print(f"Python {sys.version.split()[0]} PyYAML {version} from target/{installed}: "
              "legacy shared/marker/hook/replacement merge, refusal and integer controls passed")
        """)
    result = run_test_command(
        [
            sys.executable,
            "-I",
            "-c",
            driver,
            str(target),
            version,
            str(ROOT),
            str(tmp_path / "mutant.py"),
        ],
        timeout=60,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert f"PyYAML {version} from target/" in result.stdout
    assert result.stdout.endswith(
        "legacy shared/marker/hook/replacement merge, refusal and integer controls passed\n"
    )
    assert result.stderr == ""
    with capsys.disabled():
        print(result.stdout, end="")


@pytest.fixture
def owned_capture_children(monkeypatch: Any) -> Any:
    """Observe and always reap real children created by the test capture helper."""
    children = []
    original = subprocess.Popen

    def launch(*args: Any, **kwargs: Any) -> Any:
        child = original(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    try:
        yield children
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


def test_capture_preserves_both_channels_and_status(owned_capture_children: Any) -> None:
    """Real writes exceeding pipe capacity drain concurrently without losing status."""
    code = (
        "import sys; sys.stdout.write('O'*70000); "
        "sys.stdout.flush(); sys.stderr.write('E'*70000); sys.exit(7)"
    )
    result = run_test_command([sys.executable, "-c", code], limit=128 * 1024)
    assert result.returncode == 7
    assert result.stdout == "O" * 70000 and result.stderr == "E" * 70000
    assert len(owned_capture_children) == 1
    assert owned_capture_children[0].poll() is not None


@pytest.mark.parametrize("fault", ["stdout", "stderr", "timeout"])
def test_capture_refuses_output_or_time_excess(owned_capture_children: Any, fault: str) -> None:
    """The same real capture passes a baseline before independent limit faults."""
    healthy = run_test_command([sys.executable, "-c", "print('healthy')"], limit=128)
    assert healthy.returncode == 0 and healthy.stdout == "healthy\n" and healthy.stderr == ""
    if fault == "timeout":
        code = "import time; print('waiting',flush=True); time.sleep(60)"
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            run_test_command([sys.executable, "-c", code], timeout=2, limit=128)
        assert b"waiting" in caught.value.output
    else:
        code = f"import sys; sys.{fault}.write('X'*129)"
        with pytest.raises(OverflowError, match="128-byte per-stream limit"):
            run_test_command([sys.executable, "-c", code], limit=128)
    assert len(owned_capture_children) == 2
    assert all(child.poll() is not None for child in owned_capture_children)


@pytest.mark.parametrize("stream_name", ["stdout", "stderr"])
def test_capture_incomplete_collection_keeps_observed_prefix(
    owned_capture_children: Any, monkeypatch: Any, stream_name: str
) -> None:
    """An owned held writer exercises incomplete collection without a descendant."""
    original_process = subprocess.Popen
    original_thread = threading.Thread
    writers: list[int] = []
    streams: list[IO[bytes]] = []
    threads = []
    hold_writer = False

    def launch(*args: Any, **kwargs: Any) -> Any:
        read_fd, write_fd = os.pipe()
        writers.append(write_fd)
        stream = os.fdopen(read_fd, "rb", buffering=kwargs.get("bufsize", -1))
        streams.append(stream)
        options = dict(kwargs)
        options[stream_name] = write_fd
        child = original_process(*args, **options)
        assert getattr(child, stream_name) is None
        other_name = "stderr" if stream_name == "stdout" else "stdout"
        assert type(getattr(child, other_name)) is type(stream)
        setattr(child, stream_name, stream)
        if not hold_writer:
            os.close(writers.pop())
        return child

    def start_reader(*args: Any, **kwargs: Any) -> Any:
        thread = original_thread(*args, **kwargs)
        threads.append(thread)
        return thread

    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(threading, "Thread", start_reader)
    command = [
        sys.executable,
        "-c",
        (
            "import sys; sys.stdout.buffer.write(b'seen-out\\n'); sys.stdout.flush();"
            "sys.stderr.buffer.write(b'seen-err\\n'); sys.stderr.flush()"
        ),
    ]
    try:
        healthy = run_test_command(command)
        assert healthy.returncode == 0
        assert healthy.stdout == "seen-out\n" and healthy.stderr == "seen-err\n"
        hold_writer = True
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            run_test_command(command)
        assert caught.value.timeout == 2
        assert caught.value.output == b"seen-out\n"
        assert caught.value.stderr == b"seen-err\n"
    finally:
        for writer in writers:
            os.close(writer)
        for thread in threads:
            thread.join(timeout=2)
        for stream in streams:
            stream.close()
    assert all(not thread.is_alive() for thread in threads)
    assert len(owned_capture_children) == 2
    assert all(child.poll() is not None for child in owned_capture_children)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("https://first.example", "https://second.example"),
        ("https://second.example", "https://first.example"),
    ],
)
def test_marker_default_schema_preserves_aliased_merge_source_order(
    first: str, second: str
) -> None:
    """The actual marker schema retains the first source's repository value."""
    text = (
        f"template_sync: {{<<: [{{&key source_repo: '{first}'}}, "
        f"{{*key : '{second}'}}], included_modules: []}}\n"
    )
    result = helpers.validate_marker_yaml_text(text, repo_root=ROOT)
    assert result["template_sync"]["source_repo"] == first
    if yaml.__version__ == "6.0.5":
        # Independent stock control demonstrates that bypassing projection loses this value.
        assert yaml.safe_load(text)["template_sync"]["source_repo"] == second


def test_marker_default_schema_refuses_discarded_malformed_merge() -> None:
    """A later valid directive must not conceal an earlier scalar source."""
    valid = "template_sync: {<<: {source_repo: 'https://first.example', included_modules: []}}\n"
    assert (
        helpers.validate_marker_yaml_text(valid, repo_root=ROOT)["template_sync"]["source_repo"]
        == "https://first.example"
    )
    malformed = valid.replace("{<<:", "{<<: [ordinary], <<:", 1)
    with pytest.raises(
        support.TemplateSyncMaterializationError, match="expected a mapping for merging"
    ) as caught:
        helpers.validate_marker_yaml_text(malformed, repo_root=ROOT)
    assert isinstance(caught.value.__cause__, yaml.constructor.ConstructorError)


def test_marker_default_schema_retains_duplicates_and_integrity_checks() -> None:
    """Raw duplicate keys stay last-wins while protected-record integrity still applies."""
    text = (
        "template_sync: {source_repo: 'https://first.example', "
        "source_repo: 'https://second.example', included_modules: []}\n"
    )
    assert (
        helpers.validate_marker_yaml_text(text, repo_root=ROOT)["template_sync"]["source_repo"]
        == "https://second.example"
    )
    record = {"path": "AGENTS.md", "decision": "DEFER", "reason": "Pending review"}
    document: dict[str, Any] = {
        "template_sync": {
            "source_repo": "https://first.example",
            "included_modules": [],
            "protected_file_decisions": [record],
        }
    }
    helpers.validate_marker_yaml_text(yaml.safe_dump(document), repo_root=ROOT)
    document["template_sync"]["protected_file_decisions"] = [record, record]
    with pytest.raises(
        support.TemplateSyncMaterializationError, match="Duplicate protected_file_decisions"
    ):
        helpers.validate_marker_yaml_text(yaml.safe_dump(document), repo_root=ROOT)
