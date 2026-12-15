"""Test instruction-validator byte limits and controlled native input failures."""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from itertools import product
from pathlib import Path
from random import Random
from typing import Any

from tests._pytest_compat import pytest
from tests.test_instruction_profile import profile as write_standalone_profile
from tests.test_validate_instruction_contracts import (
    SCRIPT_PATH,
    _contracts,
    _marker,
    _write_common_contract_repo,
    _write_yaml,
)

SCRIPT_DIR = SCRIPT_PATH.parent
SHARED_SCRIPT_DIR = SCRIPT_PATH.parents[2] / ".github" / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
if str(SHARED_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_SCRIPT_DIR))

import instruction_contract_core as core  # noqa: E402
import validate_instruction_contracts as validator  # noqa: E402
from instruction_contract_support import (  # noqa: E402
    claude_frontmatter_end,
    lines_outside_markdown_fences,
    prepare_claude_import_source,
)
from template_sync_materialization_helpers import (  # noqa: E402
    TemplateSyncMaterializationError,
    load_json_mapping,
    load_yaml_mapping,
    read_repository_text,
)

# This acceptance boundary is intentionally independent of the production value.
ACCEPTED_LIMIT = 1_048_576
INPUT_PATHS = (
    "CLAUDE.md",
    ".template-sync/instruction-contracts.yml",
    ".template-sync/manifest.yml",
    ".template-sync/marker.yml",
    "schemas/template-sync-instruction-contracts.schema.json",
    "schemas/template-sync-manifest.schema.json",
    "schemas/template-sync-marker.schema.json",
)


def _write_input_fixture(root: Path) -> None:
    """Create actual validator inputs with a minimal independent policy."""
    _write_common_contract_repo(root, _contracts(required_headings=["# Required"]))
    (root / "CLAUDE.md").write_bytes(b"# Required\n")
    _write_yaml(root, ".template-sync/marker.yml", _marker(["agent-instructions"]))


def _run_input_validator(
    root: Path, script: Path = SCRIPT_PATH, mode: str = "downstream"
) -> subprocess.CompletedProcess[str]:
    """Run the real CLI, including the downstream-only marker reader."""
    return subprocess.run(
        [sys.executable, str(script), "--repo-root", str(root), "--mode", mode],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


@pytest.mark.parametrize("mode", ["upstream-template", "downstream", "standalone"])
@pytest.mark.parametrize("limit", [None, "recursion", "work"])
def test_public_cli_warns_for_the_file_that_reaches_a_claude_limit(
    mode: str, limit: str | None, tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """Exercise advisory fallback and normal success in every public mode."""
    import instruction_contract_core as core

    contracts = _contracts(required_headings=["# Required"])
    affected = "notes/CLAUDE.md"
    unaffected = "CLAUDE.md"
    contracts["instruction_contracts"].append(
        {**contracts["instruction_contracts"][0], "path": affected}
    )
    arguments = ["--repo-root", str(tmp_path)]
    if mode == "standalone":
        entry_script = SCRIPT_PATH.parents[2] / ".github/scripts/validate_instruction_profile.py"
        if not entry_script.is_file():
            pytest.skip("The standalone instruction-enforcement CLI is omitted in this profile.")
        import validate_instruction_profile as profile_validator

        write_standalone_profile(tmp_path)
        _write_yaml(tmp_path, ".github/instruction-contracts.yml", contracts)
        entry_point = profile_validator.main
    else:
        _write_input_fixture(tmp_path)
        if mode == "upstream-template":
            (tmp_path / ".template-sync/marker.yml").unlink()
        _write_yaml(tmp_path, ".template-sync/instruction-contracts.yml", contracts)
        arguments += ["--mode", mode]
        entry_point = validator.main

    affected_path = tmp_path / affected
    affected_path.parent.mkdir()
    affected_path.write_text("# Required\n\nContact notes@example.com.\n", encoding="utf-8")
    (tmp_path / unaffected).write_text(
        "# Required\n\nContact editor@example.com.\n", encoding="utf-8"
    )
    read_port = core.claude_port_imports

    def read_with_limit(source: str, **options: Any) -> tuple[tuple[int, str], ...]:
        if limit is not None and "notes@example.com" in source:
            budget = core.ClaudeMarkdownBudget(remaining=0)
            if limit == "recursion":
                budget.enter(core.MAXIMUM_CLAUDE_MARKDOWN_DEPTH + 1)
            else:
                budget.charge(1)
        return read_port(source, **options)

    monkeypatch.setattr(core, "claude_port_imports", read_with_limit)
    assert entry_point(arguments) == 0
    output = capsys.readouterr()
    assert f"Mode: {mode}" in output.out
    assert "Instruction-contract validation passed." in output.out
    scan_warnings = [
        line
        for line in output.out.splitlines()
        if "Used the conservative Claude import scan." in line
    ]
    expected = f"WARNING: '{affected}': Claude Markdown {limit} limit exceeded. "
    expected += "Used the conservative Claude import scan."
    assert scan_warnings == ([expected] if limit else [])
    assert "Active Claude imports:" not in output.out
    assert not output.err


@pytest.mark.parametrize("relative_path", INPUT_PATHS)
@pytest.mark.parametrize("size_delta", [-1, 0, 1])
def test_cli_byte_boundary_for_each_input_family(
    tmp_path: Path, relative_path: str, size_delta: int
) -> None:
    """Every file family accepts the exact limit and rejects one excess byte."""
    _write_input_fixture(tmp_path)
    target = tmp_path / relative_path
    original = target.read_bytes()
    target_size = ACCEPTED_LIMIT + size_delta
    assert len(original) <= target_size, (
        f"{relative_path}: original fixture has {len(original)} bytes; "
        f"requested boundary is {target_size} bytes"
    )
    target.write_bytes(original + b" " * (target_size - len(original)))
    assert target.stat().st_size == target_size

    result = _run_input_validator(tmp_path)
    if size_delta <= 0:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Instruction-contract validation passed." in result.stdout
    else:
        assert result.returncode == 1, result.stdout + result.stderr
        assert relative_path in result.stderr
        assert "exceeds the 1048576-byte input limit" in result.stderr
        assert "Traceback" not in result.stderr
        assert "validation passed" not in result.stdout


@pytest.mark.parametrize("relative_path", INPUT_PATHS)
def test_cli_malformed_utf8_has_a_controlled_failure(tmp_path: Path, relative_path: str) -> None:
    """Malformed instructions, control documents and schemas fail without a traceback."""
    _write_input_fixture(tmp_path)
    (tmp_path / relative_path).write_bytes(b"# \xc3(\n")
    result = _run_input_validator(tmp_path)

    assert result.returncode == 1, result.stdout + result.stderr
    assert relative_path in result.stderr
    assert "Invalid utf-8" in result.stderr
    assert "Traceback" not in result.stderr
    assert str(tmp_path) not in result.stderr


@pytest.mark.parametrize(
    "payload",
    [b"# Required\n" + b" " * ACCEPTED_LIMIT, b"# \xc3(\n"],
    ids=["oversized", "malformed-utf8"],
)
def test_upstream_mode_uses_the_same_input_guards(tmp_path: Path, payload: bytes) -> None:
    """Upstream validation cannot bypass the downstream-tested byte/decoding checks."""
    _write_input_fixture(tmp_path)
    (tmp_path / ".template-sync/marker.yml").unlink()
    (tmp_path / "CLAUDE.md").write_bytes(payload)
    result = _run_input_validator(tmp_path, mode="upstream-template")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "CLAUDE.md" in result.stderr
    assert "Traceback" not in result.stderr


def test_multibyte_limit_measures_bytes_before_decode(tmp_path: Path) -> None:
    """A complete multibyte character fits at the limit; one excess byte does not."""
    target = tmp_path / "policy.md"
    prefix = b"a" * (ACCEPTED_LIMIT - 2)
    target.write_bytes(prefix + "é".encode())
    assert read_repository_text(target, tmp_path, maximum_bytes=ACCEPTED_LIMIT) == (
        "a" * (ACCEPTED_LIMIT - 2) + "é"
    )
    target.write_bytes(prefix + "€".encode())
    with pytest.raises(TemplateSyncMaterializationError, match="exceeds"):
        read_repository_text(target, tmp_path, maximum_bytes=ACCEPTED_LIMIT)


@pytest.mark.parametrize("limit", [None, 128])
def test_reader_preserves_encoding_newlines_and_parser_failures(
    tmp_path: Path, limit: int | None
) -> None:
    """The optional cap does not change BOM, newline, mapping or syntax contracts."""
    target = tmp_path / "data.txt"
    target.write_bytes(b"one\r\ntwo\rthree\n")
    assert read_repository_text(target, tmp_path, maximum_bytes=limit) == "one\ntwo\nthree\n"
    target.write_bytes(b"\xef\xbb\xbfkey: value\r\n")
    assert load_yaml_mapping(target, tmp_path, maximum_bytes=limit) == {"key": "value"}
    target.write_bytes(b'\xef\xbb\xbf{"key": "value"}')
    with pytest.raises(TemplateSyncMaterializationError, match="Invalid JSON"):
        load_json_mapping(target, tmp_path, maximum_bytes=limit)
    target.write_bytes(b'{"key": "value"}')
    assert load_json_mapping(target, tmp_path, maximum_bytes=limit) == {"key": "value"}
    target.write_bytes(b"key: [")
    with pytest.raises(TemplateSyncMaterializationError, match="Invalid YAML"):
        load_yaml_mapping(target, tmp_path, maximum_bytes=limit)
    for loader in (load_json_mapping, load_yaml_mapping):
        target.write_bytes(b"[]")
        with pytest.raises(TemplateSyncMaterializationError, match="must contain"):
            loader(target, tmp_path, maximum_bytes=limit)
        target.write_bytes(b"\xc3(")
        with pytest.raises(TemplateSyncMaterializationError, match="Invalid utf-8") as caught:
            loader(target, tmp_path, maximum_bytes=limit)
        assert isinstance(caught.value.__cause__, UnicodeDecodeError)


def test_reader_preserves_absence_kind_containment_and_io_error(tmp_path: Path) -> None:
    """The new reader changes neither optional absence nor existing containment."""
    assert validator.read_instruction_file(tmp_path, "absent.md") is None
    (tmp_path / "directory.md").mkdir()
    with pytest.raises(validator.InstructionContractValidationError, match="not a regular file"):
        validator.read_instruction_file(tmp_path, "directory.md")
    with pytest.raises(TemplateSyncMaterializationError, match="escapes"):
        validator.read_instruction_file(tmp_path, "../outside.md")
    with pytest.raises(
        TemplateSyncMaterializationError, match="Unable to read absent.md"
    ) as caught:
        read_repository_text(tmp_path / "absent.md", tmp_path, maximum_bytes=128)
    assert isinstance(caught.value.__cause__, OSError)
    assert str(tmp_path) not in str(caught.value)


def _stale_guide_report(repo_root: Path) -> core.InstructionContractReport:
    """Run the real stale-section loop with the guide registered and no required anchors."""
    return core.validate_contracts(
        mode="downstream",
        repo_root=repo_root,
        contracts=(core.InstructionContract("AGENTS.md", ("agent-instructions",), (), ()),),
        protected_guide_section_obligations=(
            core.ProtectedGuideSectionObligation(
                "retired-guide",
                "AGENTS.md",
                ("azure-pipelines",),
                ("## Retired guide",),
                ("Retired guide phrase.",),
            ),
        ),
        included_modules={"agent-instructions"},
    )


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize(
    ("rows", "mark_count", "headings", "phrases"),
    [
        (("## Retired guide", "Retired guide phrase."), 0, True, True),
        (("## Retired guide", "Retired guide phrase."), 1, True, True),
        (("## Retired guide", "Retired guide phrase."), 2, False, True),
        (("```text", "## Retired guide", "Retired guide phrase.", "```"), 0, False, False),
        (("```text", "## Retired guide", "Retired guide phrase.", "```"), 1, False, False),
        (("```text", "## Retired guide", "Retired guide phrase.", "```"), 2, True, True),
        (("```text", "```", "\ufeff## Retired guide", "Retired guide phrase."), 1, False, True),
        (("## Retired\ufeff guide", "Retired guide\ufeff phrase."), 1, False, False),
    ],
)
def test_stale_guide_consumes_only_one_original_document_mark(
    tmp_path: Path,
    newline: str,
    rows: tuple[str, ...],
    mark_count: int,
    headings: bool,
    phrases: bool,
) -> None:
    """Check live and fenced anchors without invoking required-anchor matching."""
    path = tmp_path / "AGENTS.md"
    original = ("\ufeff" * mark_count + newline.join(rows) + newline).encode("utf-8")
    path.write_bytes(original)
    expected = []
    if headings:
        expected.append(
            ("AGENTS.md", "retired-guide", "heading", "## Retired guide", ("azure-pipelines",))
        )
    if phrases:
        expected.append(
            ("AGENTS.md", "retired-guide", "phrase", "Retired guide phrase.", ("azure-pipelines",))
        )

    report = _stale_guide_report(tmp_path)

    assert report.missing_anchors == ()
    assert [
        (item.path, item.contract_key, item.anchor_type, item.anchor, item.target_modules)
        for item in report.stale_protected_guide_sections
    ] == expected
    assert path.read_bytes() == original


def _protected_token_findings(repo_root: Path) -> tuple[core.ProtectedGuideReferenceFinding, ...]:
    """Exercise the shared token branch directly with original file bytes."""
    return core.protected_guide_reference_findings(
        repo_root=repo_root,
        obligation=core.ProtectedGuideReferenceObligation(
            "retired-reference",
            "AGENTS.md",
            "prose-reference",
            ("azure-pipelines",),
            None,
            ("Retired guide phrase.",),
        ),
    )


@pytest.mark.parametrize("reader", [_stale_guide_report, _protected_token_findings])
def test_protected_guide_mark_is_counted_before_strict_decoding(
    tmp_path: Path, reader: Any
) -> None:
    """The raw mark contributes three bytes and stays in UTF-8 error offsets."""
    path = tmp_path / "AGENTS.md"
    prefix = b"\xef\xbb\xbf## Retired guide\nRetired guide phrase.\n"
    exact = prefix + b" " * (ACCEPTED_LIMIT - len(prefix))
    path.write_bytes(exact)
    reader(tmp_path)
    assert path.read_bytes() == exact

    path.write_bytes(exact + b" ")
    with pytest.raises(TemplateSyncMaterializationError, match="exceeds the 1048576-byte"):
        reader(tmp_path)
    assert path.read_bytes() == exact + b" "

    malformed = b"\xef\xbb\xbf\xc3("
    path.write_bytes(malformed)
    with pytest.raises(TemplateSyncMaterializationError, match="Invalid utf-8") as caught:
        reader(tmp_path)
    cause = caught.value.__cause__
    assert isinstance(cause, UnicodeDecodeError)
    assert (cause.start, cause.end) == (3, 4)
    assert path.read_bytes() == malformed


def test_reader_bounds_the_actual_stream_request(tmp_path: Path, monkeypatch: Any) -> None:
    """A finite spy rejects an unbounded read even when its returned text is tiny."""
    requests: list[int] = []

    class BoundedStream(io.BytesIO):
        """Fail on any request that exceeds the independent read allowance."""

        def read(self, size: int | None = -1) -> bytes:
            assert size is not None and 0 <= size <= 129, "unbounded stream request"
            requests.append(size)
            return super().read(size)

    def open_stream(path: Path, *args: Any, **kwargs: Any) -> BoundedStream:
        assert path == tmp_path / "policy.md"
        assert args == ("rb",)
        return BoundedStream(b"small\r\n")

    monkeypatch.setattr(Path, "open", open_stream)
    assert read_repository_text(tmp_path / "policy.md", tmp_path, maximum_bytes=128) == "small\n"
    assert requests


@pytest.mark.parametrize(
    ("source", "expected", "end"),
    [
        (
            "---\ntitle: Meeting notes\n---\nMeeting notes.\nThe meeting starts at noon.\n",
            "\n\n\nMeeting notes.\nThe meeting starts at noon.\n",
            29,
        ),
        (
            "Meeting notes.\nThe meeting starts at noon.\n",
            "Meeting notes.\nThe meeting starts at noon.\n",
            None,
        ),
        ("\ufeff---\n\n\n  name: Orchard\n---\nOrchard", "\n\n\n\n\nOrchard", 26),
        ("---\u00a0\n  \n\t \n--- \t\n \nWelcome", "\n\n\n\n\nWelcome", 19),
        ("---\n\n\n\n| notes", "---\n\n\n\n| notes", None),
        ("---\n\n\nnotes---\n", "\n\n\n\n", 15),
        ("---\t\n\u2028\n---", "\n\n", 10),
        ("\ufeffNotes for the workshop.\n", "\ufeffNotes for the workshop.\n", None),
        ("---\r\n\U0001f9e9yaml---\r\n@docs/a.md\r\n", "\n\n@docs/a.md\r\n", 15),
        ("\ufeff\ufeff---\n---\nBody", "\ufeff\ufeff---\n---\nBody", None),
        ("---\rk: v\r---\r@docs/a.md", "---\rk: v\r---\r@docs/a.md", None),
        ("---\u0085\n---\n", "---\u0085\n---\n", None),
        ("--- title\n---\nBody", "--- title\n---\nBody", None),
        ("----\n---\nBody", "----\n---\nBody", None),
        ("---\n----\nBody", "\n-\nBody", 7),
    ],
)
def test_claude_frontmatter_full_loader_input(source: str, expected: str, end: int | None) -> None:
    """Check complete loaded and original views, plus the independent end coordinate."""
    loaded = prepare_claude_import_source(source)
    assert (loaded.text, loaded.frontmatter_end) == (expected, end)
    assert loaded.text.count("\n") == source.count("\n")
    if end is None:
        assert loaded.text is source


def _claude_frontmatter_oracle() -> re.Pattern[str]:
    """Spell out ECMAScript whitespace separately from the production character class."""
    points = (
        *range(0x9, 0xE),
        0x20,
        0xA0,
        0x1680,
        *range(0x2000, 0x200B),
        0x2028,
        0x2029,
        0x202F,
        0x205F,
        0x3000,
        0xFEFF,
    )
    space = "[" + re.escape("".join(map(chr, points))) + "]"
    return re.compile(rf"^---{space}*\n[\s\S]*?---{space}*\n?")


def test_claude_frontmatter_language_differential() -> None:
    """Check exact spans over exhaustive mixed short sequences and fixed seeded extensions."""
    oracle = _claude_frontmatter_oracle()
    alphabet = (
        "-",
        "\n",
        "\r",
        " ",
        "\t",
        "\u00a0",
        "\ufeff",
        "\u2028",
        "\u0085",
        "\x1c",
        "x",
        "\U0001f9e9",
    )
    cases = 0
    matches = 0
    for length in range(7):
        for symbols in product(alphabet, repeat=length):
            source = "---" + "".join(symbols)
            reference = oracle.match(source)
            assert claude_frontmatter_end(source) == (reference.end() if reference else None)
            cases += 1
            matches += int(reference is not None)
    assert (cases, matches) == (3_257_437, 612)

    rng = Random(919922)
    controls = (*alphabet, "", "--", "---", "value", "\u2007", "\u2029")
    matches = 0
    for index in range(40_000):
        opening = "".join(rng.choices(controls, k=index % 7))
        body = "".join(rng.choices(controls, k=rng.randrange(12)))
        close = rng.choice(("", "--", "---", "---", "text---"))
        tail = "".join(rng.choices(controls, k=index % 5))
        source = rng.choice(("", "\ufeff", "\ufeff\ufeff"))
        source += rng.choice(("---", "---\n", "----\n")) + opening + "\n" + body + close + tail
        reference = oracle.match(source.removeprefix("\ufeff"))
        loaded = prepare_claude_import_source(source)
        assert loaded.frontmatter_end == (reference.end() if reference else None), repr(source)
        matches += int(reference is not None)
    assert matches == 9_898


def test_claude_frontmatter_match_runs_once_on_unchanged_input(monkeypatch: Any) -> None:
    """Verify one actual call even when a leading BOM has to be preserved."""
    import instruction_contract_support as support

    raw = "\ufeff---\nNo close.\n"
    received: list[str] = []

    def record(source: str) -> int | None:
        received.append(source)
        return claude_frontmatter_end(source)

    monkeypatch.setattr(support, "claude_frontmatter_end", record)
    loaded = support.prepare_claude_import_source(raw)
    assert received == ["---\nNo close.\n"]
    assert loaded.text is raw and loaded.frontmatter_end is None


@pytest.mark.parametrize("maximum_bytes", [None, ACCEPTED_LIMIT])
def test_claude_frontmatter_reader_retains_source_line_endings(
    tmp_path: Path, maximum_bytes: int | None
) -> None:
    """Pass actual CRLF and bare CR bytes through the bounded or unbounded reader."""
    file = tmp_path / "CLAUDE.md"
    bare_cr = "---\ryaml: body\r---\r@docs/a.md"
    crlf = "---\r\nyaml: body---\r\n@docs/a.md\r\n"
    file.write_bytes(bare_cr.encode("utf-8"))
    original = read_repository_text(
        file, tmp_path, maximum_bytes=maximum_bytes, preserve_newlines=True
    )
    assert original == bare_cr and prepare_claude_import_source(original).text == bare_cr
    assert read_repository_text(file, tmp_path, maximum_bytes=maximum_bytes) == bare_cr.replace(
        "\r", "\n"
    )
    file.write_bytes(crlf.encode("utf-8"))
    original = read_repository_text(
        file, tmp_path, maximum_bytes=maximum_bytes, preserve_newlines=True
    )
    assert original == crlf
    assert prepare_claude_import_source(original).text == "\n\n@docs/a.md\r\n"


def test_claude_contract_reads_original_import_source_once(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Pass original bytes to the import scanner and retain existing authoring checks."""
    import instruction_contract_core as core

    file = tmp_path / "CLAUDE.md"
    raw = "---\rtitle: Example\r---\r\n# Required\r\nline one\rline two\r\n@docs/a.md"
    file.write_bytes(raw.encode("utf-8"))
    actual_reads: list[dict[str, Any]] = []
    actual_sources: list[str] = []
    read_text = core.read_repository_text
    scan_imports = core.active_claude_imports

    def record_read(path: Path, repo_root: Path, **options: Any) -> str:
        actual_reads.append(options)
        return read_text(path, repo_root, **options)

    def record_source(
        path: str, source: str, **options: Any
    ) -> tuple[core.ActiveClaudeImport, ...]:
        actual_sources.append(source)
        return scan_imports(path, source, **options)

    monkeypatch.setattr(core, "read_repository_text", record_read)
    monkeypatch.setattr(core, "active_claude_imports", record_source)
    contract = core.InstructionContract("CLAUDE.md", (), ("# Required",), ("line one\nline two",))
    report = core.validate_contracts(
        mode="upstream-template", repo_root=tmp_path, contracts=(contract,)
    )
    assert actual_reads == [{"maximum_bytes": ACCEPTED_LIMIT, "preserve_newlines": True}]
    assert actual_sources == [raw]
    assert not report.missing_anchors
    assert [(entry.line, entry.target) for entry in report.active_claude_imports] == [
        (4, "docs/a.md")
    ]


@pytest.mark.parametrize(
    ("source", "loaded", "line", "removed", "missing_heading"),
    [
        (
            "---\r\nname: example\r\n---\r\n# Fixture\r\n@docs/a.md\r\n",
            "\n\n\n# Fixture\r\n@docs/a.md\r\n",
            5,
            True,
            False,
        ),
        (
            "---\r\nsample: body---\r\n# Fixture\r\n@docs/a.md\r\n",
            "\n\n# Fixture\r\n@docs/a.md\r\n",
            4,
            True,
            False,
        ),
        (
            "---\nname: example---# Fixture\r\n@docs/a.md\n",
            "\n# Fixture\r\n@docs/a.md\n",
            3,
            True,
            True,
        ),
        (
            "\ufeff---\nname: example\n---\n# Fixture\n@docs/a.md\n",
            "\n\n\n# Fixture\n@docs/a.md\n",
            5,
            True,
            False,
        ),
        ("\ufeff# Fixture\n@docs/a.md\n", "\ufeff# Fixture\n@docs/a.md\n", 2, False, False),
        (
            "\ufeff\ufeff# Fixture\n@docs/a.md\n",
            "\ufeff\ufeff# Fixture\n@docs/a.md\n",
            2,
            False,
            True,
        ),
        (
            "--- title\n# Fixture\n@docs/a.md\n",
            "--- title\n# Fixture\n@docs/a.md\n",
            3,
            False,
            False,
        ),
        ("---\n# Fixture\n@docs/a.md\n", "---\n# Fixture\n@docs/a.md\n", 3, False, False),
        ("----\n# Fixture\n@docs/a.md\n", "----\n# Fixture\n@docs/a.md\n", 3, False, False),
    ],
)
def test_claude_contract_uses_exact_loader_view(
    tmp_path: Path,
    monkeypatch: Any,
    source: str,
    loaded: str,
    line: int,
    removed: bool,
    missing_heading: bool,
) -> None:
    """Observe complete loader output and original locations through the real contract entry."""
    import instruction_contract_core as core

    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    observations: list[tuple[str, str]] = []
    prepare_source = core.support.prepare_claude_import_source
    read_instruction_file = core.read_instruction_file
    active_imports = core.active_claude_imports
    reads: list[str] = []
    import_observations: list[str] = []

    def record_read(root: Path, path: str, *, preserve_newlines: bool = False) -> str | None:
        assert preserve_newlines
        reads.append(path)
        return read_instruction_file(root, path, preserve_newlines=preserve_newlines)

    def record_imports(
        path: str, original: str, *, on_limit: Callable[[str], None]
    ) -> tuple[core.ActiveClaudeImport, ...]:
        assert path == "CLAUDE.md"
        import_observations.append(original)
        return active_imports(path, original, on_limit=on_limit)

    def record(observed_source: str) -> core.support.ClaudeImportSource:
        result = prepare_source(observed_source)
        observations.append((observed_source, result.text))
        return result

    monkeypatch.setattr(core.support, "prepare_claude_import_source", record)
    monkeypatch.setattr(core, "read_instruction_file", record_read)
    monkeypatch.setattr(core, "active_claude_imports", record_imports)
    contract = core.InstructionContract("CLAUDE.md", (), ("# Fixture",), ())
    report = core.validate_contracts(
        mode="upstream-template", repo_root=tmp_path, contracts=(contract,)
    )
    assert reads == ["CLAUDE.md"]
    assert import_observations == [source]
    assert observations and set(observations) == {(source, loaded)}
    assert ("Claude frontmatter was removed from 'CLAUDE.md'." in report.warnings) == removed
    assert [(entry.line, entry.target) for entry in report.active_claude_imports] == [
        (line, "docs/a.md")
    ]
    assert bool(report.missing_anchors) == missing_heading
    if missing_heading:
        assert report.missing_anchors[0].anchor == "# Fixture"


def test_claude_frontmatter_completes_at_the_input_limit(tmp_path: Path) -> None:
    """Check three nonmatches, a full match, and the upper byte guard on actual files."""
    program = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from instruction_contract_support import (
    TemplateSyncMaterializationError, prepare_claude_import_source, read_repository_text,
)

root = Path(sys.argv[2])
path = root / "CLAUDE.md"
limit = 1_048_576
cases = (
    (b"---" + b" " * (limit - 3), False),
    (b"---" + b"\\n" * (limit - 3), False),
    (b"---\\n" + b"x" * (limit - 4), False),
    (b"---\\n" + b"x" * (limit - 8) + b"---\\n", True),
)
for body, matching in cases:
    assert len(body) == limit
    path.write_bytes(body)
    source = read_repository_text(path, root, maximum_bytes=limit, preserve_newlines=True)
    loaded = prepare_claude_import_source(source)
    assert loaded.frontmatter_end == (limit if matching else None)
    assert loaded.text == ("\\n\\n" if matching else source)
path.write_bytes(cases[-1][0] + b" ")
try:
    read_repository_text(path, root, maximum_bytes=limit, preserve_newlines=True)
except TemplateSyncMaterializationError as err:
    assert "CLAUDE.md exceeds the 1048576-byte input limit" in str(err)
else:
    raise AssertionError("oversized input reached frontmatter preprocessing")
print("CLAUDE FRONTMATTER WORKLOADS COMPLETE")
"""
    scripts = SCRIPT_DIR.parents[1] / ".github" / "scripts"
    result = subprocess.run(
        [sys.executable, "-c", program, str(scripts), str(tmp_path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == ["CLAUDE FRONTMATTER WORKLOADS COMPLETE"]


@pytest.mark.parametrize(
    "paragraph",
    [
        (
            "## Orchard notes\n\n"
            "- Confirm the apple inventory.\n"
            "- Record the verified total.\n\n"
            "The [garden guide](docs/garden.md) has more detail.\n\n"
        ),
        (
            "## Orchard records\n\n"
            "- Review the seasonal inventory.\n"
            "  - Count containers in the north bay.\n"
            "    - Record the count in the journal.\n"
            "      Keep the original record for comparison.\n\n"
        ),
    ],
    ids=["flat", "nested"],
)
def test_claude_import_scans_complete_at_the_input_limit(tmp_path: Path, paragraph: str) -> None:
    """Complete both import readers for ordinary files at the byte limit."""
    import instruction_contract_core as core

    target = "orchard-guide.md"
    suffix = f"See @{target} now.\n"
    repeats, padding = divmod(ACCEPTED_LIMIT - len(suffix), len(paragraph))
    filler = ("Orchard " * (padding // 8 + 1))[:padding]
    source = (paragraph * repeats + filler + suffix).encode("utf-8")
    assert len(source) == ACCEPTED_LIMIT
    path = tmp_path / "CLAUDE.md"
    path.write_bytes(source)

    loaded = read_repository_text(
        path, tmp_path, maximum_bytes=ACCEPTED_LIMIT, preserve_newlines=True
    )
    expected = ((repeats * paragraph.count("\n") + 1, target),)
    assert core.claude_port_imports(loaded) == expected
    combined = core.active_claude_imports("CLAUDE.md", loaded)
    assert tuple((entry.line, entry.target) for entry in combined) == expected


def test_claude_import_scans_an_in_budget_prose_paragraph(tmp_path: Path) -> None:
    """Exercise inline work for one large ordinary block without taking the fallback."""
    import instruction_contract_core as core

    sentence = "The orchard opens early and closes before dark. "
    reference = " Read @orchard-map.md for the office schedule.\n"
    size = 512 * 1024
    prose = (sentence * (size // len(sentence) + 1))[: size - len(reference)] + reference
    path = tmp_path / "CLAUDE.md"
    path.write_bytes(prose.encode("utf-8"))
    assert path.stat().st_size == size
    source = read_repository_text(path, tmp_path, maximum_bytes=ACCEPTED_LIMIT)
    warnings: list[str] = []
    assert core.claude_port_imports_or_fallback(source, on_limit=warnings.append) == (
        (1, "orchard-map.md"),
    )
    assert warnings == []


def test_claude_frontmatter_work_guard_rejects_uncapped_backtracking() -> None:
    """Restore the repeated search with an equivalent regex and require a reached timeout."""
    program = r"""
import re
import sys
sys.path.insert(0, sys.argv[1])
import instruction_contract_support as support

def unbounded(source):
    # Whitespace choice is immaterial to this ASCII work fixture.
    matched = re.match(r"^---\s*\n[\s\S]*?---\s*\n?", source)
    return matched.end() if matched else None

if sys.argv[2] == "mutant":
    support.claude_frontmatter_end = unbounded
raw = "---" + "\n" * (2 ** 18)
print("FRONTMATTER MATCH START", flush=True)
loaded = support.prepare_claude_import_source(raw)
assert loaded.text == raw and loaded.frontmatter_end is None
print("FRONTMATTER MATCH COMPLETE", flush=True)
"""
    scripts = SCRIPT_DIR.parents[1] / ".github" / "scripts"
    command = [sys.executable, "-c", program, str(scripts)]
    baseline = subprocess.run([*command, "baseline"], check=False, capture_output=True, timeout=10)
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr
    assert b"FRONTMATTER MATCH COMPLETE" in baseline.stdout
    with pytest.raises(subprocess.TimeoutExpired) as timed_out:
        subprocess.run([*command, "mutant"], check=False, capture_output=True, timeout=4)
    assert b"FRONTMATTER MATCH START" in (timed_out.value.output or b"")
    assert b"FRONTMATTER MATCH COMPLETE" not in (timed_out.value.output or b"")


@pytest.mark.parametrize("guard", ["size", "decode", "read"])
def test_independent_input_oracles_kill_removed_guards(tmp_path: Path, guard: str) -> None:
    """Each actual guard is necessary for an independently stated acceptance check."""
    fixture = tmp_path / "fixture"
    _write_input_fixture(fixture)
    mutant_dir = tmp_path / "mutant"
    mutant_dir.mkdir()
    for source in SCRIPT_DIR.iterdir():
        if source.suffix == ".py" and source.is_file() and not source.is_symlink():
            shutil.copyfile(source, mutant_dir / source.name)
    shared = SCRIPT_DIR.parents[1] / ".github" / "scripts"
    for name in ("instruction_contract_core.py", "instruction_contract_support.py"):
        shutil.copyfile(shared / name, mutant_dir / name)
    helper = mutant_dir / "instruction_contract_support.py"
    source_text = helper.read_text(encoding="utf-8")
    substitutions = {
        "size": ("if len(data) > maximum_bytes:", "if False:"),
        "decode": ("except UnicodeDecodeError as error:", "except UnicodeEncodeError as error:"),
        "read": ("stream.read(maximum_bytes + 1)", "stream.read()"),
    }
    old, new = substitutions[guard]
    assert source_text.count(old) == 1
    helper.write_text(source_text.replace(old, new), encoding="utf-8")

    if guard == "read":
        # The spy oracle is separate from the predicate being removed.
        probe = """import io
from pathlib import Path
from template_sync_materialization_helpers import read_repository_text
class FiniteStream(io.BytesIO):
    def read(self, size=-1):
        assert 0 <= size <= 129, "unbounded stream request"
        return super().read(size)
Path.open = lambda *args, **kwargs: FiniteStream(b"valid")
assert read_repository_text(Path("policy.md"), Path("."), maximum_bytes=128) == "valid"
"""
        baseline = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=SCRIPT_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        changed = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=mutant_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        assert baseline.returncode == 0, baseline.stderr
        assert changed.returncode != 0
        assert "unbounded stream request" in changed.stderr
    else:
        payload = b"# Required\n" + b" " * ACCEPTED_LIMIT if guard == "size" else b"# \xc3(\n"
        (fixture / "CLAUDE.md").write_bytes(payload)
        baseline = _run_input_validator(fixture)
        changed = _run_input_validator(fixture, mutant_dir / SCRIPT_PATH.name)
        assert baseline.returncode == 1 and "Traceback" not in baseline.stderr
        if guard == "size":
            assert changed.returncode == 0, changed.stdout + changed.stderr
        else:
            assert changed.returncode == 1
            assert "UnicodeDecodeError" in changed.stderr and "Traceback" in changed.stderr


def _run_profile_root_probe(
    root: Path, *, fault: str = "none", invocation: str = "explicit"
) -> subprocess.CompletedProcess[str]:
    """Inject only public path-resolution failures into the actual copied CLI."""
    program = """import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent))
import validate_instruction_profile as validator
original_resolve = Path.resolve
root, fault, invocation = sys.argv[2:]
def resolve(path, *args, **kwargs):
    selected = fault.startswith("selected-") and str(path) == root
    default = fault.startswith("default-") and str(path) == validator.__file__
    if selected or default:
        if fault.endswith("generic"):
            raise OSError(None, None, "/private-fixture/root-marker")
        raise PermissionError(13, "Permission denied", "/private-fixture/root-marker")
    return original_resolve(path, *args, **kwargs)
Path.resolve = resolve
argv = ["--repo-root", root]
if invocation == "default":
    argv = []
elif invocation == "help":
    argv = ["--help"]
elif invocation == "bad-argument":
    argv.append("--unsupported-mode")
raise SystemExit(validator.main(argv))
"""
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            program,
            str(root / ".github/scripts/validate_instruction_profile.py"),
            str(root),
            fault,
            invocation,
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


# These deployment fixtures copy optional runtime files from the complete template.
@pytest.mark.upstream_template_only
@pytest.mark.parametrize("root_kind", ["selected", "default"])
@pytest.mark.parametrize(
    ("error_kind", "expected_error"),
    [
        ("permission", "ERROR: PermissionError: Permission denied\n"),
        ("generic", "ERROR: OSError: I/O error\n"),
    ],
)
def test_profile_root_resolution_failure_is_sanitized(
    tmp_path: Path, root_kind: str, error_kind: str, expected_error: str
) -> None:
    """Default and selected roots fail truthfully without filename disclosure."""
    write_standalone_profile(tmp_path)
    assert not (tmp_path / ".template-sync").exists()
    assert not (tmp_path / "pyproject.toml").exists()

    result = _run_profile_root_probe(tmp_path, fault=f"{root_kind}-{error_kind}")

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout == ""
    assert result.stderr == expected_error
    assert "Traceback" not in result.stderr
    assert "/private-fixture/root-marker" not in result.stderr
    assert str(tmp_path) not in result.stderr


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("invocation", "expected_exit"),
    [("explicit", 0), ("default", 0), ("help", 0), ("bad-argument", 2)],
)
def test_profile_root_guard_preserves_command_behavior(
    tmp_path: Path, invocation: str, expected_exit: int
) -> None:
    """Valid roots, default lookup and argument-parser exits retain their meanings."""
    write_standalone_profile(tmp_path)
    result = _run_profile_root_probe(tmp_path, invocation=invocation)

    assert result.returncode == expected_exit, result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    if invocation in {"explicit", "default"}:
        assert "Instruction-contract validation passed." in result.stdout
        assert "Mode: standalone" in result.stdout
        assert result.stderr == ""
    elif invocation == "help":
        assert "--repo-root" in result.stdout
        assert result.stderr == ""
    else:
        assert "unrecognized arguments: --unsupported-mode" in result.stderr
        assert "validation passed" not in result.stdout


@pytest.mark.upstream_template_only
def test_profile_root_guard_preserves_marker_adapter_exit(tmp_path: Path) -> None:
    """A real adapter subprocess retains its native failure code."""
    write_standalone_profile(tmp_path)
    _write_yaml(
        tmp_path,
        ".github/instruction-profile.yml",
        {"version": 1, "mode": "marker", "context": "downstream"},
    )
    adapter = tmp_path / ".template-sync/scripts/validate_instruction_contracts.py"
    adapter.parent.mkdir(parents=True)
    adapter.write_text("raise SystemExit(7)\n", encoding="utf-8")

    result = _run_profile_root_probe(tmp_path)

    assert result.returncode == 7, result.stdout + result.stderr
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("root_kind", ["selected", "default"])
def test_profile_root_failure_oracle_detects_removed_guard(tmp_path: Path, root_kind: str) -> None:
    """Removing the actual handler exposes the independently fixed path sentinel."""
    write_standalone_profile(tmp_path)
    script = tmp_path / ".github/scripts/validate_instruction_profile.py"
    baseline = _run_profile_root_probe(tmp_path, fault=f"{root_kind}-permission")
    assert baseline.returncode == 1
    assert baseline.stderr == "ERROR: PermissionError: Permission denied\n"
    original = script.read_text(encoding="utf-8")
    guard = "except OSError as error:"
    assert original.count(guard) == 1
    script.write_text(original.replace(guard, "except FileExistsError as error:"), encoding="utf-8")

    mutant = _run_profile_root_probe(tmp_path, fault=f"{root_kind}-permission")

    assert mutant.returncode == 1
    assert "Traceback" in mutant.stderr
    assert "PermissionError" in mutant.stderr
    assert "/private-fixture/root-marker" in mutant.stderr
    assert not list((tmp_path / ".github/scripts").rglob("*.pyc"))


def test_protected_token_scans_ordinary_and_footnote_fences_from_original_rows() -> None:
    """Consume one initial mark in each view while keeping an additional mark literal."""
    note = "[^note]: ~~~text\n    Violet\n    ~~~\n\nOrchard.\n"
    single = lines_outside_markdown_fences(
        "\ufeff" + note,
        fence_context=core.MARKDOWN_FENCE_CONTEXT,
        markdown_document=True,
        consume_initial_bom=True,
    )
    assert single == ((4, ""), (5, "Orchard."))
    double = lines_outside_markdown_fences(
        "\ufeff\ufeff" + note,
        fence_context=core.MARKDOWN_FENCE_CONTEXT,
        markdown_document=True,
        consume_initial_bom=True,
    )
    assert double[:2] == ((1, "\ufeff[^note]: ~~~text"), (2, "    Violet"))
