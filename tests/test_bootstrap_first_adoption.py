"""Exercise the first-adoption bootstrap coordinator."""

from __future__ import annotations

import importlib
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".template-sync" / "scripts" / "bootstrap_first_adoption.py"
SCRIPT_DIR = SCRIPT_PATH.parent
MARKER_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-marker.schema.json"
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "template-sync-manifest.schema.json"
SOURCE_REPO = "https://github.com/franklesniak/copilot-repo-template.git"
STATE_BEGIN = "<!-- first-adoption-bootstrap-state: begin v1"
STATE_END = "first-adoption-bootstrap-state: end -->"
CHECKLIST = "_TODO-repo-init.md"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

bootstrap = cast(Any, importlib.import_module("bootstrap_first_adoption"))
parse_marker_decision_data = importlib.import_module(
    "template_sync_materialization_helpers"
).parse_marker_decision_data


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


def _write_text(repo_root: Path, relative_path: str, text: str = "placeholder\n") -> None:
    """Write a UTF-8 fixture file."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_yaml(repo_root: Path, relative_path: str, data: dict[str, Any]) -> None:
    """Write a YAML fixture file."""
    path = repo_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _copy_schemas(repo_root: Path) -> None:
    """Copy marker and manifest schemas into a fixture repository."""
    schemas_dir = repo_root / "schemas"
    schemas_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(MARKER_SCHEMA_PATH, schemas_dir / MARKER_SCHEMA_PATH.name)
    shutil.copyfile(MANIFEST_SCHEMA_PATH, schemas_dir / MANIFEST_SCHEMA_PATH.name)


def _manifest() -> dict[str, Any]:
    """Return a compact schema-valid template-sync manifest."""
    return {
        "template_manifest": {
            "version": 2,
            "modules": [
                {"name": "baseline", "description": "Baseline files."},
                {"name": "agent-instructions", "description": "Agent instructions."},
                {"name": "template-sync-support", "description": "Template sync support."},
                {"name": "markdown", "description": "Markdown files."},
            ],
            "path_mappings": [
                {"pattern": "README.md", "requires_all": ["baseline"]},
                {"pattern": "AGENTS.md", "requires_all": ["agent-instructions"]},
                {
                    "pattern": ".github/copilot-instructions.md",
                    "requires_all": ["agent-instructions"],
                },
                {
                    "pattern": ".template-sync/manifest.yml",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": ".template-sync/marker.yml",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": ".template-sync/scripts/**",
                    "requires_all": ["template-sync-support"],
                },
                {
                    "pattern": "templates/adoption/**",
                    "requires_all": ["template-sync-support"],
                },
            ],
            "filtering": {
                "default_semantics": "AND",
                "requires_any_semantics": "OR",
                "path_matching": "most_specific_match_wins",
                "same_specificity_action": "union_modules",
                "unmapped_action": "surface_for_owner",
            },
            "notes": {
                "downstream_retention": "Fixture repositories keep marker state.",
            },
        }
    }


def _init_fixture_repo(repo_root: Path) -> None:
    """Create a small Git repository with bootstrap prerequisites."""
    _run_git(repo_root, "init")
    _copy_schemas(repo_root)
    _write_yaml(repo_root, ".template-sync/manifest.yml", _manifest())
    _write_text(
        repo_root,
        "templates/adoption/_TEMPLATE-ADOPTION-DIFFICULTIES.md",
        "# Adoption Difficulties Journal\n\n## Entries\n",
    )
    _write_text(repo_root, "README.md")
    _write_text(repo_root, ".template-sync/scripts/validate_marker.py")


def _run_bootstrap(repo_root: Path, *extra_args: str) -> str:
    """Run the bootstrap module entrypoint and return stdout."""
    stdout = io.StringIO()
    result = bootstrap.main(
        [
            "--repo-root",
            str(repo_root),
            "--source-repo",
            SOURCE_REPO,
            *extra_args,
        ],
        stdout=stdout,
    )
    assert result == 0
    return stdout.getvalue()


def _section(output: str, heading: str) -> str:
    """Return the Markdown section under ``heading``."""
    marker = f"## {heading}"
    start = output.index(marker) + len(marker)
    next_heading = output.find("\n## ", start)
    if next_heading == -1:
        return output[start:]
    return output[start:next_heading]


def _state_fixture(raw_json: str) -> str:
    """Frame raw fixture JSON independently of the production writer."""
    return f"{STATE_BEGIN}\n{raw_json}\n{STATE_END}\n"


def _run_bootstrap_process(
    repo_root: Path,
    *extra_args: str,
    python_flags: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    """Exercise the script's CLI and capture both diagnostic streams."""
    return subprocess.run(
        [
            sys.executable,
            *python_flags,
            str(SCRIPT_PATH),
            "--repo-root",
            str(repo_root),
            "--draft-marker",
            "never",
            *extra_args,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _assert_cli_state_error(
    repo_root: Path,
    text: str,
    message: str,
    *,
    python_flags: tuple[str, ...] = (),
) -> None:
    """Require the same bounded diagnostic before any checklist write."""
    checklist = repo_root / CHECKLIST
    original = text.encode("utf-8")
    checklist.write_bytes(original)
    for options in ((), ("--write", "--update-existing-todo-state")):
        result = _run_bootstrap_process(repo_root, *options, python_flags=python_flags)
        assert result.returncode == 1
        assert "Traceback" not in result.stdout + result.stderr
        lines = (result.stdout + result.stderr).splitlines()
        assert len(lines) == 1
        assert lines[0].startswith("ERROR:")
        assert message in lines[0]
        assert checklist.read_bytes() == original


def _written_state(text: str) -> tuple[str, dict[str, Any]]:
    """Decode only the unindented generated block using independent framing."""
    raw_json = text.split(STATE_BEGIN + "\n", 1)[1].split("\n" + STATE_END, 1)[0]
    return raw_json, cast(dict[str, Any], json.loads(raw_json))


def test_default_mode_prints_artifacts_without_writing(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """The default bootstrap is a read-only report with proposed artifacts."""
    _init_fixture_repo(tmp_path)
    monkeypatch.setattr(
        bootstrap.first_adoption_checks,
        "default_pre_commit_prefix",
        lambda: ("pre-commit", "run", "--files"),
    )

    output = _run_bootstrap(tmp_path)

    assert "# First-Adoption Bootstrap Report" in output
    assert "## Proposed `_TODO-repo-init.md`" in output
    assert "## Proposed `_ADOPTION-DIFFICULTIES.md`" in output
    assert "## Draft `.template-sync/marker.yml`" in output
    assert "not written; default mode is read-only" in output
    assert "[pre-commit] `pre-commit run --files" in output
    assert "README.md" in _section(output, "Runnable Validation Plan")
    assert not (tmp_path / "_TODO-repo-init.md").exists()
    assert not (tmp_path / "_ADOPTION-DIFFICULTIES.md").exists()
    assert not (tmp_path / ".template-sync" / "marker.yml").exists()


def test_write_mode_creates_todo_and_journal_without_marker_by_default(tmp_path: Path) -> None:
    """Explicit write mode creates missing downstream-owned state idempotently."""
    _init_fixture_repo(tmp_path)

    output = _run_bootstrap(tmp_path, "--write")
    second_output = _run_bootstrap(tmp_path, "--write")

    todo_path = tmp_path / "_TODO-repo-init.md"
    journal_path = tmp_path / "_ADOPTION-DIFFICULTIES.md"
    assert "created" in output
    assert todo_path.is_file()
    assert journal_path.is_file()
    assert bootstrap.BOOTSTRAP_STATE_BEGIN in todo_path.read_text(encoding="utf-8")
    assert "unchanged; existing checklist content was preserved" in second_output
    assert "unchanged; existing journal content was preserved" in second_output
    assert not (tmp_path / ".template-sync" / "marker.yml").exists()


def test_existing_todo_state_update_preserves_free_form_notes(tmp_path: Path) -> None:
    """The narrow TODO update path preserves Markdown outside the state block."""
    _init_fixture_repo(tmp_path)
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    state["decisions"][0]["status"] = bootstrap.RESOLVED_STATUS
    state["decisions"][0]["answer"] = "Owner chose to leave it disabled."
    state["decisions"][0]["evidence"] = "Maintainer note 2026-06-27"
    todo_text = "\n".join(
        [
            "# Repository Initialization Checklist",
            "",
            "Free-form note before the block.",
            "",
            bootstrap.bootstrap_contract_section(state),
            "",
            "Free-form note after the block.",
            "",
        ]
    )
    _write_text(tmp_path, "_TODO-repo-init.md", todo_text)

    _run_bootstrap(tmp_path, "--write", "--update-existing-todo-state", "--draft-marker", "never")

    updated = (tmp_path / "_TODO-repo-init.md").read_text(encoding="utf-8")
    parsed_state = bootstrap.find_existing_state(updated).state
    assert "Free-form note before the block." in updated
    assert "Free-form note after the block." in updated
    assert parsed_state is not None
    decisions = bootstrap.decision_by_key(parsed_state)
    decision = decisions["manual.github.private_vulnerability_reporting"]
    assert decision["status"] == bootstrap.RESOLVED_STATUS
    assert decision["answer"] == "Owner chose to leave it disabled."
    assert decision["evidence"] == "Maintainer note 2026-06-27"
    assert "manual.github.discussions" in decisions


def test_append_state_block_preserves_trailing_note_spaces() -> None:
    """Appending the state block keeps rendering-significant trailing spaces."""
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    # Two trailing spaces form a Markdown hard line break and must survive.
    original = "# Repository Initialization Checklist\n\nFree-form note.  \n"

    updated = bootstrap.replace_or_append_state_block(original, state)

    assert updated.startswith("# Repository Initialization Checklist\n\nFree-form note.  \n\n")
    assert bootstrap.find_existing_state(updated).state is not None


def test_checklist_refresh_preserves_outside_bytes_and_recovers_from_replace_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Atomic updates keep mixed line endings and retain the file on a replace failure."""
    checklist = tmp_path / CHECKLIST
    prefix = b"# Adoption checklist\r\n\r\nOutside note  \r\n\n"
    suffix = b"\n\r\nAnother note \r\n"
    existing = prefix + _state_fixture('{"schema_version": 1}').rstrip().encode() + suffix
    checklist.write_bytes(existing)

    def fail_replace(_temp: Path, _target: Path) -> None:
        raise OSError("simulated replace failure")

    kwargs = {
        "todo_path": checklist,
        "todo_text": "",
        "existing_todo_text": existing.decode(),
        "merged_state": {"schema_version": 1, "maintainer_notes": "keep this"},
        "repo_root": tmp_path,
        "write": True,
        "update_existing_todo_state": True,
    }
    with monkeypatch.context() as patch:
        patch.setattr(bootstrap.os, "replace", fail_replace)
        with pytest.raises(bootstrap.FirstAdoptionBootstrapError, match="Unable to update"):
            bootstrap.write_todo_if_requested(**kwargs)
        assert checklist.read_bytes() == existing
        assert list(tmp_path.iterdir()) == [checklist]

    assert bootstrap.write_todo_if_requested(**kwargs) == (
        "updated bootstrap-owned structured state block only"
    )
    written = checklist.read_bytes()
    assert written.startswith(prefix) and written.endswith(suffix)
    assert b"keep this" in written


def test_checklist_refresh_preserves_an_edit_after_state_read(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """The real command refuses to overwrite a checklist edited after loading."""
    _init_fixture_repo(tmp_path)
    checklist = tmp_path / CHECKLIST
    original = b"# Existing adoption checklist\n"
    checklist.write_bytes(original)
    changed = original + b"\nA maintainer edit during refresh.\n"
    read_state = bootstrap.read_existing_todo_state

    def read_then_edit(path: Path) -> tuple[str | None, object]:
        snapshot: tuple[str | None, object] = read_state(path)
        checklist.write_bytes(changed)
        return snapshot

    monkeypatch.setattr(bootstrap, "read_existing_todo_state", read_then_edit)
    with pytest.raises(SystemExit) as error:
        bootstrap.main(["--repo-root", str(tmp_path), "--write", "--update-existing-todo-state"])
    assert error.value.code == 1
    assert "Checklist changed during bootstrap" in capsys.readouterr().err
    assert checklist.read_bytes() == changed


def test_find_existing_state_tolerates_end_marker_inside_json_value() -> None:
    """An end-marker string copied into a JSON value must not truncate parsing."""
    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    target_key = state["decisions"][0]["key"]
    # A maintainer pastes the end-marker text into a free-form notes field.
    state["decisions"][0]["notes"] = f"see {bootstrap.BOOTSTRAP_STATE_END} here"
    todo_text = bootstrap.bootstrap_contract_section(state)

    parsed = bootstrap.find_existing_state(todo_text).state

    assert parsed is not None
    decisions = bootstrap.decision_by_key(parsed)
    assert decisions[target_key]["notes"] == f"see {bootstrap.BOOTSTRAP_STATE_END} here"


def test_state_framing_uses_physical_begin_line_and_json_value() -> None:
    """Inline notes and JSON strings do not change the framed block's boundaries."""
    state = {
        "schema_version": 1,
        "before": STATE_BEGIN,
        "after": STATE_END,
        "combined": f"{STATE_BEGIN}, {STATE_END}",
        "sentinel": "ordinary retained value",
    }
    before = f"Inline begin {STATE_BEGIN} in a note.\n"
    after = f"\nInline end {STATE_END} in a note.\n"
    block = f" \t{STATE_BEGIN}\n\n  {json.dumps(state)} \t{STATE_END}"
    text = before + block + after

    parsed = bootstrap.find_existing_state(text)

    assert parsed.state == state
    assert (parsed.start, parsed.end) == (len(before), len(before + block))
    assert bootstrap.find_existing_state(before + after).state is None

    updated = bootstrap.replace_or_append_state_block(text, state)
    assert updated.startswith(before + STATE_BEGIN + "\n")
    assert updated.endswith(after)
    generated_block = updated[len(before) : -len(after)]
    raw_json, written = _written_state(generated_block)
    assert written == state
    assert "<" not in raw_json and ">" not in raw_json
    assert r"\u003c" in raw_json and r"\u003e" in raw_json
    assert generated_block.count("-->") == 1


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (STATE_BEGIN, "begin marker is incomplete"),
        (f"{STATE_BEGIN}\n \t\n", "begin marker is incomplete"),
        (f"{STATE_BEGIN}\n{STATE_END}\n", "begin marker is incomplete"),
        (_state_fixture('{"schema_version": }'), "not valid JSON"),
        (f'{STATE_BEGIN}\n{{"schema_version": 1}}\n', "end marker is missing"),
        (_state_fixture('{"schema_version": 1}\nintervening text'), "has intervening text"),
        (_state_fixture('{"schema_version": 1} {}'), "has intervening text"),
        (_state_fixture("[]"), "must contain a JSON object"),
    ],
)
def test_state_framing_errors(tmp_path: Path, text: str, message: str) -> None:
    """Malformed framing and a non-object payload report distinct domain errors."""
    _init_fixture_repo(tmp_path)
    with pytest.raises(bootstrap.FirstAdoptionBootstrapError, match=message):
        bootstrap.find_existing_state(text)
    _assert_cli_state_error(tmp_path, text, message)


@pytest.mark.parametrize(
    ("raw_json", "message"),
    [
        ('{"schema_version": 1, "schema_version": 1}', "name 'schema_version'."),
        (
            '{"schema_version": 1, "decisions": [{"answer": 1, "answer": 2, "key": "k"}]}',
            "name 'answer' in object with key 'k'.",
        ),
        (
            '{"schema_version": 1, "decisions": [{"key": "k", "status": "", "status": ""}]}',
            "name 'status' in object with key 'k'.",
        ),
        (
            '{"schema_version": 1, "key": "outer", "notes": {"value": 1, "value": 2}}',
            "name 'value'.",
        ),
        (
            '{"schema_version": 1, "key": "outer", "notes": {"key": "inner", "a": 1, "a": 2}}',
            "name 'a' in object with key 'inner'.",
        ),
        ('{"schema_version": true}', "Unsupported bootstrap state schema_version: True"),
        ('{"schema_version": 1.0}', "Unsupported bootstrap state schema_version: 1.0"),
        ('{"schema_version": 1, "notes": ' + "[" * 1100 + "0" + "]" * 1100 + "}", "not valid JSON"),
    ],
)
def test_strict_state_errors(tmp_path: Path, raw_json: str, message: str) -> None:
    """Strict parser failures also exit cleanly from both normal command modes."""
    _init_fixture_repo(tmp_path)
    text = _state_fixture(raw_json)
    with pytest.raises(bootstrap.FirstAdoptionBootstrapError) as raised:
        bootstrap.find_existing_state(text)
    assert message in str(raised.value)
    _assert_cli_state_error(tmp_path, text, message)


def test_valid_version_and_repeated_names_in_distinct_objects() -> None:
    """Version one and separate local object namespaces are valid."""
    text = _state_fixture('{"schema_version": 1, "a": {"x": 1}, "b": {"x": 2}}')
    assert bootstrap.find_existing_state(text).state == {
        "schema_version": 1,
        "a": {"x": 1},
        "b": {"x": 2},
    }


def test_state_integer_limit_in_separate_process(tmp_path: Path) -> None:
    """The command respects the process's explicit integer digit limit."""
    _init_fixture_repo(tmp_path)
    flags = ("-X", "int_max_str_digits=640")
    probe = subprocess.run(
        [sys.executable, *flags, "-c", "import sys; print(sys.get_int_max_str_digits())"],
        check=True,
        capture_output=True,
        text=True,
    )
    effective_limit = int(probe.stdout)
    assert effective_limit == 640
    for digits in (effective_limit - 1, effective_limit):
        text = _state_fixture('{"schema_version": 1, "n": ' + "7" * digits + "}")
        (tmp_path / CHECKLIST).write_text(text, encoding="utf-8")
        result = _run_bootstrap_process(tmp_path, python_flags=flags)
        assert result.returncode == 0, result.stderr
    invalid = _state_fixture('{"schema_version": 1, "n": ' + "7" * (effective_limit + 1) + "}")
    _assert_cli_state_error(tmp_path, invalid, "not valid JSON", python_flags=flags)


@pytest.mark.parametrize(
    "status", [["resolved"], {"value": "resolved"}, [], {}, None, 7, False, "unexpected"]
)
def test_invalid_status_has_same_domain_error_everywhere(tmp_path: Path, status: Any) -> None:
    """Type validation keeps malformed statuses from leaking built-in exceptions."""
    decision = {"key": "k", "category": "custom", "question": "Q?", "status": status}
    state = {"schema_version": 1, "decisions": [decision]}
    message = f"Bootstrap decision k has unsupported status: {status!r}"

    with pytest.raises(bootstrap.FirstAdoptionBootstrapError) as normalized:
        bootstrap.normalize_decision(decision)
    with pytest.raises(bootstrap.FirstAdoptionBootstrapError) as merged:
        bootstrap.merge_bootstrap_state({"decisions": []}, state)
    assert str(normalized.value) == str(merged.value) == message

    _init_fixture_repo(tmp_path)
    _assert_cli_state_error(tmp_path, _state_fixture(json.dumps(state)), message)


def test_state_extensions_and_free_form_types_survive_cli_refresh(tmp_path: Path) -> None:
    """Exercise all free-form field and type combinations in one real write."""
    _init_fixture_repo(tmp_path)
    result = _run_bootstrap_process(tmp_path, "--write")
    assert result.returncode == 0, result.stderr
    checklist = tmp_path / CHECKLIST
    before = checklist.read_text(encoding="utf-8")
    visible_contract = before.split(STATE_BEGIN + "\n", 1)[0]
    assert "extension fields at the top level and on each decision" in visible_contract
    assert "Refresh keeps maintainer answers and annotations." in visible_contract
    assert "`asked_and_deferred` or `unavailable_manual_review_required` stay unresolved" in (
        visible_contract
    )
    assert "`not_yet_asked` to let an eligible generated response or empty answer track" in (
        visible_contract
    )
    assert "only when the complete record is recognizable as tool-generated" in visible_contract
    _, state = _written_state(before)
    first = state["decisions"][0]
    assert list(first) == [
        "key",
        "category",
        "question",
        "status",
        "answer",
        "evidence",
        "owner",
        "updated_utc",
        "dependent_files",
        "dependent_file_status",
        "notes",
    ]
    first["follow_up_issue"] = "#42"
    state["maintainer_notes"] = "keep me"
    values: list[object] = [[1], {"nested": "v"}, 7, None, False]
    fields = ("answer", "evidence", "owner", "updated_utc", "dependent_file_status", "notes")
    for index, value in enumerate(values):
        decision = {
            "key": f"custom.{index}",
            "category": "custom",
            "question": "Q?",
            "approved_by": "lead",
            **dict.fromkeys(fields, value),
        }
        normalized = bootstrap.normalize_decision(decision)
        assert normalized["status"] == "not_yet_asked"
        assert list(normalized)[-1] == "approved_by"
        for name in fields:
            assert normalized[name] == value and type(normalized[name]) is type(value)
        state["decisions"].append(decision)

    original_block = before.split(STATE_BEGIN + "\n", 1)[0]
    checklist.write_text(original_block + _state_fixture(json.dumps(state)), encoding="utf-8")
    options = ("--write", "--update-existing-todo-state")
    updated = _run_bootstrap_process(tmp_path, *options)
    assert updated.returncode == 0, updated.stderr
    assert "updated bootstrap-owned structured state block only" in updated.stdout
    _, written = _written_state(checklist.read_text(encoding="utf-8"))
    assert written["maintainer_notes"] == "keep me"
    assert written["decisions"][0]["follow_up_issue"] == "#42"
    by_key = {decision["key"]: decision for decision in written["decisions"]}
    for index, value in enumerate(values):
        record = by_key[f"custom.{index}"]
        assert record["approved_by"] == "lead"
        for name in fields:
            assert record[name] == value and type(record[name]) is type(value)

    updated_bytes = checklist.read_bytes()
    repeated = _run_bootstrap_process(tmp_path, *options)
    assert repeated.returncode == 0, repeated.stderr
    assert "structured state block was already current" in repeated.stdout
    assert checklist.read_bytes() == updated_bytes


def test_generated_module_answer_tracks_current_marker(tmp_path: Path) -> None:
    """Refresh actual checklist bytes for recorded, empty, and withdrawn selections."""
    _init_fixture_repo(tmp_path)
    _run_bootstrap(tmp_path, "--write", "--draft-marker", "never")
    checklist = tmp_path / CHECKLIST
    marker_path = ".template-sync/marker.yml"
    refresh_args = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    key = "template_sync.included_modules"
    for modules, expected in [
        (
            ["baseline", "agent-instructions"],
            ("resolved", "Recorded modules: agent-instructions, baseline", marker_path, "recorded"),
        ),
        ([], ("resolved", "Recorded modules: []", marker_path, "recorded")),
        (["markdown"], ("resolved", "Recorded modules: markdown", marker_path, "recorded")),
        (None, ("not_yet_asked", "", "", "not_finalized")),
    ]:
        if modules is None:
            (tmp_path / marker_path).unlink()
        else:
            _write_yaml(
                tmp_path,
                marker_path,
                {"template_sync": {"source_repo": SOURCE_REPO, "included_modules": modules}},
            )
        output = _run_bootstrap(tmp_path, *refresh_args)
        assert "updated bootstrap-owned structured state block only" in output
        _, state = _written_state(checklist.read_text(encoding="utf-8"))
        decision = next(record for record in state["decisions"] if record["key"] == key)
        assert (
            tuple(
                decision[name] for name in ("status", "answer", "evidence", "dependent_file_status")
            )
            == expected
        )
        before = checklist.read_bytes()
        assert "structured state block was already current" in _run_bootstrap(
            tmp_path, *refresh_args
        )
        assert checklist.read_bytes() == before


def _protected_row(path: str, decision: str, mode: str, reason: str, requires_decision: str) -> Any:
    """Build an explicit protected ledger row for response and reporting tests."""
    return bootstrap.sync_candidates.LedgerRow(
        path=path,
        manifest_modules="baseline",
        decision=decision,
        reason=reason,
        protected_file="Yes",
        requires_maintainer_decision=requires_decision,
        adoption_mode=mode,
        todo_link="",
        validation_commands="",
    )


@pytest.mark.parametrize(
    "answer",
    [
        "Recorded modules: agent-instructions, baseline (owner confirmation)",
        "Recorded modules: baseline, agent-instructions",
        "Recorded modules: agent-instructions, agent-instructions",
        "Recorded modules: agent-instructions,  baseline",
        "Recorded modules: baseline\n",
        "Recorded modules : baseline",
        "Recorded modules: none",
        "Recorded modules: ",
        False,
        0,
        None,
        [],
        {},
    ],
)
def test_refresh_preserves_noncanonical_module_answers(answer: Any) -> None:
    """Require a canonical whole answer before replacing any response field."""
    marker = bootstrap.sync_candidates.empty_marker_data()
    key = "template_sync.included_modules"
    previous = {
        "key": key,
        "category": "template_sync_state",
        "question": "Which manifest modules should this repository retain?",
        "status": "not_yet_asked",
        "answer": answer,
        "evidence": "maintainer evidence",
        "owner": "",
        "updated_utc": "",
        "dependent_files": [".template-sync/marker.yml"],
        "dependent_file_status": "maintainer recorded",
        "notes": "",
    }
    defaults = bootstrap.default_bootstrap_state(
        ledger_rows=(), marker_data=marker, marker_present=True
    )
    refreshed = bootstrap.merge_bootstrap_state(defaults, {"decisions": [previous]})
    decision = next(record for record in refreshed["decisions"] if record["key"] == key)
    assert decision == previous
    assert type(decision["answer"]) is type(answer)


@pytest.mark.parametrize(
    ("status", "rendered_status"),
    [
        ("asked_and_deferred", "asked and deferred"),
        (
            "unavailable_manual_review_required",
            "unavailable through current safe tooling / manual review required",
        ),
    ],
)
@pytest.mark.parametrize("answer", ["", "Recorded in template_sync.protected_file_decisions."])
def test_protected_response_waits_for_reset_despite_exact_marker(
    tmp_path: Path, status: str, rendered_status: str, answer: str
) -> None:
    """Keep the complete response and active disposition until the maintainer resets."""
    _init_fixture_repo(tmp_path)
    _run_bootstrap(tmp_path, "--write", "--draft-marker", "never")
    _write_yaml(
        tmp_path,
        ".template-sync/marker.yml",
        {
            "template_sync": {
                "source_repo": SOURCE_REPO,
                "included_modules": ["agent-instructions", "baseline"],
                "protected_file_decisions": [
                    {
                        "path": "AGENTS.md",
                        "decision": "MERGE",
                        "adoption_mode": "minimal-preservation",
                        "authorization_basis": "Maintainer gave explicit permission.",
                        "authorized_scope": "AGENTS.md only.",
                    }
                ],
            }
        },
    )
    checklist = tmp_path / CHECKLIST
    text = checklist.read_text(encoding="utf-8")
    _, state = _written_state(text)
    prefix = text.split(STATE_BEGIN + "\n", 1)[0]
    key = "protected_file_authorization:AGENTS.md"
    old = next(record for record in state["decisions"] if record["key"] == key)
    original_response = {
        "status": status,
        "answer": answer,
        "evidence": {"note": "keep this evidence"},
        "dependent_file_status": False,
    }
    annotations = {
        "owner": ["maintainer"],
        "updated_utc": None,
        "notes": {"kept": True},
        "dependent_files": ["AGENTS.md", "README.md"],
        "follow_up_issue": 42,
    }
    old.update(original_response)
    old.update(annotations)
    checklist.write_text(prefix + _state_fixture(json.dumps(state)), encoding="utf-8")
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    output = _run_bootstrap(tmp_path, *refresh)
    _, first = _written_state(checklist.read_text(encoding="utf-8"))
    kept = next(record for record in first["decisions"] if record["key"] == key)
    assert {name: kept[name] for name in original_response} == original_response
    assert kept["dependent_file_status"] is False
    assert {name: kept[name] for name in annotations} == annotations
    active = _section(output, "Protected-File Authorization Questions")
    assert f"Status: `{rendered_status}`" in active
    prompt = "- [ ] Does the maintainer authorize the selected action for `AGENTS.md`?"
    assert prompt in active

    kept["status"] = "not_yet_asked"
    checklist.write_text(prefix + _state_fixture(json.dumps(first)), encoding="utf-8")
    output = _run_bootstrap(tmp_path, *refresh)
    _, second = _written_state(checklist.read_text(encoding="utf-8"))
    resolved = next(record for record in second["decisions"] if record["key"] == key)
    assert {name: resolved[name] for name in original_response} == {
        "status": "resolved",
        "answer": "Recorded in template_sync.protected_file_decisions.",
        "evidence": {"note": "keep this evidence"},
        "dependent_file_status": "authorized",
    }
    assert {name: resolved[name] for name in annotations} == annotations
    protected = _section(output, "Protected-File Authorization Questions")
    assert prompt not in protected
    assert "\n- `AGENTS.md`\n" in protected


def test_overlapping_protected_rows_resume_one_question() -> None:
    """A later requiring row reopens one previously ledger-resolved record."""
    path = "docs/rules.md"
    first = _protected_row(path, "SKIP", "minimal-preservation", "row A", "No")
    second = _protected_row(path, "DEFER", "tailored", "row B", "Yes")
    marker = bootstrap.sync_candidates.empty_marker_data()
    first_state = bootstrap.default_bootstrap_state(ledger_rows=(first,), marker_data=marker)
    key = "protected_file_authorization:docs/rules.md"
    response_fields = ("status", "answer", "evidence", "dependent_file_status")
    first_decision = next(record for record in first_state["decisions"] if record["key"] == key)
    assert tuple(first_decision[name] for name in response_fields) == (
        "resolved",
        "Recorded in the template adoption ledger.",
        "Template Adoption Ledger",
        "recorded",
    )
    first_report = bootstrap.format_filtered_protected_questions(
        ledger_rows=(first,), state=first_state
    )
    assert first_report.count("`docs/rules.md`") == 1
    assert "No unresolved protected-file authorization questions remain." in first_report

    new_defaults = bootstrap.default_bootstrap_state(
        ledger_rows=(first, second), marker_data=marker
    )
    updated = bootstrap.merge_bootstrap_state(new_defaults, first_state)
    matches = [record for record in updated["decisions"] if record["key"] == key]
    assert len(matches) == 1
    assert matches[0]["question"] == (
        "Does the maintainer authorize the selected action for docs/rules.md? "
        "Ledger rows in source order: SKIP (adoption mode: minimal-preservation; reason: row A); "
        "DEFER (adoption mode: tailored; reason: row B)."
    )
    assert tuple(matches[0][name] for name in response_fields) == (
        "not_yet_asked",
        "",
        "",
        "not_finalized",
    )
    report = bootstrap.format_filtered_protected_questions(
        ledger_rows=(first, second), state=updated
    )
    assert report.count("`docs/rules.md`") == 1
    assert report.count("- [ ]") == 1
    assert "row A" in report and "row B" in report


def _legacy_protected_placeholder(path: str) -> dict[str, Any]:
    """Build the public v1 placeholder shape independently of the current writer."""
    return {
        "key": f"protected_file_authorization:{path}",
        "category": "protected_file_authorization",
        "question": (
            f"Does the maintainer authorize the selected action for {path}? "
            "Ledger decision: needs maintainer decision; adoption mode: minimal-preservation; "
            "reason: Protected path is not retained by included modules; confirm deferral or skip."
        ),
        "status": "not_yet_asked",
        "answer": "",
        "evidence": "",
        "owner": "",
        "updated_utc": "",
        "dependent_files": [path],
        "dependent_file_status": "not_finalized",
        "notes": "",
    }


def test_obsolete_manifest_placeholder_cleanup_is_idempotent(tmp_path: Path) -> None:
    """Remove a fixed generated placeholder and restore its fresh equivalent."""
    _init_fixture_repo(tmp_path)
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    _run_bootstrap(tmp_path, *refresh)
    checklist = tmp_path / CHECKLIST
    _, original = _written_state(checklist.read_text(encoding="utf-8"))
    key = "protected_file_authorization:AGENTS.md"
    original_record = next(record for record in original["decisions"] if record["key"] == key)
    expected = _legacy_protected_placeholder("AGENTS.md")
    expected["question"] = (
        "Does the maintainer authorize the selected action for AGENTS.md? "
        "Ledger decision: needs maintainer decision."
    )
    assert original_record == expected

    manifest = _manifest()
    mappings = manifest["template_manifest"]["path_mappings"]
    manifest["template_manifest"]["path_mappings"] = [
        mapping for mapping in mappings if mapping["pattern"] != "AGENTS.md"
    ]
    _write_yaml(tmp_path, ".template-sync/manifest.yml", manifest)
    first = _run_bootstrap(tmp_path, *refresh)
    assert "updated bootstrap-owned structured state block only" in first
    _, refreshed = _written_state(checklist.read_text(encoding="utf-8"))
    assert all(record["key"] != key for record in refreshed["decisions"])
    before = checklist.read_bytes()
    assert "structured state block was already current" in _run_bootstrap(tmp_path, *refresh)
    assert checklist.read_bytes() == before

    _write_yaml(tmp_path, ".template-sync/manifest.yml", _manifest())
    _run_bootstrap(tmp_path, *refresh)
    _, restored = _written_state(checklist.read_text(encoding="utf-8"))
    assert (
        next(record for record in restored["decisions"] if record["key"] == key) == original_record
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("key", "obsolete.A"),
        ("category", "custom"),
        ("question", "Please retain this record."),
        ("status", "asked_and_deferred"),
        ("answer", False),
        ("evidence", 0),
        ("owner", []),
        ("updated_utc", None),
        ("dependent_file_status", "finalized"),
        ("dependent_files", ["AGENTS.md", "README.md"]),
        ("notes", {}),
        ("extension", "retain"),
    ],
)
def test_obsolete_record_with_edited_field_is_retained(field: str, value: Any) -> None:
    """Changing any generated field or extending the record prevents cleanup."""
    draft = _legacy_protected_placeholder("AGENTS.md")
    draft[field] = value
    state = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [draft]})
    assert state["decisions"] == [draft]
    assert type(state["decisions"][0][field]) is type(value)


def test_refresh_cleans_new_marker_only_override_and_ownership_questions(tmp_path: Path) -> None:
    """Sole-row questions remain identifiable after their specific YAML entries are removed."""
    _init_fixture_repo(tmp_path)
    marker_path = ".template-sync/marker.yml"
    selection = {"source_repo": SOURCE_REPO, "included_modules": ["baseline"]}
    marker = {
        **selection,
        "protected_file_decisions": [
            {"path": "CLAUDE.md", "decision": "SKIP", "reason": "Retain for this baseline."},
            {
                "path": "GEMINI.md",
                "decision": "TAKE",
                "adoption_mode": "minimal-preservation",
                "authorization_basis": "Maintainer approved this action.",
                "authorized_scope": "The single GEMINI.md file.",
            },
        ],
        "local_overrides": [
            {
                "path": ".github/instructions/python.instructions.md",
                "default_decision": "DEFER",
                "reason": "Maintain the local guide.",
            },
            {
                "path": ".cursor/rules/retained-local/",
                "default_decision": "DEFER",
                "reason": "Maintain the directory of local rules.",
            },
        ],
        "local_path_ownership": [
            {"path": ".cursor/rules/adopter.mdc", "reason": "Maintain the local rule."},
        ],
    }
    _write_yaml(tmp_path, marker_path, {"template_sync": marker})
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    _run_bootstrap(tmp_path, *refresh)
    checklist = tmp_path / CHECKLIST
    _, original = _written_state(checklist.read_text(encoding="utf-8"))
    decisions = {record["key"]: record for record in original["decisions"]}
    paths = {
        "CLAUDE.md": "protected decision: SKIP",
        "GEMINI.md": "protected decision: TAKE",
        ".github/instructions/python.instructions.md": "local override",
        ".cursor/rules/retained-local/": "local override",
        ".cursor/rules/adopter.mdc": "local ownership",
    }
    saved_records = {}
    for path, action in paths.items():
        key = f"protected_file_authorization:{path}"
        saved_records[key] = decisions[key]
        assert decisions[key]["question"] == (
            f"Does the maintainer authorize the selected action for {path}? "
            f"Ledger decision: {action}."
        )
    assert decisions["protected_file_authorization:CLAUDE.md"]["dependent_file_status"] == (
        "recorded"
    )
    assert decisions["protected_file_authorization:GEMINI.md"]["dependent_file_status"] == (
        "authorized"
    )

    _write_yaml(tmp_path, marker_path, {"template_sync": selection})
    assert "updated bootstrap-owned structured state block only" in _run_bootstrap(
        tmp_path, *refresh
    )
    _, without_marker_entries = _written_state(checklist.read_text(encoding="utf-8"))
    assert all(record["key"] not in saved_records for record in without_marker_entries["decisions"])
    before = checklist.read_bytes()
    assert "structured state block was already current" in _run_bootstrap(tmp_path, *refresh)
    assert checklist.read_bytes() == before

    _write_yaml(tmp_path, marker_path, {"template_sync": marker})
    _run_bootstrap(tmp_path, *refresh)
    _, restored = _written_state(checklist.read_text(encoding="utf-8"))
    assert {
        record["key"]: record for record in restored["decisions"] if record["key"] in saved_records
    } == saved_records


def test_stale_check_precedes_normalization_and_matches_whole_question() -> None:
    """Retain appended notes and omissions from a stale record verbatim."""
    original = _legacy_protected_placeholder("AGENTS.md")
    cleaned = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [original]})
    assert cleaned["decisions"] == []
    missing_notes = dict(original)
    del missing_notes["notes"]
    appended = {**original, "question": original["question"] + " Please keep this record."}
    for retained in (missing_notes, appended):
        state = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [retained]})
        assert state["decisions"] == [retained]


def test_refresh_reports_and_preserves_ambiguous_obsolete_questions(tmp_path: Path) -> None:
    """Deleted ledger inputs leave free-form questions available for manual review."""
    _init_fixture_repo(tmp_path)
    refresh = ("--write", "--update-existing-todo-state", "--draft-marker", "never")
    _run_bootstrap(tmp_path, *refresh)
    checklist = tmp_path / CHECKLIST
    from_single = _legacy_protected_placeholder(".cursor/rules/old-single.mdc")
    from_ordered = _legacy_protected_placeholder(".cursor/rules/old-group.mdc")
    from_single["question"] = (
        "Does the maintainer authorize the selected action for .cursor/rules/old-single.mdc? "
        "Ledger decision: local override; adoption mode: tailored; reason: keep this sentence."
    )
    from_ordered["question"] = (
        "Does the maintainer authorize the selected action for .cursor/rules/old-group.mdc? "
        "Ledger rows in source order: SKIP (adoption mode: minimal-preservation; reason: row A); "
        "DEFER (adoption mode: tailored; reason: row B, with a maintainer note)."
    )
    text = checklist.read_text(encoding="utf-8")
    raw, state = _written_state(text)
    state["decisions"].extend((from_single, from_ordered))
    checklist.write_text(text.replace(raw, json.dumps(state), 1), encoding="utf-8")

    report = _run_bootstrap(tmp_path, *refresh)
    active_section = _section(report, "Active Owner Questions And Blocked State")
    obsolete_section = _section(report, "Retained Obsolete Protected Decisions")
    written = checklist.read_bytes()
    _, refreshed = _written_state(written.decode())
    for record in (from_single, from_ordered):
        assert record in refreshed["decisions"]
        assert record["key"] not in active_section
        assert record["key"] in obsolete_section
    assert "remove those you no longer need" in obsolete_section
    assert "structured state block was already current" in _run_bootstrap(tmp_path, *refresh)
    assert checklist.read_bytes() == written


@pytest.mark.parametrize("closed_question", [False, True])
def test_stale_generated_question_with_incompatible_response_is_preserved(
    closed_question: bool,
) -> None:
    """A valid response from another writer branch cannot establish authorship."""
    record = _legacy_protected_placeholder("AGENTS.md")
    if closed_question:
        record["question"] = (
            "Does the maintainer authorize the selected action for AGENTS.md? "
            "Ledger decision: needs maintainer decision."
        )
    record.update(
        status="resolved",
        answer="Recorded in the template adoption ledger.",
        evidence="Template Adoption Ledger",
        dependent_file_status="recorded",
    )
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


def test_stale_wildcard_question_with_ambiguous_resolution_is_preserved() -> None:
    """A resolved wildcard action cannot establish the original response source."""
    path = ".github/instructions/*.md"
    record = _legacy_protected_placeholder(path)
    record.update(
        question=(
            f"Does the maintainer authorize the selected action for {path}? "
            "Ledger decision: protected decision: TAKE."
        ),
        status="resolved",
        answer="Recorded in the template adoption ledger.",
        evidence="Template Adoption Ledger",
        dependent_file_status="recorded",
    )
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


def test_stale_directory_question_cannot_match_a_marker_file_decision() -> None:
    """An explicit directory key cannot carry a generated marker-file decision."""
    path = ".cursor/rules/retained-local/"
    record = _legacy_protected_placeholder(path)
    record.update(
        question=(
            f"Does the maintainer authorize the selected action for {path}? "
            "Ledger decision: protected decision: TAKE."
        ),
        status="resolved",
        answer="Recorded in template_sync.protected_file_decisions.",
        evidence=".template-sync/marker.yml",
        dependent_file_status="authorized",
    )
    result = bootstrap.merge_bootstrap_state({"decisions": []}, {"decisions": [record]})
    assert result["decisions"] == [record]


def test_write_todo_rejects_symlinked_checklist_path(tmp_path: Path) -> None:
    """A symlink at the checklist path is rejected before any write is attempted."""
    target = tmp_path / "outside-target.md"
    todo_path = tmp_path / "_TODO-repo-init.md"
    try:
        todo_path.symlink_to(target)  # broken symlink: the target does not exist
    except (OSError, NotImplementedError):
        pytest.skip("Filesystem does not support symlink creation")

    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )

    with pytest.raises(bootstrap.FirstAdoptionBootstrapError):
        bootstrap.write_todo_if_requested(
            todo_path=todo_path,
            todo_text="# Repository Initialization Checklist",
            existing_todo_text=None,
            merged_state=state,
            repo_root=tmp_path,
            write=True,
            update_existing_todo_state=False,
        )

    assert todo_path.is_symlink()
    assert not target.exists()  # the symlink target was not written through


def test_resumed_run_uses_structured_state_not_markdown_checkboxes(tmp_path: Path) -> None:
    """Loose Markdown checkbox state never suppresses unresolved questions."""
    _init_fixture_repo(tmp_path)
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        "# Repository Initialization Checklist\n\n"
        "- [x] Private vulnerability reporting decision: leave disabled\n",
    )

    loose_output = _run_bootstrap(tmp_path, "--draft-marker", "never")
    loose_active = _section(loose_output, "Active Owner Questions And Blocked State")

    assert "manual.github.private_vulnerability_reporting" in loose_active

    state = bootstrap.default_bootstrap_state(
        ledger_rows=(),
        marker_data=bootstrap.sync_candidates.empty_marker_data(),
    )
    state["decisions"][0]["status"] = bootstrap.RESOLVED_STATUS
    state["decisions"][0]["answer"] = "Owner chose to leave it disabled."
    state["decisions"][0]["evidence"] = "Maintainer note 2026-06-27"
    _write_text(
        tmp_path,
        "_TODO-repo-init.md",
        "# Repository Initialization Checklist\n\n" + bootstrap.bootstrap_contract_section(state),
    )

    structured_output = _run_bootstrap(tmp_path, "--draft-marker", "never")
    structured_active = _section(structured_output, "Active Owner Questions And Blocked State")
    structured_resolved = _section(structured_output, "Resolved Structured Decisions")
    questionnaire = _section(structured_output, "Maintainer Questionnaire")

    assert "manual.github.private_vulnerability_reporting" not in structured_active
    assert "manual.github.private_vulnerability_reporting" in structured_resolved
    assert "Should private vulnerability reporting" not in questionnaire
    assert "Resolved maintainer questions suppressed" in questionnaire


def test_protected_questions_reuse_preflight_output(tmp_path: Path) -> None:
    """Protected-file prompts come from the existing preflight helper."""
    _init_fixture_repo(tmp_path)

    output = _run_bootstrap(tmp_path, "--draft-marker", "never")
    protected_section = _section(output, "Protected-File Authorization Questions")

    assert (
        "- [ ] Does the maintainer authorize the selected action for "
        "`AGENTS.md`? Ledger decision:"
    ) in protected_section


def test_write_draft_marker_validates_and_creates_absent_marker(tmp_path: Path) -> None:
    """The explicit marker write path creates a schema-valid integrity-checked marker."""
    _init_fixture_repo(tmp_path)

    output = _run_bootstrap(tmp_path, "--write", "--write-draft-marker")

    marker_path = tmp_path / ".template-sync" / "marker.yml"
    marker_text = marker_path.read_text(encoding="utf-8")
    marker = yaml.safe_load(marker_text)
    assert "created from validated draft marker" in output
    assert marker["template_sync"]["source_repo"] == SOURCE_REPO
    assert marker["template_sync"]["included_modules"] == [
        "agent-instructions",
        "baseline",
        "markdown",
        "template-sync-support",
    ]
    assert marker_text == bootstrap.format_marker_yaml(marker)
    parse_marker_decision_data(marker, validate_protected_decision_integrity=True)


def test_existing_marker_is_preserved_by_write_draft_marker(tmp_path: Path) -> None:
    """Marker write mode refuses to overwrite existing marker content."""
    _init_fixture_repo(tmp_path)
    existing_marker: dict[str, Any] = {
        "template_sync": {
            "source_repo": SOURCE_REPO,
            "included_modules": ["baseline"],
            "host_provider": "github",
        }
    }
    _write_yaml(tmp_path, ".template-sync/marker.yml", existing_marker)
    before = (tmp_path / ".template-sync" / "marker.yml").read_text(encoding="utf-8")

    try:
        _run_bootstrap(
            tmp_path,
            "--write",
            "--write-draft-marker",
            "--draft-marker",
            "always",
        )
    except SystemExit as error:
        assert error.code == 1
    else:  # pragma: no cover - defensive assertion
        raise AssertionError("Expected marker overwrite refusal")
    assert (tmp_path / ".template-sync" / "marker.yml").read_text(encoding="utf-8") == before


def test_write_draft_marker_without_preview_still_creates_marker(tmp_path: Path) -> None:
    """--write-draft-marker writes the marker even when --draft-marker never hides the preview."""
    _init_fixture_repo(tmp_path)

    output = _run_bootstrap(tmp_path, "--write", "--write-draft-marker", "--draft-marker", "never")

    marker_path = tmp_path / ".template-sync" / "marker.yml"
    assert marker_path.is_file()
    assert "created from validated draft marker" in output
    # The preview is suppressed, so the draft-marker preview section is not printed.
    assert "## Draft `.template-sync/marker.yml`" not in output
    marker = yaml.safe_load(marker_path.read_text(encoding="utf-8"))
    parse_marker_decision_data(marker, validate_protected_decision_integrity=True)


def test_existing_durable_path_status_flags_symlinks(tmp_path: Path) -> None:
    """A symlinked or broken-symlink durable path is reported as a symlink, not found/missing."""
    target = tmp_path / "real-marker.yml"
    target.write_text("template_sync:\n  source_repo: x\n", encoding="utf-8")
    linked = tmp_path / "linked-marker.yml"
    broken = tmp_path / "broken-marker.yml"
    try:
        linked.symlink_to(target)
        broken.symlink_to(tmp_path / "does-not-exist.yml")
    except (OSError, NotImplementedError):
        pytest.skip("Filesystem does not support symlink creation")

    symlink_status = "present as a symlink (write mode will refuse it)"
    assert bootstrap.existing_durable_path_status(linked) == symlink_status
    assert bootstrap.existing_durable_path_status(broken) == symlink_status
    assert bootstrap.existing_durable_path_status(target) == "found"
    assert bootstrap.existing_durable_path_status(tmp_path / "absent.yml") == "missing"


def test_read_existing_todo_state_rejects_symlinked_checklist(tmp_path: Path) -> None:
    """A symlink (even broken) at the checklist path is rejected on read, not treated as missing."""
    todo_path = tmp_path / "_TODO-repo-init.md"
    try:
        todo_path.symlink_to(tmp_path / "missing-target.md")  # broken symlink
    except (OSError, NotImplementedError):
        pytest.skip("Filesystem does not support symlink creation")

    with pytest.raises(bootstrap.FirstAdoptionBootstrapError):
        bootstrap.read_existing_todo_state(todo_path)
