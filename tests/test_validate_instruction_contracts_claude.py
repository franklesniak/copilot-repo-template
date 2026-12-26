"""Exercise Claude imports, loaded instructions, and Git inventory validation."""

from __future__ import annotations

import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast

from tests import instruction_contract_test_support
from tests._pytest_compat import pytest
from tests.instruction_contract_test_support import (
    CORE_PATH,
    SCRIPT_PATH,
    _contracts,
    _copy_mutation_surface,
    _marker,
    _run_validator,
    _section_entries,
    _write_common_contract_repo,
    _write_text,
    _write_yaml,
)

anchor_validator = instruction_contract_test_support.anchor_validator
rendered_source_core = instruction_contract_test_support.rendered_source_core


def _write_claude_import_fixture(repo_root: Path, text: str) -> None:
    """Write a minimal cataloged Claude contract for import-scanner tests."""
    _write_common_contract_repo(repo_root, _contracts(required_headings=["# Fixture"]))
    _write_text(repo_root, "CLAUDE.md", text)


def _initialize_git_repository(repo_root: Path) -> None:
    """Initialize an isolated Git worktree without requiring commit identity."""
    result = subprocess.run(
        ["git", "init", "--quiet", str(repo_root)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _git_add(repo_root: Path, relative_path: str) -> None:
    """Force one fixture path into the isolated index."""
    result = subprocess.run(
        ["git", "-C", str(repo_root), "add", "-f", "--", relative_path],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _copy_validator_sources(destination: Path, *, legacy_imports_only: bool = False) -> Path:
    """Copy the validator module surface for an independent mutant run."""
    destination.mkdir()
    _copy_mutation_surface(destination)
    script = destination / SCRIPT_PATH.name
    if legacy_imports_only:
        source = script.read_text(encoding="utf-8")
        port = "loaded=claude_port_imports_or_fallback(text, on_limit=on_limit)"
        assert source.count(port) == 1
        script.write_text(source.replace(port, "loaded=()"), encoding="utf-8")
    return script


def _run_validator_with_environment(
    repo_root: Path, environment: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run upstream validation with an explicit inherited environment."""
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--repo-root",
            str(repo_root),
            "--mode",
            "upstream-template",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )


@pytest.mark.parametrize(
    ("text", "targets"),
    [
        pytest.param(
            "# Fixture\n\n@relative.md @/absolute.md @~/personal.md @../parent.md @LICENSE",
            {"relative.md", "/absolute.md", "~/personal.md", "../parent.md", "LICENSE"},
            id="active-target-forms",
        ),
        pytest.param(
            "# Fixture\n\n>@quoted.md\n\n- > @nested.md",
            {"quoted.md", "nested.md"},
            id="blockquote-and-list",
        ),
        pytest.param(
            "# Fixture\n\nText <!-- @inline.md --> remains prose.",
            {"inline.md"},
            id="inline-comment-is-not-exempt",
        ),
        pytest.param(
            "# Fixture\n\nUnmatched ` delimiter leaves @visible.md live.",
            {"visible.md"},
            id="unmatched-code-run",
        ),
        pytest.param(
            "# Fixture\n\nUse `@inline.md` and ``@double.md``.\n"
            "A `multiline\n@multi.md` span.\n\n"
            "```text\n@fenced.md\n```\n~~~text\n@tilde.md\n~~~\n"
            "> ```text\n> @quoted-fence.md\n> ```\n"
            "- ~~~text\n  @list-fence.md\n  ~~~\n",
            set(),
            id="code-spans-and-fences",
        ),
        pytest.param(
            "# Fixture\n\n<!--\n```\n@hidden.md\n```\n--> @tail.md",
            {"tail.md"},
            id="block-comment-state-and-live-tail",
        ),
        pytest.param(
            "# Fixture\n\n> <!--\n> @hidden.md\n> -->\n\n- <!-- @also-hidden.md -->",
            set(),
            id="block-comments-in-containers",
        ),
        pytest.param(
            "# Fixture\n\n@claude start review loop\n@codex review\n"
            "mail@example.com and (@not-boundary.md)",
            set(),
            id="commands-email-and-nonboundary",
        ),
        pytest.param(
            "# Fixture\n\n@claude-policy.md @codex.md",
            {"claude-policy.md", "codex.md"},
            id="bot-prefixes-are-imports",
        ),
    ],
)
def test_active_claude_import_scanner_literals_and_boundaries(
    tmp_path: Path, text: str, targets: set[str]
) -> None:
    """Only documented literal contexts and exact bot commands are exempt."""
    _write_claude_import_fixture(tmp_path, text)
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == (1 if targets else 0), result.stdout + result.stderr
    entries = _section_entries(result.stdout, "Active Claude imports")
    observed = {entry.rsplit("@", 1)[-1] for entry in entries}
    assert observed == targets


@pytest.mark.parametrize(
    ("prefix", "delimiter", "content", "legacy_matches"),
    [
        ("\U0001f642", "*", "!sample", True),
        ("\U0001f642", "**", "!sample", True),
        ("\U00010400", "_", "sample", False),
        ("\U00010400", "__", "sample", False),
    ],
)
def test_claude_loader_emphasis_uses_previous_utf16_unit(
    monkeypatch: Any, prefix: str, delimiter: str, content: str, legacy_matches: bool
) -> None:
    """Keep loader and legacy emphasis boundary rules separate."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    text = f"{prefix}{delimiter}{content}{delimiter}."
    legacy = list(text)
    loaded = list(text)
    pairs: dict[int, int] = {}
    core.mask_claude_emphasis(text, legacy, {}, {})
    core.mask_claude_emphasis(text, loaded, {}, {}, pairs, loader_boundaries=True)
    assert (legacy != list(text)) is legacy_matches
    assert bool(pairs) is not legacy_matches
    assert len(legacy) == len(loaded) == len(text)


@pytest.mark.parametrize(
    ("body", "targets"),
    [
        pytest.param(
            "> > `start\n> > @README`\n",
            set(),
            id="nested-quote-multiline-literal",
        ),
        pytest.param(
            "- > `start\n  > @README`\n",
            set(),
            id="list-quote-multiline-literal",
        ),
        pytest.param(
            "> - `start\n>   @README`\n",
            set(),
            id="quote-list-multiline-literal",
        ),
        pytest.param(
            "`start\n    @README`\n",
            set(),
            id="indented-paragraph-continuation-literal",
        ),
        pytest.param(
            "- - `start\n    @README`\n",
            set(),
            id="nested-list-multiline-literal",
        ),
        pytest.param(
            "> > `start\n> @README\n> > end`\n",
            set(),
            id="partial-lazy-nested-quote-literal",
        ),
        pytest.param(
            "100. `start\n     @README`\n",
            set(),
            id="ordered-list-multiline-literal",
        ),
        pytest.param(
            "- `unmatched\n- @README\n- closing`\n",
            {"README"},
            id="new-list-items-break-unmatched-span",
        ),
        pytest.param(
            "> - `unmatched\n> - @README\n> - closing`\n",
            {"README"},
            id="new-quoted-list-items-break-unmatched-span",
        ),
        pytest.param(
            "`unmatched\n> @README\nclosing`\n",
            {"README"},
            id="new-quote-breaks-unmatched-span",
        ),
        pytest.param(
            "> `unmatched\n@README\n> closing`\n",
            set(),
            id="lazy-quote-continuation-remains-literal",
        ),
        pytest.param(
            "`open\n0. @README\nclose`\n",
            set(),
            id="ordered-zero-cannot-interrupt-root-paragraph",
        ),
        pytest.param(
            "`open\n2. @README\nclose`\n",
            set(),
            id="ordered-two-cannot-interrupt-root-paragraph",
        ),
        pytest.param(
            "`open\n003. @README\nclose`\n",
            set(),
            id="ordered-leading-zero-cannot-interrupt-root-paragraph",
        ),
        pytest.param(
            "`open\n2) @README\nclose`\n",
            set(),
            id="ordered-parenthesis-cannot-interrupt-root-paragraph",
        ),
        pytest.param(
            "> `open\n> 2. @README\n> close`\n",
            set(),
            id="ordered-two-cannot-interrupt-quoted-paragraph",
        ),
        pytest.param(
            "`open\n2. # @README\nclose`\n",
            set(),
            id="heading-after-ordered-two-remains-paragraph-text",
        ),
        pytest.param(
            "`open\n2. > @README\nclose`\n",
            set(),
            id="quote-after-ordered-two-remains-paragraph-text",
        ),
        pytest.param(
            "> `open\n> 2. # @README\n> close`\n",
            set(),
            id="quoted-heading-after-ordered-two-remains-paragraph-text",
        ),
        pytest.param(
            "> `open\n> 2. > @README\n> close`\n",
            set(),
            id="quoted-quote-after-ordered-two-remains-paragraph-text",
        ),
        pytest.param(
            "`open\n1. @README\nclose`\n",
            {"README"},
            id="ordered-one-interrupts-root-paragraph",
        ),
        pytest.param(
            "`open\n- @README\nclose`\n",
            {"README"},
            id="bullet-interrupts-root-paragraph",
        ),
        pytest.param(
            "1. `open\n2. @README\n3. close`\n",
            {"README"},
            id="ordered-sibling-items-remain-boundaries",
        ),
        pytest.param(
            "1. `open\n2) @README\n3. close`\n",
            {"README"},
            id="ordered-delimiter-change-remains-boundary",
        ),
        pytest.param(
            "- `open\n2. @README\nclose`\n",
            {"README"},
            id="bullet-list-exit-before-ordered-two-remains-boundary",
        ),
        pytest.param(
            "1. `open\n   2. @README\n   close`\n",
            {"README"},
            id="ordered-two-under-active-list-starts-a-child-item",
        ),
        pytest.param(
            "> `open\n2. @README\nclose`\n",
            {"README"},
            id="ordered-two-after-quote-exit-remains-boundary",
        ),
        pytest.param(
            "- > `open\n> @README\nclose`\n",
            {"README"},
            id="quote-after-list-exit-remains-boundary",
        ),
        pytest.param(
            "- > `open\n@README\n> close`\n",
            {"README"},
            id="later-quote-after-list-exit-remains-boundary",
        ),
        pytest.param(
            "- > > `open\n> @README\n> close`\n",
            {"README"},
            id="nested-quote-after-list-exit-remains-boundary",
        ),
        pytest.param(
            "- - > `open\n  > @README\n  > close`\n",
            {"README"},
            id="quote-after-nested-list-exit-remains-boundary",
        ),
        pytest.param(
            "- > `open\n  > @README\n  > close`\n",
            set(),
            id="properly-indented-list-quote-remains-literal",
        ),
        pytest.param(
            "- > `open\n@README\nclose`\n",
            set(),
            id="fully-lazy-list-quote-remains-literal",
        ),
        pytest.param(
            "> - `open\n> @README\n> close`\n",
            {"README"},
            id="quote-list-exit-leaves-visible-ancestor-text",
        ),
        pytest.param(
            "- > > `open\n  > @README\n  > > close`\n",
            set(),
            id="partial-nested-quote-with-list-indent-remains-literal",
        ),
    ],
)
def test_active_import_code_spans_respect_markdown_paragraph_containers(
    tmp_path: Path, body: str, targets: set[str]
) -> None:
    """Code spans stay within one explicit or lazy container paragraph."""
    _write_claude_import_fixture(tmp_path, "# Fixture\n\n" + body)
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == (1 if targets else 0), result.stdout + result.stderr
    entries = _section_entries(result.stdout, "Active Claude imports")
    observed = {entry.rsplit("@", 1)[-1] for entry in entries}
    assert observed == targets
    if body in ("1. `open\n   2. @README\n   close`\n", "> - `open\n> @README\n> close`\n"):
        assert entries == {"CLAUDE.md:4: @README"}
        assert result.stdout.splitlines().count("  - CLAUDE.md:4: @README") == 1


@pytest.mark.parametrize(
    "mutation",
    [
        "paragraph-key",
        "container-continuation",
        "ordered-interruption",
        "ordered-after-list-exit",
        "quote-after-list-exit",
        "split-list-laziness",
    ],
)
def test_active_import_container_span_mutants_are_detected(tmp_path: Path, mutation: str) -> None:
    """Independent outcomes kill paragraph and container-transition regressions."""
    if mutation == "paragraph-key":
        body = "- `unmatched\n- @README\n- closing`\n"
        expected_returncode = 0
        original = "key = (line.paragraph_id, width)"
        replacement = "key = (0, width)"
    elif mutation == "container-continuation":
        body = "> > `start\n> > @README`\n"
        expected_returncode = 1
        original = "same_container = continuation is not None"
        replacement = "same_container = False"
    elif mutation == "ordered-interruption":
        body = "`open\n2. @README\nclose`\n"
        expected_returncode = 1
        original = 'if marker[0].isdigit() and marker[:-1] != "1":'
        replacement = "if False:"
    elif mutation == "ordered-after-list-exit":
        body = "- `open\n2. @README\nclose`\n"
        expected_returncode = 0
        original = "if relative_list is not None and not omitted_container_prefix:"
        replacement = "if relative_list is not None:"
    elif mutation == "quote-after-list-exit":
        body = "- > `open\n> @README\nclose`\n"
        expected_returncode = 0
        original = "if consumed and omitted_list_indentation:"
        replacement = "if False and omitted_list_indentation:"
    else:
        body = "- > `open\n@README\nclose`\n"
        expected_returncode = 1
        original = (
            "else:\n"
            "            omitted_container_prefix = True\n"
            "            omitted_list_indentation = True"
        )
        replacement = "else:\n            return None"
    _write_claude_import_fixture(tmp_path, "# Fixture\n\n" + body)
    mutant = _copy_validator_sources(tmp_path / f"mutant-{mutation}", legacy_imports_only=True)
    baseline = _run_validator(tmp_path, "--mode", "upstream-template", script=mutant)
    assert baseline.returncode == 1 - expected_returncode, baseline.stdout + baseline.stderr
    check_readme_retention = mutation in {"paragraph-key", "ordered-after-list-exit"}
    if check_readme_retention:
        assert _section_entries(baseline.stdout, "Active Claude imports") == {
            "CLAUDE.md:4: @README"
        }
        assert baseline.stdout.splitlines().count("  - CLAUDE.md:4: @README") == 1

    source = mutant.read_text(encoding="utf-8")
    assert source.count(original) == 1
    mutant.write_text(source.replace(original, replacement), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(mutant),
            "--repo-root",
            str(tmp_path),
            "--mode",
            "upstream-template",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == expected_returncode, result.stdout + result.stderr
    if check_readme_retention:
        assert not _section_entries(result.stdout, "Active Claude imports")


def test_policy_anchor_reader_keeps_its_list_paragraph_boundaries(
    anchor_validator: Any, tmp_path: Path
) -> None:
    """A reference ends policy prose before the list fence and the following heading."""
    text = "- Intro\n[a]: b\nwords <!-- hidden\n  ```\n-->\n## Required\n"
    assert anchor_validator.required_anchor_inputs(text) == (
        "- Intro\n[a]: b\nwords <!-- hidden\n\n\n",
        "\n\n\n\n\n",
    )
    _write_common_contract_repo(
        tmp_path, _contracts(required_headings=["## Required"], required_phrases=["Required"])
    )
    _write_text(tmp_path, "CLAUDE.md", text)
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "missing required heading: ## Required" in result.stdout
    assert "missing required phrase: Required" in result.stdout
    core = anchor_validator
    for row, active in (("[a]: b", True), ("<span>", False), ("  <DIV>", True)):
        assert not core.claude_paragraph_text(row, paragraph_active=active)
        assert core.claude_import_paragraph_text(row, paragraph_active=active)
    assert core.claude_explicit_container("> -     note") == ((("quote", 1), ("list", 5)), 7, False)
    assert core.claude_import_explicit_container("> -     note") == (
        (("quote", 1), ("list", 2)),
        4,
        False,
    )


def test_active_import_container_normalization_is_bounded_and_fail_visible() -> None:
    """Measure the legacy import scan independently of the additive loader."""
    program = r"""
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)

consume_blockquote_prefix = validator.consume_blockquote_prefix
calls = 0

def count_blockquote_prefix(*args, **kwargs):
    global calls
    calls += 1
    return consume_blockquote_prefix(*args, **kwargs)

validator.consume_blockquote_prefix = count_blockquote_prefix
text = "- > " * 25_000 + "@README\n"
imports = validator.legacy_claude_imports("CLAUDE.md", text)
assert [(item.line, item.target) for item in imports] == [(1, "README")]
assert 0 < calls < 5000, f"Consumed {calls} blockquote prefixes"
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(SCRIPT_PATH.parent)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_active_imports_preserve_legacy_spelling_and_add_loader_only_rows(
    monkeypatch: Any,
) -> None:
    """Exercise both readers through the uninstrumented combined entry point."""
    source = "# Fixture\n\n@legacy.md#fragment\n\n- trail\n> ```\n> @route.md\n"
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    warnings: list[str] = []

    imports = core.active_claude_imports("CLAUDE.md", source, on_limit=warnings.append)

    assert [(item.line, item.target) for item in imports] == [
        (3, "legacy.md#fragment"),
        (7, "route.md"),
    ]
    assert warnings == []


@pytest.mark.parametrize("check", ["count", "completion"])
def test_active_import_legacy_container_readers_bound_suffix_copies(check: str) -> None:
    """Test copied suffix work separately from successful public scan completion."""
    program = r"""
import sys
sys.path.insert(0, sys.argv[1])
import instruction_contract_core as validator

class TracedLine(str):
    returned_characters = 0

    def __getitem__(self, index):
        value = super().__getitem__(index)
        if isinstance(index, slice):
            self.returned_characters += len(value)
        return value

public_lines = []
count_copies = sys.argv[2] == "count"
line_type = TracedLine if count_copies else str
for row in range(1, 4_001):
    depth = 6 + (row - 1) % 17
    item = line_type("- > " * depth + f"Read @README on row {row}.")
    quote = line_type("> " * depth + "  Read @README within the active item.")
    continuation = line_type("  > " * depth + f"Read @README on row {row}.")
    active_steps = (("list", 2), ("quote", 1)) * depth

    normalized, content = validator.claude_container_content(item)
    assert content == f"Read @README on row {row}."
    assert normalized == " " * (4 * depth) + content

    steps, end, overflow = validator.claude_import_explicit_container(quote)
    assert (steps, end, overflow) == ((("quote", depth),), 2 * depth, False)

    result = validator.claude_continuation_content_offset(continuation, active_steps, 0)
    assert result == validator.ClaudeContinuation(content_offset=4 * depth)

    if count_copies:
        for reader, line in zip(("item", "quote", "continuation"),
                                (item, quote, continuation), strict=True):
            assert line.returned_characters <= 4 * len(line), (
                f"{reader} reader on row {row} returned {line.returned_characters} characters "
                f"for an input of length {len(line)}"
            )
    else:
        public_lines.append(item)

if not count_copies:
    text = "\n".join(public_lines) + "\n"
    actual = validator.active_claude_imports("CLAUDE.md", text)
    assert [(finding.line, finding.target) for finding in actual] == [
        (row, "README") for row in range(1, 4_001)
    ]
print(f"Legacy import {sys.argv[2]} verified 4000 physical rows")
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(CORE_PATH.parent), check],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == f"Legacy import {check} verified 4000 physical rows\n"


def test_active_import_scan_covers_cataloged_nested_claude_file(tmp_path: Path) -> None:
    """A retained nested exact-basename Claude contract receives the same scan."""
    contracts = {
        "instruction_contracts": [
            {
                "path": "tools/CLAUDE.md",
                "requires_modules": ["agent-instructions"],
                "required_headings": ["# Nested"],
            }
        ]
    }
    _write_common_contract_repo(tmp_path, contracts)
    _write_text(tmp_path, "tools/CLAUDE.md", "# Nested\n\n@outside.md\n")
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "tools/CLAUDE.md:3: @outside.md" in result.stdout


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "# Fixture\n\n<!-->\n\nRead @FIELDMAP.md now.\n",
            [[5, "FIELDMAP.md"]],
            id="short-comment",
        ),
        pytest.param(
            "# Fixture\n\n<!--->\n\nRead @notes.md now.\n",
            [[5, "notes.md"]],
            id="short-comment-with-hyphen",
        ),
        pytest.param(
            "# Fixture\n\n- <!-- reminder\n\nRead @FIELDMAP.md now.\n",
            [[5, "FIELDMAP.md"]],
            id="dedented-after-list-comment",
        ),
        pytest.param(
            "# Fixture\n\n> <!-- reminder\n\nRead @FIELDMAP.md now.\n",
            [[5, "FIELDMAP.md"]],
            id="unquoted-after-quote-comment",
        ),
        pytest.param(
            "- > route note\n\n  <!-- reminder\n\n@FIELDMAP.md\n",
            [[5, "FIELDMAP.md"]],
            id="outer-list-comment-after-quote",
        ),
        pytest.param(
            "# Fixture\n\n<details>\n```\n</details>\n\nRead @FIELDMAP.md now.\n",
            [[7, "FIELDMAP.md"]],
            id="fence-marker-in-details",
        ),
        pytest.param(
            "# Fixture\n\n<pre>\nfield entry\n\n```\n</pre>\n\nRead @FIELDMAP.md now.\n",
            [[9, "FIELDMAP.md"]],
            id="fence-marker-in-pre",
        ),
        pytest.param(
            "# Fixture\n\n- Trail note\n  <div>\n  ```\n\n  @route.md\n",
            [[7, "route.md"]],
            id="fence-marker-in-list-html",
        ),
        pytest.param(
            "<div>\n<!-- reminder\n\nRead @notes.md now.\n",
            [[4, "notes.md"]],
            id="html-block-ends-before-dedented-comment-text",
        ),
        pytest.param("<!-- reminder\n\n@behind.md\n", [], id="unclosed-root-comment"),
        pytest.param("- <!-- reminder\n  @behind.md\n  -->\n", [], id="inside-list-comment"),
        pytest.param("> <!-- reminder\n> @behind.md\n> -->\n", [], id="inside-quote-comment"),
        pytest.param(
            "<div>\n<!-- @behind.md\nstill hidden --> @visible.md\n\n",
            [[3, "visible.md"]],
            id="raw-html-comment-and-visible-tail",
        ),
        pytest.param(
            "<details>\n\n```\n@behind.md\n```\n",
            [],
            id="real-fence-after-html",
        ),
        pytest.param(
            "Paragraph\n<span>\n\n```\n@behind.md\n```\n",
            [],
            id="real-fence-after-inline-tag",
        ),
        pytest.param(
            "# Fixture\n\n<!-- reminder --> Example: `see @FIELDMAP.md now`\n",
            [[3, "FIELDMAP.md"]],
            id="literal-one-line-comment-tail",
        ),
        pytest.param(
            "# Fixture\n\n<!--\nreminder\n--> Example: `see @FIELDMAP.md now`\n",
            [[5, "FIELDMAP.md"]],
            id="literal-multiline-comment-tail",
        ),
    ],
)
def test_active_imports_keep_comment_and_html_block_boundaries(
    text: str, expected: list[list[int | str]]
) -> None:
    """Distinguish hidden comments and real fences from literal HTML and visible tails."""
    assert text.endswith("\n") and "\r" not in text
    for line, target in expected:
        assert isinstance(line, int) and "@" + str(target) in text.split("\n")[line - 1]
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected


@pytest.mark.parametrize(
    ("text", "legacy", "port"),
    [
        pytest.param(
            "- item\n  <scripts>\n  ```\n  @inside.md\n  ```\n  @later.md\n",
            ((6, "later.md"),),
            ((6, "later.md"),),
            id="longer-script-item",
        ),
        pytest.param(
            "<preview>\n```\n\n```\n@later.md\n",
            ((5, "later.md"),),
            ((5, "later.md"),),
            id="longer-pre-root",
        ),
        pytest.param(
            "<widget>\n```\n\n```\n@later.md\n",
            ((5, "later.md"),),
            (),
            id="ordinary-complete-tag-root",
        ),
        pytest.param(
            "- <widget>\n  ```\n\n  ```\n  @later.md\n",
            ((5, "later.md"),),
            (),
            id="ordinary-complete-tag-item-start",
        ),
        pytest.param(
            "> <widget>\n> ```\n>\n> ```\n> @later.md\n",
            ((5, "later.md"),),
            (),
            id="ordinary-complete-tag-quoted",
        ),
        pytest.param(
            "- item\n  <script>\n  ```\n  @inside.md\n  ```\n  </script>\n  @later.md\n",
            ((7, "later.md"),),
            ((7, "later.md"),),
            id="raw-script-item",
        ),
        pytest.param(
            "<script>\n@visible.md\n```\n@inside.md\n</style>\n@still-inside.md\n</script>\n@after.md\n",
            ((2, "visible.md"), (8, "after.md")),
            ((8, "after.md"),),
            id="matching-raw-end",
        ),
        pytest.param(
            "<pre>\n```\n@inside.md </pre> @after.md\n",
            ((3, "after.md"),),
            (),
            id="raw-fence-ends-at-matching-tag",
        ),
        pytest.param(
            "> <span>\n<span>\n```\n@inside.md\n\n```\n@later.md\n",
            ((7, "later.md"),),
            ((7, "later.md"),),
            id="lazy-quote-following-tag",
        ),
        pytest.param(
            "> <span>\n<DIV>\n```\n@inside.md\n\n```\n@later.md\n",
            ((7, "later.md"),),
            ((7, "later.md"),),
            id="lazy-quote-noninterrupting-block-tag",
        ),
        pytest.param(
            "<div\tclass=x>\n```\n\n```\n@later.md\n",
            ((5, "later.md"),),
            ((5, "later.md"),),
            id="tab-attribute-root",
        ),
        pytest.param(
            "- <div\tclass=x>\n  ```\n\n  ```\n  @later.md\n",
            ((5, "later.md"),),
            ((5, "later.md"),),
            id="tab-attribute-item-opening",
        ),
        pytest.param(
            "- item\n  <div\tclass=x>\n  ```\n\n  ```\n  @later.md\n",
            (),
            (),
            id="tab-attribute-item-continuation-closing-fence",
        ),
        pytest.param(
            "- item\n  <div\tclass=x>\n  ```\n\n  @notes.md\n",
            ((5, "notes.md"),),
            ((5, "notes.md"),),
            id="tab-attribute-item-continuation",
        ),
    ],
)
def test_claude_tag_fence_ownership(
    anchor_validator: Any,
    text: str,
    legacy: tuple[tuple[int, str], ...],
    port: tuple[tuple[int, str], ...],
) -> None:
    """Compare each reader and the combined line union on the original fixture."""
    for line, target in (*legacy, *port):
        assert "@" + target in text.split("\n")[line - 1]
    core = anchor_validator
    assert (
        tuple((item.line, item.target) for item in core.legacy_claude_imports("CLAUDE.md", text))
        == legacy
    )
    assert core.claude_port_imports(text) == port
    assert (
        tuple((item.line, item.target) for item in core.active_claude_imports("CLAUDE.md", text))
        == legacy
    )


@pytest.mark.parametrize(
    ("text", "legacy", "port"),
    [
        ("<div>\n```\n@before.md\n\n```\n", (), ()),
        ("<div>\n```\nbody\n\n@middle.md\n```\n", (), ((5, "middle.md"),)),
        ("<div>\n```\nbody\n\n```\n@after.md\n", ((6, "after.md"),), ()),
        ("<div>\n```\n@hidden.md\n\n<span>\n```\n@visible.md\n", ((7, "visible.md"),), ()),
        ("<div>\n```\n@hidden.md\n\n</div>\n```\n@after.md\n", ((7, "after.md"),), ()),
        ("<div>\n```\n@hidden.md\n</div>\n```\n@after.md\n", ((6, "after.md"),), ()),
        ("<div>\n```\n@hidden.md\n\n</span>\n```\n@after.md\n", ((7, "after.md"),), ()),
        ("<div>\n`````info\nalpha\n\n<details>\n```\n@hidden.md\n\n```\n@visible.md\n", (), ()),
        ("<details>\n```\n@hidden.md\n\n<pre>\n```\n@visible.md\n", ((7, "visible.md"),), ()),
        (
            "> <div>\n> ```\n> @hidden.md\n>\n> <span>\n> ```\n> @visible.md\n",
            ((7, "visible.md"),),
            (),
        ),
        (
            "- item\n  <div>\n  ```\n  @hidden.md\n\n  <span>\n  ```\n  @visible.md\n",
            ((8, "visible.md"),),
            (),
        ),
        (
            "<div>\n```\n@hidden.md\n\n```markdown\n@inside.md\n```\n@visible.md\n",
            ((8, "visible.md"),),
            ((8, "visible.md"),),
        ),
        ("<div>\n```\n\n@middle.md\n```\n", (), ((4, "middle.md"),)),
        ("- <div>\n  ```\n  body\n\n  ```\n  @after.md\n", ((6, "after.md"),), ()),
        ("> <div>\n> ```\n> body\n>\n> ```\n> @after.md\n", ((6, "after.md"),), ()),
        (
            "- item\n  <widget>\n  ```\n  body\n\n  ```\n  @after.md\n",
            ((7, "after.md"),),
            (),
        ),
        (
            "- item\n  <DIV>\n  ```\n\n  @inside.md\n  ```\n  @later.md\n",
            ((5, "inside.md"),),
            ((5, "inside.md"),),
        ),
        (
            "<div>\n````\n@before.md\n```\n\n@middle.md\n````\n@after.md\n",
            ((8, "after.md"),),
            ((6, "middle.md"),),
        ),
        (
            "<details>\n```\n</details>\n\n@outside.md\n```\n@inside.md\n```\n",
            ((5, "outside.md"),),
            ((5, "outside.md"),),
        ),
        (
            "- <div>\n  ```\n  @body.md\n\n@outside.md\n```\n@inside.md\n```\n",
            ((5, "outside.md"),),
            ((5, "outside.md"),),
        ),
        (
            "<div>\n```\n@body.md\n\n@later.md\n",
            (),
            ((5, "later.md"),),
        ),
        ("<div>\n<!--\n```\n-->\n\n```\n@inside.md\n```\n", (), ()),
    ],
)
def test_claude_blank_ended_html_fence_pairs(
    anchor_validator: Any,
    text: str,
    legacy: tuple[tuple[int, str], ...],
    port: tuple[tuple[int, str], ...],
) -> None:
    """Verify inherited pairs, independent loader additions, and physical source positions."""
    core = anchor_validator
    for line, target in (*legacy, *port):
        assert "@" + target in text.split("\n")[line - 1]
    assert (
        tuple((item.line, item.target) for item in core.legacy_claude_imports("CLAUDE.md", text))
        == legacy
    )
    assert core.claude_port_imports(text) == port
    legacy_lines = {line for line, _ in legacy}
    expected = sorted((*legacy, *(entry for entry in port if entry[0] not in legacy_lines)))
    assert [
        (item.line, item.target) for item in core.active_claude_imports("CLAUDE.md", text)
    ] == expected


def test_claude_html_fence_reads_only_the_following_row(
    anchor_validator: Any, monkeypatch: Any
) -> None:
    """Ignore apparent markers and keep a wide fence active across narrower markers."""
    core = anchor_validator
    is_literal = core.claude_html_fence_is_literal
    inspected: list[str] = []

    def counted(following: str, *args: Any, **kwargs: Any) -> bool:
        inspected.append(following)
        return cast(bool, is_literal(following, *args, **kwargs))

    monkeypatch.setattr(core, "claude_html_fence_is_literal", counted)
    elements = "<div>\n```info\n</div>\n\n" * 100
    text = elements + "<div>\n`````info\nbody\n" + "```\n@hidden.md\n" * 1000 + "`````\n@after.md\n"
    hits = core.legacy_claude_imports("CLAUDE.md", text)
    assert [(item.line, item.target) for item in hits] == [(text.count("\n"), "after.md")]
    assert inspected == ["</div>\n"] * 100 + ["body\n"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "# Fixture\n\n```\nsample\n```~\n@route.md\n```\n",
            [[6, "route.md"]],
        ),
        (
            "# Fixture\n\n~~~\nsample\n~~~`\n@route.md\n~~~\n",
            [[6, "route.md"]],
        ),
        (
            "# Fixture\n\n```\nsample\n```\t\n@hidden-route.md\n```\n@after-trail.md\n",
            [[8, "after-trail.md"]],
        ),
        ("```\nsample\n```~x\n@hidden-route.md\n```\n", []),
        ("````\nsample\n```~\n@hidden-route.md\n````\n", []),
        ("```\nsample\n``` ~\n@hidden-route.md\n```\n", []),
        ("```\nsample\n```~  \n@route.md\n", [[4, "route.md"]]),
    ],
)
def test_active_import_fence_suffix_rules(text: str, expected: list[list[int | str]]) -> None:
    """Check delimiter width, legal mixed suffixes and literal trailing whitespace."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected


def test_active_import_fence_suffix_guard_is_independently_causal(tmp_path: Path) -> None:
    """Restoring the shared fence rule hides the legacy mixed-suffix result."""
    text = "# Fixture\n\n```\nsample\n```~\n@route.md\n```\n"
    assert _legacy_import_pairs(text, CORE_PATH.parent) == [[6, "route.md"]]
    source = CORE_PATH.read_text(encoding="utf-8")
    guard = "if claude_fence_closes(fence_content, active_fence):"
    replacement = """if parse_fence_close_from_content(
                    fence_content,
                    fence_character=active_fence.character,
                    minimum_length=active_fence.length,
                    allow_arbitrary_indent=active_fence.allow_arbitrary_indent,
                ):"""
    assert source.count(guard) == 1
    (tmp_path / CORE_PATH.name).write_text(source.replace(guard, replacement), encoding="utf-8")
    support = CORE_PATH.parent / "instruction_contract_support.py"
    shutil.copyfile(support, tmp_path / support.name)
    assert _legacy_import_pairs(text, tmp_path) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("-\n  ```\n@FIELDMAP.md\n", [[3, "FIELDMAP.md"]]),
        ("-\n  ```\n  @hidden.md\n@later.md\n", [[4, "later.md"]]),
        ("-\n  ```\n  @hidden.md\n  ```\n  @later.md\n", [[5, "later.md"]]),
        ("> -\n>   ```\n>   @hidden.md\n> @later.md\n", [[4, "later.md"]]),
        ("# Fixture\n\n*     ```\n     @route.md\n", [[4, "route.md"]]),
        ("# Fixture\n\n*     ```\n      @hidden.md\n", []),
        ("# Fixture\n\n*    ```\n     @hidden.md\n", []),
        (
            "# Fixture\n\n*     ```\n     @route.md\n      @continuation.md\n",
            [[4, "route.md"], [5, "continuation.md"]],
        ),
    ],
)
def test_active_import_list_fence_ownership(text: str, expected: list[list[int | str]]) -> None:
    """Check item-fence exits and the relative indentation of an overpadded item."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "# Fixture\n\n- Reading example: `read @FIELDMAP.md for context`\n",
            [[3, "FIELDMAP.md"]],
        ),
        (
            "# Fixture\n\n1. Route note\n   - Reading example: `read @manual/route.md for context`\n",
            [[4, "manual/route.md"]],
        ),
        ("# Fixture\n\n100. `begin\n     @HANDBOOK.md#map`\n", [[4, "HANDBOOK.md"]]),
        ("> - Reading: `read @FIELDMAP.md for context`\n", [[1, "FIELDMAP.md"]]),
        ("- > Reading: `read @FIELDMAP.md for context`\n", []),
        ("-\tReading: `read @FIELDMAP.md for context`\n", [[1, "FIELDMAP.md"]]),
        ("-\t\tReading: `read @FIELDMAP.md for context`\n", []),
        ("Introductory note\n-\tReading: `read @FIELDMAP.md for context`\n", []),
        ("`read @FIELDMAP.md for context`\n", []),
        ("- Reading: `@FIELDMAP.md`\n", []),
        ("- Reading: `read @FIELDMAP.md`\n", []),
        ("- Reading: `read @FIELDMAP.md#map`\n", [[1, "FIELDMAP.md"]]),
        ("- Reading: `read @a\\ field.md for context`\n", [[1, "a field.md"]]),
        ("- Reading: `read @claude review @codex review`\n", []),
        ("- # Heading `read @FIELDMAP.md for context`\n", []),
        ("- `begin\n@HANDBOOK.md#map`\n", [[2, "HANDBOOK.md"]]),
        (
            "- Read @before.md#keep then `see @inside.md#part for context` and @after.md\n",
            [[1, "before.md#keep"], [1, "inside.md"], [1, "after.md"]],
        ),
    ],
)
def test_active_import_raw_list_codespans(text: str, expected: list[list[int | str]]) -> None:
    """Exercise the raw list reading without expanding it to root or quoted prose."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected


@pytest.mark.parametrize(
    ("text", "guard", "replacement", "expected"),
    [
        (
            "-\n  ```\n@FIELDMAP.md\n",
            "fence_offset = claude_block_container_offset(line, fence_owner)",
            "fence_offset = 0",
            [[3, "FIELDMAP.md"]],
        ),
        (
            "# Fixture\n\n*     ```\n     @route.md\n",
            'if source.startswith(" ", end):',
            "if False:",
            [[4, "route.md"]],
        ),
        (
            "- Reading example: `read @FIELDMAP.md for context`\n",
            "raw_list_code_spans.append((position, span_end))",
            "pass",
            [[1, "FIELDMAP.md"]],
        ),
    ],
)
def test_active_import_list_guards_are_independently_causal(
    tmp_path: Path,
    text: str,
    guard: str,
    replacement: str,
    expected: list[list[int | str]],
) -> None:
    """Restore each discarded legacy reading on the actually reached caller."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected
    source = CORE_PATH.read_text(encoding="utf-8")
    assert source.count(guard) == 1
    (tmp_path / CORE_PATH.name).write_text(source.replace(guard, replacement), encoding="utf-8")
    support = CORE_PATH.parent / "instruction_contract_support.py"
    shutil.copyfile(support, tmp_path / support.name)
    assert _legacy_import_pairs(text, tmp_path) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("- route note\n    >@FIELDMAP.md\n", [[2, "FIELDMAP.md"]]),
        ("    >@FIELDMAP.md\n", []),
        ("Introductory note\n2) ``` @FIELDMAP.md\n", [[2, "FIELDMAP.md"]]),
        ("Introductory note\n01) ``` @FIELDMAP.md\n", [[2, "FIELDMAP.md"]]),
        ("- Read the note\nMore text\n2) ```\n   @notes.md\n   ```\n", []),
        ("- Read the note\nMore text\n  2) ```\n     @notes.md\n     ```\n", []),
        ("Introductory note\n1) ``` @hidden.md\n   @inside.md\n   ```\n", []),
        ("Introductory note\n\n2) ``` @hidden.md\n   @inside.md\n   ```\n", []),
        ("> Tip: read the sample\n> ```text @FIELDMAP.md\n", [[2, "FIELDMAP.md"]]),
        ("> Tip: read the sample\n> ```text @hidden.md\n> @inside.md\n> ```\n", []),
        (
            "> Tip: read the sample\n> ```text @route.md\n\nAfter @tail.md\n",
            [[2, "route.md"], [4, "tail.md"]],
        ),
        (
            "> Tip: read the sample\n> ```text @route.md\nAt @lazy.md\n",
            [[2, "route.md"], [3, "lazy.md"]],
        ),
        ("# Fixture\n\nq `\n-\t`v @route.md `\n", [[4, "route.md"]]),
        ("# Fixture\n\n- Trail note\n  <span>\n  ```\n\n  @route.md\n", [[7, "route.md"]]),
        ("Trail note\n<span>\n```\n\n@hidden.md\n", []),
        ("# Fixture\n\nv```\n```@route.md", [[4, "route.md"]]),
        ("# Fixture\r\n\r\nv```\r\n```@route.md", [[4, "route.md"]]),
        ("# Fixture\n\nv```\n```@hidden.md\n", []),
        ("```@hidden.md", []),
        ("> v```\n> ```@route.md\n", [[2, "route.md"]]),
        pytest.param(
            "Trail note\n===\t\n <!-- reminder\n\n@notes.md\n",
            [[5, "notes.md"]],
            id="setext-tab-keeps-legacy-paragraph",
        ),
        pytest.param(
            "Trail note\n=== \n <!-- reminder\n\n@notes.md\n",
            [],
            id="setext-space-ends-legacy-paragraph",
        ),
        pytest.param(
            "Trail note\n===\t\n<!-- reminder\n\n@notes.md\n",
            [],
            id="setext-tab-preserves-root-comment",
        ),
        pytest.param(
            "Trail `open\n===\t\n@notes.md `close\n",
            [[3, "notes.md"]],
            id="setext-tab-preserves-legacy-span-boundary",
        ),
        pytest.param(
            "Trail note\n===\t\n[link]:\n~~~\n@notes.md\n~~~\n",
            [[5, "notes.md"]],
            id="setext-tab-preserves-legacy-reference-destination",
        ),
        pytest.param(
            "Trail note\n===\t\n-\t`see @notes.md now`\n",
            [[3, "notes.md"]],
            id="setext-tab-preserves-legacy-fresh-list",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- @hidden.md --> after @visible.md\n",
            [[3, "visible.md"]],
            id="setext-tab-preserves-complete-comment",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- done --> Example: `see @tail.md now`\n",
            [[3, "tail.md"]],
            id="setext-tab-preserves-complete-comment-tail",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n @hidden.md\n -->\n@seen.md\n",
            [[5, "hidden.md"], [7, "seen.md"]],
            id="setext-tab-ends-comment-at-blank-before-closing-text",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- @hidden.md\n\n@notes.md\n",
            [[5, "notes.md"]],
            id="setext-tab-preserves-opener-masking-before-blank",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n @hidden.md\n\n@seen.md\n",
            [],
            id="setext-tab-preserves-comment-with-content-before-blank",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- reminder\n\n@notes.md\n\n~~~\n-->\n~~~\n",
            [[5, "notes.md"]],
            id="setext-tab-ignores-later-fenced-close-token",
        ),
        pytest.param(
            "> > Trail note\n> > ===\t\n> >  <!-- reminder\n> >\n> > @notes.md\n",
            [[5, "notes.md"]],
            id="setext-tab-ends-comment-at-blank-in-same-quote",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n@notes.md\n --> Example: `see @tail.md now`\n",
            [[5, "notes.md"], [6, "tail.md"]],
            id="setext-tab-preserves-closing-comment-literal-tail",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n~~~\n --> Example: `see @tail.md now`\n @post.md\n~~~\n",
            [[6, "tail.md"], [7, "post.md"]],
            id="setext-tab-preserves-legacy-state-after-comment",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\nIntro `see @hidden.md now\ncontinued`\n",
            [],
            id="setext-tab-preserves-multiline-code-span",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\nIntro <!-- see @hidden.md now\nstill --> after @tail.md\n",
            [[6, "tail.md"]],
            id="setext-tab-preserves-inline-comment-boundary",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n    @hidden.md\n",
            [],
            id="setext-tab-preserves-indented-code",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n@claude\n",
            [],
            id="setext-tab-still-excludes-exact-command-mentions",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n@docs/2026-notes.md\n",
            [[5, "docs/2026-notes.md"]],
            id="setext-tab-preserves-plain-relative-path",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n@/\n",
            [],
            id="setext-tab-excludes-sole-slash",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n@é.md\n",
            [],
            id="setext-tab-excludes-non-ascii-initial-target",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n@_notes_\n",
            [],
            id="setext-tab-excludes-emphasis-as-target",
        ),
        pytest.param(
            "Trail note\n===\t\n <!-- note\n\n@_file_.md\n",
            [],
            id="setext-tab-excludes-emphasis-before-extension",
        ),
    ],
)
def test_active_import_block_and_paragraph_ownership(
    text: str, expected: list[list[int | str]]
) -> None:
    """Preserve real lexical continuation and each physical candidate offset."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected


@pytest.mark.parametrize(
    ("text", "expected", "guard", "replacement"),
    [
        (
            "# Fixture\n\nv```\n```@route.md",
            [[4, "route.md"]],
            "fence_is_paragraph_text = not has_ending",
            "fence_is_paragraph_text = False",
        ),
        (
            "# Fixture\n\n- Trail note\n  <span>\n  ```\n\n  @route.md\n",
            [[7, "route.md"]],
            "paragraph_can_continue=continuing_paragraph and not direct_list_text",
            "paragraph_can_continue=continuing_paragraph",
        ),
    ],
)
def test_active_import_block_routing_guards_are_independently_causal(
    tmp_path: Path, text: str, expected: list[list[int | str]], guard: str, replacement: str
) -> None:
    """Restoring either old block classification suppresses its distinct control."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected
    source = CORE_PATH.read_text(encoding="utf-8")
    assert source.count(guard) == 1
    (tmp_path / CORE_PATH.name).write_text(source.replace(guard, replacement), encoding="utf-8")
    support = CORE_PATH.parent / "instruction_contract_support.py"
    shutil.copyfile(support, tmp_path / support.name)
    assert _legacy_import_pairs(text, tmp_path) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[route]:\n```\n@FIELDMAP.md\n```\n", [[3, "FIELDMAP.md"]]),
        ("[route detail]\n```\n@hidden.md\n```\n", []),
        ("Route note\n[route]:\n```\n@hidden.md\n```\n", []),
        ("[route]:\n```text\n@hidden.md\n```\n", []),
        ("# Fixture\n\nv```\n<!DOCTYPE html>```@route.md\n", [[4, "route.md"]]),
        ("# Fixture\n\nv```\n<!Q>```@route.md\n", [[4, "route.md"]]),
        ("# Fixture\n\nv```\nw @sidepath.md\n<meta>```", [[4, "sidepath.md"]]),
        ("# Fixture\n\nv```\nw @sidepath.md\n<META>```", []),
        ("# Fixture\n\nv```\n<div>```@hidden.md\n", []),
        ("# Fixture\n\nv```\n[route]: /map```@route.md\n", [[4, "route.md"]]),
        (
            "# Fixture\n\nTrail note\n<!DOCTYPE html>\n <!-- reminder\n\n@route.md\n\n-->\n",
            [[7, "route.md"]],
        ),
        ("Trail note\n<!DOCTYPE html>\n<!-- reminder\n\n@hidden.md\n\n-->\n", []),
        ("Trail note\n<?note?>\n <!-- reminder\n\n@notes.md\n", [[5, "notes.md"]]),
        ("Trail note\n<![CDATA[map]]>\n <!-- reminder\n\n@notes.md\n", [[5, "notes.md"]]),
        ("# Fixture\n\n> <span>\n  <!-- reminder\n\n@route.md\n\n-->\n", [[6, "route.md"]]),
        ("# Fixture\n\n> # Trail\n  <!-- reminder\n\n@route.md\n\n-->\n", [[6, "route.md"]]),
        ("> <span>\n<!-- reminder\n\n@hidden.md\n\n-->\n", []),
        ("> <span>\n\n  <!-- reminder\n\n@hidden.md\n\n-->\n", []),
        ("> ```\n>\n  <!-- reminder\n\n@hidden.md\n\n-->\n", []),
        ("> <span>\n  <!-- open\n@hidden.md\n\n@outside.md\n\n-->\n", [[5, "outside.md"]]),
        ("> # Heading\nordinary text\n  <!-- open\n\n@outside.md\n\n-->\n", [[5, "outside.md"]]),
        ("> # Heading\n  <!-- note -->@tail.md\n", [[2, "tail.md"]]),
        ("- > # Heading\n    <!-- open\n\n@outside.md\n\n-->\n", [[4, "outside.md"]]),
        (" > <span>\n  <!-- open\n> @inside.md\n> -->\n@outside.md\n", [[5, "outside.md"]]),
    ],
)
def test_active_import_html_and_reference_block_boundaries(
    text: str, expected: list[list[int | str]]
) -> None:
    """Use reached paragraph boundaries without losing source lines or spelling."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected


@pytest.mark.parametrize(
    ("text", "expected", "guard", "replacement"),
    [
        (
            "# Fixture\n\nv```\n<!DOCTYPE html>```@route.md\n",
            [[4, "route.md"]],
            "if paragraph_can_continue:\n        starts_block_tag =",
            "if False:\n        starts_block_tag =",
        ),
        (
            "# Fixture\n\n> # Trail\n  <!-- reminder\n\n@route.md\n\n-->\n",
            [[6, "route.md"]],
            "comment_owner = quote_owner if comment_in_lazy_quote else owner",
            "comment_owner = owner",
        ),
        (
            "[route]:\n```\n@FIELDMAP.md\n```\n",
            [[3, "FIELDMAP.md"]],
            "if next_offset is not None and claude_definition_takes_fence(",
            "if False and claude_definition_takes_fence(",
        ),
    ],
)
def test_active_import_html_and_reference_guards_are_independently_causal(
    tmp_path: Path, text: str, expected: list[list[int | str]], guard: str, replacement: str
) -> None:
    """Each restored old routing decision suppresses its own distinct finding."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected
    source = CORE_PATH.read_text(encoding="utf-8")
    assert source.count(guard) == 1
    (tmp_path / CORE_PATH.name).write_text(source.replace(guard, replacement), encoding="utf-8")
    support = CORE_PATH.parent / "instruction_contract_support.py"
    shutil.copyfile(support, tmp_path / support.name)
    assert _legacy_import_pairs(text, tmp_path) == []


def _legacy_import_pairs(text: str, scripts: Path) -> list[list[int | str]]:
    """Invoke the scanner and preserve ordered source pairs, including Unicode controls."""
    program = r"""
import json
import sys
sys.path.insert(0, sys.argv[1])
from instruction_contract_core import legacy_claude_imports

text = sys.argv[2]
results = legacy_claude_imports("CLAUDE.md", text)
print(json.dumps([[result.line, result.target] for result in results]))
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(scripts), text],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    pairs: list[list[int | str]] = json.loads(result.stdout)
    return pairs


def _combined_import_pairs(text: str, monkeypatch: Any) -> list[list[int | str]]:
    """Record complete findings from the natural combined path, without fallback."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    warnings: list[str] = []
    results = core.active_claude_imports("CLAUDE.md", text, on_limit=warnings.append)
    assert warnings == []
    return [[result.line, result.target] for result in results]


@pytest.mark.parametrize(
    ("source", "matches"),
    [
        ("<https://example.com/field>", True),
        ("<https://example.com/field\u00a0notes>", False),
        ("<https://example.com/field\u0085notes>", True),
        ("<trail^notes@example.com>", False),
        ("<trail@studio>", False),
        ("<trail@studio.example>", True),
    ],
)
def test_claude_loader_angle_autolink_uses_marked_boundaries(
    monkeypatch: Any, source: str, matches: bool
) -> None:
    """Keep the selected Marked autolink rules distinct from the legacy reader."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    assert bool(core.CLAUDE_LOADER_ANGLE_AUTOLINK.fullmatch(source)) is matches


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("# Fixture\n\n- trail\nfield note\n\n  <!--\n@route.md\n", ((7, "route.md"),)),
        ("# Fixture\n\n- \n <!-- reminder\n\nRead @FIELDMAP.md now.", ((6, "FIELDMAP.md"),)),
        ("# Fixture\n\n-\t>@FIELDMAP.md", ((3, "FIELDMAP.md"),)),
        ("# Fixture\n\n- trail\n> ```\n> @route.md\n", ((5, "route.md"),)),
        ("![ @image.md ](view.png)", ()),
        ("- ![ @image.md ](view.png)", ((1, "image.md"),)),
        ("Text `read @hidden.md now`", ()),
        ("```\n@hidden.md\n```\n@visible.md", ((4, "visible.md"),)),
        ("> ```\n@outside.md\n", ((2, "outside.md"),)),
        ("> Visit @first.md now\n<DIV>\nVisit @hidden.md next", ((1, "first.md"),)),
        ("> Visit @first.md now\n<span>\nVisit @hidden.md next", ((1, "first.md"),)),
        ("> `open\nsee @hidden.md now`\n", ()),
        ("<div>\n  @hidden.md\n</div>\n", ()),
        ("<b>@visible.md</b>", ((1, "visible.md"),)),
        ("<!--\nreminder\n--> @visible.md", ((3, "visible.md"),)),
        ("<!-- note -->@visible.md <!-- @hidden.md -->", ((1, "visible.md"),)),
        ("<!-- note -->former<!-- separator -->@joined.md", ()),
        ("<!--\n@hidden.md\n", ()),
        ("[read @label.md now](example.md)", ((1, "label.md"),)),
        ("![read @image.md now][one]\n\n[one]: view.png", ()),
        ("[read @label.md now][one]\n\n[one]: view.md", ((1, "label.md"),)),
        ("[trail][orchard path]@next.md\n\n[orchard\npath]: trail.txt\n", ((1, "next.md"),)),
        ("![read @hidden.md now][orchard path]\n\n[orchard\npath]: trail.txt\n", ()),
        ('[trail]: guide.md\n  "title @hidden.md here\n  and more"\n', ()),
        ('[trail]: guide.md\n  "unfinished title @visible.md here\n', ((2, "visible.md"),)),
        ("[trail][a\u00a0b]@next.md\n\n[a b]: guide.txt\n", ((1, "next.md"),)),
        ("[trail][a\u0085b]@next.md\n\n[a\u0085b]: guide.txt\n", ((1, "next.md"),)),
        ("[trail][a\u0085b]@next.md\n\n[a b]: guide.txt\n", ()),
        ('A <tag\u00a0name="x">@next.md', ((1, "next.md"),)),
        ("[label @first.md then @second.md ](target.md)", ((1, "first.md"), (1, "second.md"))),
        ("@first.md now\n@second.md later", ((1, "first.md"), (2, "second.md"))),
        ("@second.md now\n@first.md later", ((1, "second.md"), (2, "first.md"))),
        ("**Trail**@route.md then *see @other.md*", ((1, "route.md"), (1, "other.md"))),
        (
            "\ufeff---\r\n@hidden.md\r\n---\r\n@first.md\r@second.md\r\n",
            ((4, "first.md"), (4, "second.md")),
        ),
        ("@claude argument @codex review @claude-policy.md", ((1, "claude-policy.md"),)),
        ("@first.md#part @first.md#chapter\n@first.md", ((1, "first.md"), (2, "first.md"))),
        ("```\n@same.md\n```\n\n@same.md\n\n@same.md\n", ((5, "same.md"), (7, "same.md"))),
        (
            "@a\\ field.md\n\n@unreadable.md`\n\n@route.md#part`",
            ((1, "a field.md"), (5, "route.md")),
        ),
    ],
)
def test_claude_port_import_targets(
    monkeypatch: Any, text: str, expected: tuple[tuple[int, str], ...]
) -> None:
    """Catch lexical and physical-coordinate differences independently of the legacy scanner."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    assert core.claude_port_imports(text) == expected


@pytest.mark.parametrize(
    ("limit", "body", "expected"),
    [
        (None, "Read @orchard.md now.", ((3, "orchard.md"),)),
        ("Claude Markdown work limit exceeded.", "Read @orchard.md now.", ((3, "orchard.md"),)),
        ("Claude Markdown recursion limit exceeded.", "Write to staff@example.com.", ()),
    ],
)
def test_claude_port_limit_warning_preserves_validation_result(
    anchor_validator: Any,
    monkeypatch: Any,
    capsys: Any,
    tmp_path: Path,
    limit: str | None,
    body: str,
    expected: tuple[tuple[int, str], ...],
) -> None:
    """Expose exhausted scans through the report and preserve the import finding set."""
    core = anchor_validator
    _initialize_git_repository(tmp_path)
    _write_text(tmp_path, "CLAUDE.md", f"# Fixture\n\n{body}\n")

    if limit is not None:

        def exhaust(text: str, **kwargs: Any) -> None:
            raise core.ClaudeMarkdownLimit(limit)

        monkeypatch.setattr(core, "claude_port_imports", exhaust)

    report = core.validate_contracts(
        mode="upstream-template",
        repo_root=tmp_path,
        contracts=(core.InstructionContract("CLAUDE.md", (), ("# Fixture",), ()),),
    )
    assert tuple((item.line, item.target) for item in report.active_claude_imports) == expected
    assert report.has_failures == bool(expected)
    warning = f"'CLAUDE.md': {limit} Used the conservative Claude import scan."
    assert report.warnings == ((warning,) if limit else ())
    core.print_report(report)
    output = capsys.readouterr().out
    assert ("WARNING: " in output) == (limit is not None)
    if limit is not None:
        assert f"WARNING: {warning}" in output


def test_claude_loaded_removal_preserves_import_limit_warning(
    anchor_validator: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """An import fallback advisory is independent of the loader-removal warning."""
    core = anchor_validator
    _initialize_git_repository(tmp_path)
    source = "\ufeff---\r\nkey: note\r\n---\r\n\r\n# Fixture\r\n"
    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    raw_scan = core.active_claude_imports

    def observe(path: str, raw: str, *, on_limit: Any) -> Any:
        assert raw == source
        on_limit("Fixture import limit.")
        return raw_scan(path, raw)

    monkeypatch.setattr(core, "active_claude_imports", observe)
    report = core.validate_contracts(
        mode="upstream-template",
        repo_root=tmp_path,
        contracts=(core.InstructionContract("CLAUDE.md", (), ("# Fixture",), ()),),
        warnings=("Upstream advisory.",),
    )
    assert not report.has_failures
    assert report.warnings == (
        "Upstream advisory.",
        "'CLAUDE.md': Fixture import limit. Used the conservative Claude import scan.",
        "Claude frontmatter was removed from 'CLAUDE.md'.",
    )


def test_claude_port_depth_limit_and_wrapper_fallback(monkeypatch: Any) -> None:
    """Check the named error and keep the separately reached conservative source scan."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    assert core.claude_port_imports("> " * 64 + "@visible.md") == ((1, "visible.md"),)
    source = "> " * 100 + "no candidate\n\n```\n@fallback.md @claude review\n```\n"
    with pytest.raises(core.ClaudeMarkdownLimit, match="recursion limit"):
        core.claude_port_imports(source)
    warnings: list[str] = []
    assert core.claude_port_imports_or_fallback(source, on_limit=warnings.append) == (
        (4, "fallback.md"),
    )
    assert warnings == ["Claude Markdown recursion limit exceeded."]


def test_claude_port_weighted_work_limit_and_in_budget_long_item(monkeypatch: Any) -> None:
    """Charge jointly scanned label suffixes before calling the inline link parser."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    source = "[part](" * 2_500 + " @weighted.md"
    with pytest.raises(core.ClaudeMarkdownLimit, match="work limit"):
        core.claude_port_imports(source)
    warnings: list[str] = []
    assert core.claude_port_imports_or_fallback(source, on_limit=warnings.append) == (
        (1, "weighted.md"),
    )
    assert warnings == ["Claude Markdown work limit exceeded."]
    plain_item = "- " + "x" * 65_536 + " @in-budget.md"
    assert core.claude_port_imports(plain_item) == ((1, "in-budget.md"),)


def test_claude_port_depth_limit_counts_emphasis_and_quote_together(monkeypatch: Any) -> None:
    """Use a single nesting allowance across block containers and inline tokens."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    assert core.claude_port_imports("*" * 128 + "@deep.md" + "*" * 128) == ((1, "deep.md"),)
    with pytest.raises(core.ClaudeMarkdownLimit, match="recursion limit"):
        core.claude_port_imports("*" * 132 + "@deep.md" + "*" * 132)
    with pytest.raises(core.ClaudeMarkdownLimit, match="recursion limit"):
        core.claude_port_imports("> " * 64 + "**@deep.md**")


def test_claude_import_union_uses_original_lf_coordinates(monkeypatch: Any) -> None:
    """Keep the legacy fragment spelling on the actual LF-delimited source line."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    text = "First\rRead @next.md#part today.\n"
    assert core.claude_port_imports(text) == ((1, "next.md"),)
    assert [
        (entry.line, entry.target) for entry in core.active_claude_imports("CLAUDE.md", text)
    ] == [(1, "next.md#part")]


@pytest.mark.parametrize("mode", ["upstream-template", "downstream"])
def test_claude_port_adds_only_previously_unreported_lines(tmp_path: Path, mode: str) -> None:
    """Reach the combined scanner and keep original spelling on an already reported line."""
    _write_claude_import_fixture(
        tmp_path, "# Fixture\n\n@legacy.md#fragment\n\n- trail\n> ```\n> @route.md\n"
    )
    _write_yaml(tmp_path, ".template-sync/marker.yml", _marker(["agent-instructions"]))
    result = _run_validator(tmp_path, "--mode", mode)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "  - CLAUDE.md:3: @legacy.md#fragment\n  - CLAUDE.md:7: @route.md\n" in result.stdout
    assert _section_entries(result.stdout, "Active Claude imports") == {
        "CLAUDE.md:3: @legacy.md#fragment",
        "CLAUDE.md:7: @route.md",
    }


def test_claude_port_preserves_corrected_legacy_image_and_fallback(
    monkeypatch: Any,
) -> None:
    """Keep raw legacy image findings and add a fenced fallback finding on its own row."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    core = importlib.import_module("instruction_contract_core")
    for image, target in (
        ("![@route.md](view.png)", "route.md"),
        ("![ @image.md ](view.png)", "image.md"),
    ):
        assert core.claude_port_imports(image) == ()
        assert _combined_import_pairs(image, monkeypatch) == [[1, target]]
    source = "> " * 100 + "tree\n\n```\n@fallback.md\n```\n\n@legacy.md#fragment\n"
    assert [
        (entry.line, entry.target) for entry in core.active_claude_imports("CLAUDE.md", source)
    ] == [
        (4, "fallback.md"),
        (7, "legacy.md#fragment"),
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("\ufeff@route.md\n\n# Fixture\n", [[1, "route.md"]]),
        ("\\*@route.md\n\n# Fixture\n", [[1, "route.md"]]),
        ("\\(@route.md\n\n# Fixture\n", [[1, "route.md"]]),
        ("\\\\@route.md\n\n# Fixture\n", [[1, "route.md"]]),
        ("\\@orchard.md\n\n# Fixture\n", []),
        ("\\\\\\@orchard.md\n\n# Fixture\n", []),
        ("(@orchard.md)\n\n# Fixture\n", []),
        ("staff@example.com\n\n# Fixture\n", []),
        ("@claude start review loop\n\n# Fixture\n", []),
        ("at-codex review\n\n# Fixture\n", []),
        ("`@orchard.md`\n\n# Fixture\n", []),
        ("See @GUIDEA.md now.\n\n# Fixture\n", [[1, "GUIDEA.md"]]),
        ("<@orchard.md>\n\n# Fixture\n", []),
        ("<@U24680>\n\n# Fixture\n", []),
        ("@FIELDMAP.md<br>\n\n# Fixture\n", [[1, "FIELDMAP.md"]]),
        ("<b>@route.md</b>\n\n# Fixture\n", [[1, "route.md"]]),
        ("# Fixture\n\neditor@example.com\n", []),
        ("# Fixture\n\n<editor@example.com>\n", []),
        ("# Fixture\n\n<@U24680>\n", []),
        ("# Fixture\n\n<@orchard.md>\n", []),
        ("# Fixture\n\n(@trail.md)\n", []),
        ("# Fixture\n\n`@trail.md`\n", []),
        ("# Fixture\n\n<!-- note `see @orchard.md` -->\n", []),
        ("# Fixture\n\n<@trail.md>\n", []),
        ("# Fixture\n\npat@example.com\n", []),
        ("# Fixture\n\n@claude start review loop\n", []),
        ("# Fixture\n\n@codex review\n", []),
        ("# Fixture\n\nSee @GUIDEA.md now.\n", [[3, "GUIDEA.md"]]),
        ("# Fixture\n\nSee @FIELDMAP.md<!-- reminder -->\n", [[3, "FIELDMAP.md"]]),
        ("# Fixture\n\nTrail <!-- reminder -->@FIELDMAP.md\n", [[3, "FIELDMAP.md"]]),
        ("# Fixture\n\n<pat@example.com>@manual/route.md\n", [[3, "manual/route.md"]]),
        ("# Fixture\n\nTrail <!-- reminder\ncontinues -->@route.md\n", [[4, "route.md"]]),
        ("# Fixture\n\nTrail <?php sample ?>@route.md\n", [[3, "route.md"]]),
        ('# Fixture\n\nTrail <a\nhref="map.md">@route.md\n', [[4, "route.md"]]),
        ('# Fixture\n\nTrail <a\n\nhref="map.md">@route.md\n', []),
        ("# Fixture\n\nSee @route.md<pat@example.com>\n", [[3, "route.md"]]),
        ("# Fixture\n\n<7pat@example.com>@route.md\n", [[3, "route.md"]]),
        ("# Fixture\n\nTrail <!-->@route.md\n", [[3, "route.md"]]),
        ("# Fixture\n\nTrail <!DOCTYPE html>@route.md\n", [[3, "route.md"]]),
        ("# Fixture\n\nTrail <![CDATA[map]]>@route.md\n", [[3, "route.md"]]),
        ("# Fixture\n\nUse `<b>@behind.md</b>` before @visible.md\n", [[3, "visible.md"]]),
        ("# Fixture\n\nSee @claude\u0085route.md now\n", [[3, "claude\u0085route.md"]]),
        ("@claude\u00a0start review loop\n@codex review\n", []),
        ("@claude-policy.md @codex.md\n", [[1, "claude-policy.md"], [1, "codex.md"]]),
        ("", []),
    ],
)
def test_active_import_native_target_boundaries(
    text: str, expected: list[list[int | str]], monkeypatch: Any
) -> None:
    """Keep source spelling and require an actual boundary before an at sign."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected
    assert _combined_import_pairs(text, monkeypatch) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("- [@FIELDMAP.md](FIELDMAP.md)\n\n# Fixture\n", [[1, "FIELDMAP.md"]]),
        ("[trail](index.md)@route.md\n\n# Fixture\n", [[1, "route.md"]]),
        ("![@route.md](view.png)\n\n# Fixture\n", [[1, "route.md"]]),
        (
            '[@label.md](<dest/path> "read @hidden.md here")@tail.md\n',
            [[1, "label.md"], [1, "tail.md"]],
        ),
        ("@first.md![caption](view.png)@second.md\n", [[1, "first.md"], [1, "second.md"]]),
        ("[@label.md]()@tail.md\n", [[1, "label.md"], [1, "tail.md"]]),
        ("[@label.md\n and details](\n  view.png)@tail.md\n", [[1, "label.md"], [3, "tail.md"]]),
        ("[@literal.md](missing\n", []),
        ("[@literal.md]\n\n(view.png)@literal.md\n", []),
        ("Read " + "\x60[@hidden.md](leaf.md)\x60 @live.md\n", [[1, "live.md"]]),
    ],
)
def test_active_import_direct_link_boundaries(
    text: str, expected: list[list[int | str]], monkeypatch: Any
) -> None:
    """Use complete link syntax as source boundaries and scan literal legacy labels."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected
    assert _combined_import_pairs(text, monkeypatch) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Read **@FIELDMAP.md** first.\n\n# Fixture\n", [[1, "FIELDMAP.md"]]),
        ("_@manual/field.md_\n\n# Fixture\n", [[1, "manual/field.md"]]),
        ("**Trail**@route.md\n\n# Fixture\n", [[1, "route.md"]]),
        ("**Trail\nand map**@route.md\n", [[2, "route.md"]]),
        ("**Trail\n\nand map**@route.md\n", []),
        ("*Trail@route.md\n", []),
        ("a_@route.md_b\n", []),
        ("\\*@route.md\n", [[1, "route.md"]]),
        ("[*@label.md*](index.md)\n", [[1, "label.md"]]),
        ("*[Trail](index.md)*@tail.md\n", [[1, "tail.md"]]),
        ("[*Trail](index.md) end*@route.md\n", []),
        ("*Trail***@route.md\n", []),
        ("Read _@guide_v2.md_\n", [[1, "guide_v2.md"]]),
        ("See @docs/__init__.py", [[1, "docs/__init__.py"]]),
        ("See @docs/_drafts_/plan.md", [[1, "docs/_drafts_/plan.md"]]),
        ("See @docs/a*b*c.md", [[1, "docs/a*b*c.md"]]),
        ("See @docs/*notes*/file.md", [[1, "docs/*notes*/file.md"]]),
        ("Read **@docs/*notes*/_drafts_/plan.md**.", [[1, "docs/*notes*/_drafts_/plan.md"]]),
        ("_@docs/__init__.*bak*_", [[1, "docs/__init__.*bak*"]]),
        ("See @__init__.py", [[1, "__init__.py"]]),
        ("Read **@docs/__init__.py**.", [[1, "docs/__init__.py"]]),
        ("_@docs/_drafts_/plan.md_", [[1, "docs/_drafts_/plan.md"]]),
        ("[trail @docs/_drafts_/plan.md](index.md)", [[1, "docs/_drafts_/plan.md"]]),
        ("[@title](index.md)_@docs/__init__.py_", [[1, "title"], [1, "docs/__init__.py"]]),
        ("`@hidden.md`_@notes.md_", [[1, "notes.md"]]),
        ("**@first.md**_@notes.md_", [[1, "first.md"], [1, "notes.md"]]),
        ("Read @route.md*\n", [[1, "route.md*"]]),
        ("*\x60Trail guide\x60*@route.md\n", [[1, "route.md"]]),
        ("*<b>Trail</b>*@route.md\n", [[1, "route.md"]]),
        ("*Trail <b title='*'>@route.md\n", [[1, "route.md"]]),
        ("*Trail\x60*\x60@route.md\n", [[1, "route.md"]]),
        ("Use \x60**@hidden.md**\x60 and @live.md\n", [[1, "live.md"]]),
    ],
)
def test_active_import_emphasis_boundaries(
    text: str, expected: list[list[int | str]], monkeypatch: Any
) -> None:
    """Recognize paired markers without rewriting literal filename characters."""
    assert _legacy_import_pairs(text, CORE_PATH.parent) == expected
    assert _combined_import_pairs(text, monkeypatch) == expected


@pytest.mark.parametrize("separator", ["\u001c", "\u001d", "\u001e", "\u001f", "\u0085"])
def test_claude_legacy_only_space_preserves_target_spelling(
    anchor_validator: Any, separator: str
) -> None:
    """Preserve Python's prior ordinary boundaries and the loader's command-lookalike target."""
    text = f"{separator}@route.md{separator}@next.md\nSee @codex{separator}route.md now\n"
    command = (2, f"codex{separator}route.md")
    legacy = ((1, "route.md"), (1, "next.md"), command)
    core = anchor_validator
    assert (
        tuple((item.line, item.target) for item in core.legacy_claude_imports("CLAUDE.md", text))
        == legacy
    )
    assert core.claude_port_imports(text) == (command,)
    assert (
        tuple((item.line, item.target) for item in core.active_claude_imports("CLAUDE.md", text))
        == legacy
    )


def test_claude_target_spelling_and_independent_port_addition(anchor_validator: Any) -> None:
    """A loader-only reference boundary adds a row after the legacy filename wins its own row."""
    text = "See @docs/__init__.py\n\n[trail][ref]@extra.md\n\n[ref]: guide.md\n"
    core = anchor_validator
    legacy = tuple(
        (item.line, item.target) for item in core.legacy_claude_imports("CLAUDE.md", text)
    )
    assert legacy == ((1, "docs/__init__.py"),)
    assert core.claude_port_imports(text) == ((1, "docs/"), (3, "extra.md"))
    combined = tuple(
        (item.line, item.target) for item in core.active_claude_imports("CLAUDE.md", text)
    )
    assert combined == ((1, "docs/__init__.py"), (3, "extra.md"))


def test_claude_command_lookalike_consumes_one_whitespace_run(anchor_validator: Any) -> None:
    """Keep a command lookalike once and preserve an ordinary legacy target at its boundary."""
    text = "@claude\u0085@codex\u001c@route.md"
    targets = anchor_validator.legacy_claude_imports("CLAUDE.md", text)
    assert tuple((item.line, item.target) for item in targets) == (
        (1, "claude\u0085@codex\u001c@route.md"),
        (1, "route.md"),
    )


@pytest.mark.parametrize("suffix", ["", "."])
def test_claude_raw_item_closing_code_delimiter(anchor_validator: Any, suffix: str) -> None:
    """Keep the legacy code span hidden and preserve the loader's raw punctuation spelling."""
    text = f"100. Opening notes `first\n     @notes.md`{suffix}\n"
    loaded = ((2, "notes.md`."),) if suffix else ()
    core = anchor_validator
    assert core.legacy_claude_imports("CLAUDE.md", text) == ()
    assert core.claude_port_imports(text) == loaded
    assert (
        tuple((item.line, item.target) for item in core.active_claude_imports("CLAUDE.md", text))
        == loaded
    )


@pytest.mark.parametrize(
    ("text", "legacy", "port"),
    [
        (
            "<details>\n<summary>Usage</summary>\nRun `npm i @types/node` first.\n</details>\n",
            (),
            (),
        ),
        ("<div>\nRun `open\n@hidden.md here` @outside.md\n</div>\n", ((3, "outside.md"),), ()),
        ("<div>\nRun `one <!-- ok --> @hidden.md literal` first.\n</div>\n", (), ()),
        (
            "<div>\nRun `open <!-- ok -->\n @hidden.md closes` @outside.md\n</div>\n",
            ((3, "outside.md"),),
            (),
        ),
        ("<div>\nUnmatched `code @seen.md now\n\nclose`\n", ((2, "seen.md"),), ()),
        ("<div>\nRun `open\n<!-- @hidden.md\n--> `see @tail.md now`\n\n", ((4, "tail.md"),), ()),
        (
            (
                "<div>\nRun `read @masked.md here`; see @src/_compat.py and prose_. "
                "<!-- done --> `read @tail.md next`\n</div>\n"
            ),
            ((2, "src/_compat.py"),),
            (),
        ),
        ("See @src/_compat.py and avoid type_.", ((1, "src/_compat.py"),), ((1, "src/"),)),
        ("See @_internal/notes.md and type_.", ((1, "_internal/notes.md"),), ()),
        ("See @src/*compat.py and avoid type*.", ((1, "src/*compat.py"),), ((1, "src/"),)),
        ("See _read @docs/foo_.md now", ((1, "docs/foo_.md"),), ((1, "docs/foo"),)),
        ("See _read @docs/foo_/bar.md now", ((1, "docs/foo_/bar.md"),), ((1, "docs/foo"),)),
        (
            "See @src/_compat.py and @doc/x_.",
            ((1, "src/_compat.py"), (1, "doc/x_.")),
            ((1, "src/"), (1, "doc/x")),
        ),
        ("Read *see @file.md* now", ((1, "file.md*"),), ((1, "file.md"),)),
        ("Read **@file.md**.", ((1, "file.md"),), ((1, "file.md"),)),
        ("See _@docs/foo_.", ((1, "docs/foo"),), ((1, "docs/foo"),)),
        ("_see @docs/foo_ now\n", ((1, "docs/foo_"),), ((1, "docs/foo"),)),
        ("*see @docs/foo*", ((1, "docs/foo*"),), ((1, "docs/foo"),)),
        ("__see @docs/foo__\n\nnext", ((1, "docs/foo__"),), ((1, "docs/foo"),)),
        ("**see @docs/foo**\t", ((1, "docs/foo**"),), ((1, "docs/foo"),)),
        ("> _see @docs/foo_", ((1, "docs/foo_"),), ((1, "docs/foo"),)),
        ("- _see @docs/foo_", ((1, "docs/foo_"),), ((1, "docs/foo_"), (1, "docs/foo"))),
        ("\ufeff_see @docs/foo_", ((1, "docs/foo_"),), ((1, "docs/foo"),)),
        ("\ufeff_@manual/field.md_", ((1, "manual/field.md"),), ((1, "manual/field.md"),)),
        ("_see\n@docs/foo_ now", ((2, "docs/foo_"),), ((2, "docs/foo"),)),
        ("_see\n\ufeff@docs/foo_ now", ((2, "docs/foo"),), ((2, "docs/foo"),)),
        ("_see \u0085@docs/foo_ now", ((1, "docs/foo_"),), ()),
        (r"_see \@docs/foo_", (), ()),
        (
            "See _read @docs/foo_@other.md now",
            ((1, "docs/foo_@other.md"),),
            ((1, "docs/foo"), (1, "other.md")),
        ),
    ],
)
def test_claude_legacy_code_and_filename_boundaries(
    anchor_validator: Any,
    text: str,
    legacy: tuple[tuple[int, str], ...],
    port: tuple[tuple[int, str], ...],
) -> None:
    """Keep code spans, literal comment tails, and filename punctuation on their own reader paths."""
    core = anchor_validator
    assert (
        tuple((i.line, i.target) for i in core.legacy_claude_imports("CLAUDE.md", text)) == legacy
    )
    assert core.claude_port_imports(text) == port
    assert (
        tuple((i.line, i.target) for i in core.active_claude_imports("CLAUDE.md", text)) == legacy
    )


@pytest.mark.parametrize(
    ("boundary", "legacy_target"),
    [
        (" `code`", "docs/foo_"),
        (" ``code``", "docs/foo_"),
        (" <b>", "docs/foo"),
        (" <!-- x -->", "docs/foo"),
        (" [z](x.md)", "docs/foo"),
        (" **word**", "docs/foo"),
        (r" \*", "docs/foo"),
        (r" \(", "docs/foo"),
        ("\ufeff", "docs/foo"),
    ],
)
def test_claude_target_spelling_after_inline_boundary(
    anchor_validator: Any, boundary: str, legacy_target: str
) -> None:
    """Keep the legacy spelling after masked code and expose targets after other inline tokens."""
    text = f"_see{boundary}@docs/foo_ now @visible.md"
    expected = ((1, legacy_target), (1, "visible.md"))
    core = anchor_validator
    assert (
        tuple((i.line, i.target) for i in core.legacy_claude_imports("CLAUDE.md", text)) == expected
    )
    assert core.claude_port_imports(text) == ((1, "docs/foo"), (1, "visible.md"))
    assert (
        tuple((i.line, i.target) for i in core.active_claude_imports("CLAUDE.md", text)) == expected
    )


@pytest.mark.parametrize(
    ("text", "legacy"),
    [
        ("Run <!-- note --> `npm i @types/node` first.", ()),
        ("<div>\nRun <!-- note --> `npm i @types/node` first.\n</div>", ()),
        ("<details>\nWrap with `<!-- begin -->`, then run `npm i @types/node`.\n</details>", ()),
        ("<div>\nRun `open\n<!-- note -->`, then `npm i @hidden.md`\n</div>", ()),
        ("<div>\nRun ``open\n<!-- note -->``, then ``npm i @hidden.md``\n</div>", ()),
        ("<div>\n    <!-- indented --> `read @hidden.md now`\n</div>", ()),
        ("<div>\n   <!-- block --> `read @tail.md now`\n</div>", ((2, "tail.md"),)),
        (
            "<div>\nRun <!-- open\n --> `read @hidden.md now` @after.md\n</div>",
            ((3, "after.md"),),
        ),
        (
            "<div>\n  <!-- open\n --> `read @tail.md now` @after.md\n</div>",
            ((3, "tail.md"), (3, "after.md")),
        ),
        (
            "> - <div>\n>   Inline <!-- open\n>   --> `read @hidden.md now` @after.md\n>   </div>",
            ((3, "after.md"),),
        ),
        (
            "> - <div>\n>    <!-- open\n>   --> `read @tail.md now` @after.md\n>   </div>",
            ((3, "tail.md"), (3, "after.md")),
        ),
    ],
)
def test_claude_raw_html_comment_tail_ownership(
    anchor_validator: Any, text: str, legacy: tuple[tuple[int, str], ...]
) -> None:
    """A block comment owns its literal tail in the container where its opener appeared."""
    core = anchor_validator
    assert (
        tuple((i.line, i.target) for i in core.legacy_claude_imports("CLAUDE.md", text)) == legacy
    )
    assert core.claude_port_imports(text) == ()
    assert (
        tuple((i.line, i.target) for i in core.active_claude_imports("CLAUDE.md", text)) == legacy
    )


@pytest.mark.parametrize(
    "suffix", ["+copy.md", "~backup.md", "%20copy.md", "..hidden", r"\#literal.md", "#frag"]
)
def test_claude_target_keeps_interior_marker_before_punctuation(
    anchor_validator: Any, suffix: str
) -> None:
    """Preserve the full visible legacy token after a closer that pairs with prose."""
    text = f"See _read @docs/foo_{suffix} now"
    expected = [(1, "docs/foo_" + suffix)]
    core = anchor_validator
    assert [(i.line, i.target) for i in core.legacy_claude_imports("CLAUDE.md", text)] == expected
    assert core.claude_port_imports(text) == ((1, "docs/foo"),)
    assert [(i.line, i.target) for i in core.active_claude_imports("CLAUDE.md", text)] == expected


def test_active_import_emphasis_mask_is_independently_causal(tmp_path: Path) -> None:
    """The legacy target boundary requires the matched emphasis positions."""
    text = "# Fixture\n\n**Trail**@route.md\n"
    assert _legacy_import_pairs(text, CORE_PATH.parent) == [[3, "route.md"]]
    source = CORE_PATH.read_text(encoding="utf-8")
    guard = 'if "*" in text or "_" in text:'
    assert source.count(guard) == 1
    (tmp_path / CORE_PATH.name).write_text(source.replace(guard, "if False:"), encoding="utf-8")
    support = CORE_PATH.parent / "instruction_contract_support.py"
    shutil.copyfile(support, tmp_path / support.name)
    assert _legacy_import_pairs(text, tmp_path) == []


@pytest.mark.parametrize(
    ("body", "target", "guard"),
    [
        ("See @FIELDMAP.md#trails<", "FIELDMAP.md#trails", "end"),
        ("See @./FIELDMAP.md#< for the route", "./FIELDMAP.md#", "end"),
        ("See @claude\u0085route.md now", "claude\u0085route.md", "command"),
        ("<b>@route.md</b>", "route.md", "html"),
    ],
)
def test_active_import_target_boundary_guards_are_independently_causal(
    tmp_path: Path, body: str, target: str, guard: str
) -> None:
    """Restoring either old boundary test loses just the finding in its own fixture."""
    text = "# Fixture\n\n" + body + "\n"
    assert text.split("\n")[2] == body
    assert _legacy_import_pairs(text, CORE_PATH.parent) == [[3, target]]
    assert _legacy_import_pairs(text.replace("@", "!"), CORE_PATH.parent) == []
    if guard == "end":
        original = 'if visible.startswith(">", end):'
        replacement = "if end < len(visible) and CLAUDE_IMPORT_SPACE.match(visible, end) is None:"
    elif guard == "command":
        original = 'CLAUDE_EXACT_COMMAND = re.compile(rf"(?:claude|codex)(?=$|[{CLAUDE_ECMASCRIPT_SPACE}])")'
        replacement = 'CLAUDE_EXACT_COMMAND = re.compile(r"(?:claude|codex)(?=$|\\s)")'
    else:
        original = "include_html=True,"
        replacement = "include_html=False,"
    source = CORE_PATH.read_text(encoding="utf-8")
    assert source.count(original) == 1
    (tmp_path / CORE_PATH.name).write_text(source.replace(original, replacement), encoding="utf-8")
    support = CORE_PATH.parent / "instruction_contract_support.py"
    shutil.copyfile(support, tmp_path / support.name)
    assert _legacy_import_pairs(text, tmp_path) == []


@pytest.mark.parametrize(
    ("comment", "line"),
    [("<!-- reminder -->", 3), ("<!--\nreminder\n-->", 5)],
)
def test_active_import_comment_tails_reject_restored_span_masking(
    tmp_path: Path, comment: str, line: int
) -> None:
    """A complete comment's visible tail has its own legacy reading in the public CLI."""
    fixture = tmp_path / "fixture"
    _write_common_contract_repo(fixture, _contracts(required_headings=["# Fixture"]))
    text = "# Fixture\n\n" + comment + " Example: `see @FIELDMAP.md now`\n"
    assert text.split("\n")[line - 1].endswith(" Example: `see @FIELDMAP.md now`")
    _write_text(fixture, "CLAUDE.md", text)
    report_row = f"CLAUDE.md:{line}: @FIELDMAP.md"
    mutant = _copy_validator_sources(tmp_path / "mutant", legacy_imports_only=True)
    result = _run_validator(fixture, "--mode", "upstream-template", script=mutant)
    assert result.returncode == 1, result.stdout + result.stderr
    assert report_row in result.stdout
    authoring_row = "CLAUDE.md:3:1: raw-html:"
    assert authoring_row in result.stdout

    companion = text.replace("@FIELDMAP.md", "!FIELDMAP.md", 1)
    _write_text(fixture, "CLAUDE.md", companion)
    unmarked = _run_validator(fixture, "--mode", "upstream-template", script=mutant)
    assert unmarked.returncode == 1, unmarked.stdout + unmarked.stderr
    assert authoring_row in unmarked.stdout
    assert report_row not in unmarked.stdout
    _write_text(fixture, "CLAUDE.md", text)

    original = "return ClaudeImportLine(source=visible, visible=visible, literal=True)"
    replacement = "return ClaudeImportLine(source=visible, visible=visible, literal=False)"
    source = mutant.read_text(encoding="utf-8")
    assert source.count(original) == 1
    mutant.write_text(source.replace(original, replacement), encoding="utf-8")
    changed = subprocess.run(
        [sys.executable, str(mutant), "--repo-root", str(fixture), "--mode", "upstream-template"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert changed.returncode == 1, changed.stdout + changed.stderr
    assert authoring_row in changed.stdout
    assert report_row not in changed.stdout


def _write_claude_loaded_scope(root: Path, text: str) -> None:
    """Create a valid catalog that reaches separate heading, phrase, and section checks."""
    contracts = _contracts(
        required_headings=["# Fixture"], required_phrases=["Keep the selected rule."]
    )
    contracts["instruction_contracts"][0]["required_sections"] = [
        {
            "heading": "## Review decisions",
            "next_heading": "## Examples",
            "required_paragraphs": ["Agents MUST reject stale results."],
        }
    ]
    _write_common_contract_repo(root, contracts)
    _write_yaml(root, ".template-sync/marker.yml", _marker(["agent-instructions"]))
    (root / "CLAUDE.md").write_bytes(text.encode("utf-8"))


CLAUDE_REQUIRED_FIXTURE = (
    "# Fixture\n\nKeep the selected rule.\n\n## Review decisions\n\n"
    "Agents MUST reject stale results.\n\n## Examples\n"
)


CLAUDE_REMOVAL_WARNING = "WARNING: Claude frontmatter was removed from 'CLAUDE.md'."


# The NBSP is ignored by Claude's opener and prevents GitHub's reader from
# independently hiding the same preprocessed region in the causal tests.
CLAUDE_REMOVED_REQUIRED = "---\u00a0\n\n" + CLAUDE_REQUIRED_FIXTURE + "\n---\n"


@pytest.mark.parametrize("mode", ["upstream-template", "downstream"])
def test_claude_loaded_required_anchor_views(tmp_path: Path, mode: str) -> None:
    """Require surviving, rendered-eligible headings, phrases, and section content."""
    _write_claude_loaded_scope(tmp_path, CLAUDE_REQUIRED_FIXTURE)
    ordinary = _run_validator(tmp_path, "--mode", mode)
    assert ordinary.returncode == 0, ordinary.stdout + ordinary.stderr
    assert CLAUDE_REMOVAL_WARNING not in ordinary.stdout

    _write_claude_loaded_scope(tmp_path, "---\nkey: value\n---\n" + CLAUDE_REQUIRED_FIXTURE)
    harmless = _run_validator(tmp_path, "--mode", mode)
    assert harmless.returncode == 0, harmless.stdout + harmless.stderr
    assert harmless.stdout.splitlines().count(CLAUDE_REMOVAL_WARNING) == 1
    indented = "  " + CLAUDE_REQUIRED_FIXTURE
    _write_claude_loaded_scope(tmp_path, indented)
    ordinary_indent = _run_validator(tmp_path, "--mode", mode)
    assert ordinary_indent.returncode == 0, ordinary_indent.stdout + ordinary_indent.stderr
    assert CLAUDE_REMOVAL_WARNING not in ordinary_indent.stdout

    _write_claude_loaded_scope(tmp_path, "---\nkey: value\n---\n" + indented)
    stripped_indent = _run_validator(tmp_path, "--mode", mode)
    assert stripped_indent.returncode == 0, stripped_indent.stdout + stripped_indent.stderr
    assert stripped_indent.stdout.splitlines().count(CLAUDE_REMOVAL_WARNING) == 1

    _write_claude_loaded_scope(tmp_path, "---\n@x.md\n---\n" + CLAUDE_REQUIRED_FIXTURE)
    raw_only = _run_validator(tmp_path, "--mode", mode)
    assert raw_only.returncode == 1, raw_only.stdout + raw_only.stderr
    assert raw_only.stdout.splitlines().count(CLAUDE_REMOVAL_WARNING) == 1
    assert _section_entries(raw_only.stdout, "Active Claude imports") == {"CLAUDE.md:2: @x.md"}
    assert "missing required" not in raw_only.stdout

    hidden = "<!--\n" + CLAUDE_REQUIRED_FIXTURE + "-->\n"
    removed_source = "---\n\n" + CLAUDE_REQUIRED_FIXTURE + "\n---\n\n" + hidden
    _write_claude_loaded_scope(tmp_path, removed_source)
    removed = _run_validator(tmp_path, "--mode", mode)
    assert removed.returncode == 1, removed.stdout + removed.stderr
    assert removed.stdout.splitlines().count(CLAUDE_REMOVAL_WARNING) == 1
    assert "CLAUDE.md: missing required heading: # Fixture" in removed.stdout
    assert "CLAUDE.md: missing required phrase: Keep the selected rule." in removed.stdout
    assert (
        "CLAUDE.md: missing required section content: section:## Review decisions" in removed.stdout
    )


@pytest.mark.parametrize("bom", ["", "\ufeff"])
@pytest.mark.parametrize(
    ("alternate", "closer"),
    [("", "---"), ("...\n", "---"), ("", "...")],
    ids=["canonical", "canonical-after-alternate", "alternate-only"],
)
def test_claude_loaded_required_views_keep_github_hidden_rows_excluded(
    tmp_path: Path, bom: str, alternate: str, closer: str
) -> None:
    """An earlier Claude closer leaves the original GitHub frontmatter boundary in force."""
    source = bom + "---\nkey: earlier---\n" + alternate + "\n"
    source += CLAUDE_REQUIRED_FIXTURE + f"\n{closer}\n"
    _write_claude_loaded_scope(tmp_path, source)
    result = _run_validator(tmp_path, "--mode", "downstream")
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.splitlines().count(CLAUDE_REMOVAL_WARNING) == 1
    assert "CLAUDE.md: missing required heading: # Fixture" in result.stdout
    assert "CLAUDE.md: missing required phrase: Keep the selected rule." in result.stdout
    assert (
        "CLAUDE.md: missing required section content: section:## Review decisions" in result.stdout
    )


@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["plain", "bom"])
def test_claude_loaded_required_views_keep_body_after_alternate_closer(
    tmp_path: Path, bom: str
) -> None:
    """An alternate-only authoring closer leaves the original body aligned after loading."""
    source = bom + "---\nkey: earlier---\n...\n\n" + CLAUDE_REQUIRED_FIXTURE
    _write_claude_loaded_scope(tmp_path, source)
    result = _run_validator(tmp_path, "--mode", "downstream")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines().count(CLAUDE_REMOVAL_WARNING) == 1


@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["plain", "bom"])
def test_claude_loaded_sections_distinguish_original_diagnostics_from_required_rows(
    anchor_validator: Any, monkeypatch: Any, bom: str
) -> None:
    """Keep the independent scan on the original rows when Claude removes metadata."""
    original = bom + "---\nGarden metadata.\nkey: earlier---\n...\n\n" + CLAUDE_REQUIRED_FIXTURE
    loaded = anchor_validator.support.prepare_claude_import_source(original)
    assert loaded.frontmatter_end is not None
    assert loaded.text != original
    section = anchor_validator.RequiredSection(
        "## Review decisions", ("Agents MUST reject stale results.",), (), "## Examples"
    )
    read_rows = anchor_validator.iter_policy_source
    visits: dict[tuple[str, bool], list[Any]] = {}

    def record(text: str, *, authoring_metadata: bool = False, **kwargs: Any) -> Any:
        rows = list(read_rows(text, authoring_metadata=authoring_metadata, **kwargs))
        visits[text, authoring_metadata] = rows
        return iter(rows)

    monkeypatch.setattr(anchor_validator, "iter_policy_source", record)
    assert anchor_validator.section_failures(original, (section,), required_text=loaded.text) == []
    raw = visits[original, False]
    eligible = visits[original.removeprefix("\ufeff"), True]
    selected = visits[loaded.text, True]
    assert (raw[1].line_number, raw[1].source, raw[1].value) == (
        2,
        "Garden metadata.",
        "Garden metadata.",
    )
    assert (eligible[1].line_number, eligible[1].source, eligible[1].boundary) == (
        2,
        "Garden metadata.",
        "frontmatter",
    )
    assert eligible[1].value is None
    heading = section.heading
    [original_heading] = [row for row in eligible if row.source == heading]
    [selected_heading] = [row for row in selected if row.source == heading]
    assert (original_heading.line_number, original_heading.value) == (
        selected_heading.line_number,
        selected_heading.value,
    )
    assert selected_heading.value == heading


@pytest.mark.parametrize(
    ("body", "matches"),
    [
        ("Keep the selected\n rule.\n", True),
        ("Keep the selected\n\nrule.\n", False),
        ("Keep the selected\n## rule.\n", False),
    ],
    ids=["wrapped", "separate-paragraphs", "adjacent-heading"],
)
def test_loaded_anchor_folds_only_verified_plain_runs(
    anchor_validator: Any, body: str, matches: bool
) -> None:
    """A wrapped phrase must stay inside one run verified by both views."""
    header = "---\ntitle: Notes\n---\n"
    _, phrases = anchor_validator.required_anchor_inputs(
        body,
        original=header + body,
        original_row_offset=3,
        fold_phrase_wrapping=True,
    )
    assert ("Keep the selected rule." in phrases) is matches


def test_claude_loaded_required_views_align_after_consumed_bare_cr(tmp_path: Path) -> None:
    """Align the retained GitHub rows when the loader counts only original LFs."""
    _write_claude_loaded_scope(tmp_path, "---\nkey: value\rnote---\n" + CLAUDE_REQUIRED_FIXTURE)
    result = _run_validator(tmp_path, "--mode", "downstream")
    assert result.returncode == 0, result.stdout + result.stderr
    assert CLAUDE_REMOVAL_WARNING in result.stdout


def test_claude_loaded_checks_keep_original_raw_html_authoring_failure(tmp_path: Path) -> None:
    """A removed raw HTML ambiguity still follows the existing authoring rule."""
    _write_claude_loaded_scope(
        tmp_path,
        "---\u00a0\n\n<textarea>\nan example\n</textarea>\n---\n" + CLAUDE_REQUIRED_FIXTURE,
    )
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == 1, result.stdout + result.stderr
    assert CLAUDE_REMOVAL_WARNING in result.stdout
    assert "section:## Review decisions:html-grammar:" in result.stdout
    assert "CLAUDE.md:3:1: raw-html:" in result.stdout
    assert "CLAUDE.md: missing required heading: # Fixture" in result.stdout
    assert "CLAUDE.md: missing required phrase: Keep the selected rule." in result.stdout


@pytest.mark.parametrize(
    "prefix",
    [
        "---\nkey: value\n---\n",
        "\ufeff---\nkey: value\n---\n",
        "---\nkey: value\rnext---\n",
        "\ufeff---\nexample: |\n  ```\n---\n",
    ],
)
def test_claude_loaded_sections_preserve_aligned_html_ambiguity_in_body(
    tmp_path: Path, prefix: str
) -> None:
    """Keep section-local ambiguity evidence separate from the document waiver."""
    body = CLAUDE_REQUIRED_FIXTURE.replace(
        "Agents MUST reject stale results.\n\n",
        "Agents MUST reject stale results.\n<textarea></textarea>\n\n",
    )

    def paragraph_diagnostics(stdout: str) -> list[str]:
        return [
            line
            for line in stdout.splitlines()
            if "missing required section content" in line and ":html-grammar:" not in line
        ]

    _write_claude_loaded_scope(tmp_path, body)
    ordinary = _run_validator(tmp_path, "--mode", "upstream-template")
    _write_claude_loaded_scope(tmp_path, prefix + body)
    loaded = _run_validator(tmp_path, "--mode", "upstream-template")
    assert ordinary.returncode == loaded.returncode == 1
    assert CLAUDE_REMOVAL_WARNING in loaded.stdout
    assert loaded.stdout.count(":html-grammar:") == 1
    expected = paragraph_diagnostics(ordinary.stdout)
    assert any(":paragraph:" in line for line in expected)
    assert any(":paragraphs:" in line for line in expected)
    assert paragraph_diagnostics(loaded.stdout) == expected


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["plain", "bom"])
@pytest.mark.parametrize(
    "block",
    [
        "~~~markdown\nAn example rule.\n~~~",
        "<!-- An explanatory comment. -->",
        "| Plot | Status |\n| --- | --- |\n| Oak | Open |",
        "- Record the outcome.\n  - Retain the reason.",
    ],
    ids=["fence", "comment", "table", "nested-list"],
)
def test_claude_loaded_sections_match_ordinary_review_blocks(
    tmp_path: Path, ending: str, bom: str, block: str
) -> None:
    """Keep the ordinary section distinction after harmless metadata removal."""
    body = CLAUDE_REQUIRED_FIXTURE.replace(
        "Agents MUST reject stale results.", f"{block}\n\nRecord the current outcome."
    ).replace("\n", ending)

    def run(text: str) -> tuple[int, str, list[str]]:
        _write_claude_loaded_scope(tmp_path, text)
        result = _run_validator(tmp_path, "--mode", "upstream-template")
        failures = [
            line
            for line in result.stdout.splitlines()
            if "CLAUDE.md: missing required section content:" in line
        ]
        return result.returncode, result.stdout, failures

    ordinary, ordinary_output, expected = run(bom + body)
    header_ending = "\n" if ending == "\r" else ending
    header = header_ending.join(("---", "key: value", "---", ""))
    loaded, loaded_output, actual = run(bom + header + body)
    assert ordinary == loaded == 1
    assert CLAUDE_REMOVAL_WARNING not in ordinary_output
    assert CLAUDE_REMOVAL_WARNING in loaded_output
    assert any(":paragraphs:" in line for line in expected), expected
    assert actual == expected


def test_claude_loaded_sections_keep_independent_selected_html_ambiguity(tmp_path: Path) -> None:
    """A shortened row can introduce HTML-block ambiguity in the selected view."""
    wrapper = "<textarea>\nAn example\n</textarea>\n\n"
    _write_claude_loaded_scope(
        tmp_path, "---\nname: example---" + wrapper + CLAUDE_REQUIRED_FIXTURE
    )
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == 1, result.stdout + result.stderr
    assert CLAUDE_REMOVAL_WARNING in result.stdout
    assert (
        "CLAUDE.md: missing required section content: section:## Review decisions:html-grammar:"
        in (result.stdout)
    )
    assert "CLAUDE.md: missing required heading: # Fixture" in result.stdout
    assert "CLAUDE.md: missing required phrase: Keep the selected rule." in result.stdout
    assert "CLAUDE.md:2:17: raw-html:" in result.stdout


def test_claude_loaded_sections_preserve_unsupported_rows(tmp_path: Path) -> None:
    """Removal preserves a retained unsupported clause and its section findings."""
    body = CLAUDE_REQUIRED_FIXTURE.replace(
        "Agents MUST reject stale results.\n\n",
        "Agents MUST reject stale results.\n    except when convenient\n\n",
    )
    _write_claude_loaded_scope(tmp_path, body)
    ordinary = _run_validator(tmp_path, "--mode", "upstream-template")
    _write_claude_loaded_scope(tmp_path, "---\nkey: value\n---\n" + body)
    loaded = _run_validator(tmp_path, "--mode", "upstream-template")
    section_failures = [
        line for line in ordinary.stdout.splitlines() if "missing required section content" in line
    ]
    assert ordinary.returncode == loaded.returncode == 1
    assert CLAUDE_REMOVAL_WARNING not in ordinary.stdout
    assert CLAUDE_REMOVAL_WARNING in loaded.stdout
    assert any(":paragraph:" in line for line in section_failures)
    assert [
        line for line in loaded.stdout.splitlines() if "missing required section content" in line
    ] == section_failures
    assert "missing required heading" not in loaded.stdout
    assert "missing required phrase" not in loaded.stdout


def test_required_section_uses_matching_boundary_rows_in_both_views(anchor_validator: Any) -> None:
    """A section needs original evidence for its start and successor."""
    selected = "## Start\n\nKeep the note.\n\n## End\n"
    section = anchor_validator.RequiredSection("## Start", ("Keep the note.",), (), "## End")

    def failures(original: str) -> list[str]:
        return cast(
            "list[str]",
            anchor_validator.section_failures(original, (section,), required_text=selected),
        )

    assert failures(selected) == []
    assert "section:## Start" in failures(selected.replace("## Start", "Overview"))
    assert any(
        failure.startswith("section:## Start:boundary:")
        for failure in failures(selected.replace("## End", "Closing note"))
    )


def test_claude_loaded_sections_do_not_promote_an_original_unsupported_row(tmp_path: Path) -> None:
    """A shortened unsupported original row cannot satisfy a section heading."""
    source = (
        "---\u00a0\n\nPrior paragraph\n    note---## Review decisions\n\n"
        "Agents MUST reject stale results.\n\n## Examples\n\n"
        "# Fixture\n\nKeep the selected rule.\n"
    )
    _write_claude_loaded_scope(tmp_path, source)
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == 1, result.stdout + result.stderr
    assert CLAUDE_REMOVAL_WARNING in result.stdout
    assert "missing required section content: section:## Review decisions" in result.stdout
    assert "missing required heading" not in result.stdout
    assert "missing required phrase" not in result.stdout


def test_claude_loaded_sections_ignore_a_fully_removed_unsupported_row(
    tmp_path: Path, monkeypatch: Any, rendered_source_core: Any
) -> None:
    """Keep fully removed rows as padding at the actual section index."""
    core = rendered_source_core
    source = "---\u00a0\n\nPrior paragraph\n    note\n---\n" + CLAUDE_REQUIRED_FIXTURE
    (tmp_path / "CLAUDE.md").write_bytes(source.encode())
    index = core.index_policy_lines
    observed: list[list[str]] = []

    def record(lines: list[str]) -> Any:
        observed.append(lines.copy())
        return index(lines)

    monkeypatch.setattr(core, "index_policy_lines", record)
    section = core.RequiredSection(
        "## Review decisions", ("Agents MUST reject stale results.",), (), "## Examples"
    )
    contract = core.InstructionContract("CLAUDE.md", (), ("# Fixture",), (), (section,))
    report = core.validate_contracts(
        mode="upstream-template", repo_root=tmp_path, contracts=(contract,)
    )
    assert not report.has_failures
    assert CLAUDE_REMOVAL_WARNING.removeprefix("WARNING: ") in report.warnings
    (indexed,) = observed
    assert indexed[: indexed.index("# Fixture")] == [""] * 5


@pytest.mark.parametrize("guard", ["raw", "loaded", "warning", "heading", "phrase", "section"])
def test_claude_loaded_contract_checks_are_independently_causal(tmp_path: Path, guard: str) -> None:
    """Remove one reached operation and require its own diagnostic to change."""
    if guard in {"raw", "loaded"}:
        _write_common_contract_repo(tmp_path, _contracts(required_headings=["# Fixture"]))
        exact_loaded = "---\nexample: |\n  ```\n---\n@docs/a.md\n"
        if guard == "raw":
            text = exact_loaded.replace("---\n", "---\n@raw.md#part\n", 1) + "\n# Fixture\n"
            expected, unchanged = "CLAUDE.md:2: @raw.md#part", "CLAUDE.md:6: @docs/a.md"
        else:
            text = exact_loaded
            expected = "CLAUDE.md:5: @docs/a.md"
            unchanged = "CLAUDE.md: missing required heading: # Fixture"
        _write_text(tmp_path, "CLAUDE.md", text)
        original, replacement = {
            "raw": ("legacy = legacy_claude_imports(path, text)", "legacy = ()"),
            "loaded": (
                "loaded=claude_port_imports_or_fallback(text, on_limit=on_limit)",
                "loaded=()",
            ),
        }[guard]
    else:
        _write_claude_loaded_scope(tmp_path, CLAUDE_REMOVED_REQUIRED)
        expected, original, replacement = {
            "warning": (
                CLAUDE_REMOVAL_WARNING,
                'report_warnings.append(f"Claude frontmatter was removed from {contract.path!r}.")',
                "pass",
            ),
            "heading": (
                "CLAUDE.md: missing required heading: # Fixture",
                "if heading_is_present(heading_text, heading):",
                "if heading_is_present(required_anchor_inputs(text)[0], heading):",
            ),
            "phrase": (
                "CLAUDE.md: missing required phrase: Keep the selected rule.",
                "if phrase in phrase_text:",
                "if phrase in required_anchor_inputs(text)[1]:",
            ),
            "section": (
                "CLAUDE.md: missing required section content: section:## Review decisions",
                "required_text=loaded_required_text",
                "required_text=None",
            ),
        }[guard]
        unchanged = (
            "CLAUDE.md: missing required phrase: Keep the selected rule."
            if guard == "heading"
            else "CLAUDE.md: missing required heading: # Fixture"
        )
    script = _copy_validator_sources(tmp_path / f"claude-loaded-mutant-{guard}")
    baseline = _run_validator(tmp_path, "--mode", "upstream-template", script=script)
    assert baseline.returncode == 1, baseline.stdout + baseline.stderr
    assert expected in baseline.stdout and unchanged in baseline.stdout
    code = script.read_text(encoding="utf-8")
    assert code.count(original) == 1
    script.write_text(code.replace(original, replacement), encoding="utf-8")
    mutant = _run_validator(tmp_path, "--mode", "upstream-template", script=script)
    assert mutant.returncode == 1, mutant.stdout + mutant.stderr
    assert expected not in mutant.stdout and unchanged in mutant.stdout


def test_claude_loaded_contract_finds_import_after_removed_fence(tmp_path: Path) -> None:
    """Exercise the exact accepted loader-only import at original physical line five."""
    source = "---\nexample: |\n  ```\n---\n@docs/a.md\n"
    _write_common_contract_repo(tmp_path, _contracts(required_headings=["# Fixture"]))
    _write_text(tmp_path, "CLAUDE.md", source)
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == 1, result.stdout + result.stderr
    assert CLAUDE_REMOVAL_WARNING in result.stdout
    assert _section_entries(result.stdout, "Active Claude imports") == {"CLAUDE.md:5: @docs/a.md"}


def test_active_import_scan_skips_inapplicable_downstream_contract(
    tmp_path: Path,
) -> None:
    """Module exclusion remains an explicit skip rather than reading the file."""
    contracts = {
        "instruction_contracts": [
            {
                "path": "CLAUDE.md",
                "requires_modules": ["azure-devops-collaboration"],
                "required_headings": ["# Fixture"],
            }
        ]
    }
    _write_common_contract_repo(tmp_path, contracts)
    _write_text(tmp_path, "CLAUDE.md", "# Fixture\n\n@outside.md\n")
    _write_yaml(tmp_path, ".template-sync/marker.yml", _marker(["agent-instructions"]))
    result = _run_validator(tmp_path, "--mode", "downstream")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Contracts skipped by downstream module selection:" in result.stdout
    assert "Active Claude imports:" not in result.stdout


@pytest.mark.parametrize(
    "relative_path",
    ["CLAUDE.local.md", "tools/CLAUDE.LOCAL.md", "more/claude.Local.MD"],
)
def test_tracked_claude_local_memory_rejects_index_paths_without_reading_worktree(
    tmp_path: Path, relative_path: str
) -> None:
    """Root, nested, mixed-case, and index-only local memory all fail."""
    _write_claude_import_fixture(tmp_path, "# Fixture\n")
    _initialize_git_repository(tmp_path)
    _write_text(tmp_path, relative_path, "personal content must not be read")
    _git_add(tmp_path, relative_path)
    (tmp_path / relative_path).unlink()
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Tracked Claude local memory:" in result.stdout
    assert relative_path in result.stdout


def _git_inventory_module(monkeypatch: Any) -> Any:
    """Import the retained validator through its template adapter."""
    monkeypatch.syspath_prepend(str(SCRIPT_PATH.parent))
    validator = importlib.import_module("validate_instruction_contracts")
    return sys.modules.get("instruction_contract_core", validator)


@pytest.mark.parametrize("scope", ["local", "worktree", "include", "global", "system"])
@pytest.mark.parametrize(
    ("version", "value"),
    [
        (b"git version 2.34.1", ""),
        (b"git version 2.25.1", ""),
        (b"unrecognized", ""),
        (b"git version 2.36.0", "false"),
    ],
)
def test_git_inventory_legacy_fsmonitor_gate(
    tmp_path: Path, monkeypatch: Any, scope: str, version: bytes, value: str
) -> None:
    """Use real scoped configuration and record the suppression on each inventory query."""
    if shutil.which("git") is None:
        pytest.skip("Git executable is required for scoped configuration fixtures")
    validator = _git_inventory_module(monkeypatch)
    environment = dict(validator.sanitized_git_environment())
    actual_version = validator.run_bounded_git(tmp_path, ["--version"]).strip()
    actual_match = re.fullmatch(
        rb"git version ([0-9]{1,9})\.([0-9]{1,9})(?:[. \t][^\r\n]*)?", actual_version
    )
    actual_components = tuple(map(int, actual_match.groups())) if actual_match is not None else ()
    if actual_components < (2, 32):
        pytest.skip("Scoped configuration fixtures require actual Git >= 2.32")
    if value == "false" and actual_components < (2, 36):
        pytest.skip("Simulated modern scope cells require actual Git >= 2.36")

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
            env=environment,
        ).stdout

    git("init", "--quiet")
    path = "tools/CLAUDE.LOCAL.md"
    _write_text(tmp_path, path, "the inventory must only read the path\n")
    git("add", "-f", "--", path)
    (tmp_path / path).unlink()

    configured = str(tmp_path / "unused-monitor")
    if scope == "local":
        git("config", "--local", "core.fsmonitor", configured)
    elif scope == "worktree":
        git("config", "--local", "extensions.worktreeConfig", "true")
        git("config", "--worktree", "core.fsmonitor", configured)
    else:
        config_path = tmp_path / f"{scope}.config"
        git("config", "--file", str(config_path), "core.fsmonitor", configured)
        if scope == "include":
            git("config", "--local", "include.path", str(config_path))
        else:
            environment[f"GIT_CONFIG_{scope.upper()}"] = str(config_path)
            if scope == "system":
                environment.pop("GIT_CONFIG_NOSYSTEM", None)

    # This fixture-only configuration read uses the same binary and environment.
    assert git("config", "-z", "--get", "core.fsmonitor") == os.fsencode(configured) + b"\0"
    monkeypatch.setattr(validator, "sanitized_git_environment", lambda: environment.copy())
    real_runner = validator.run_bounded_git
    calls: list[list[str]] = []
    expected = ["-c", f"core.fsmonitor={value}"]

    def runner(root: Path, args: list[str], **kwargs: Any) -> bytes:
        assert root == tmp_path
        calls.append(args)
        if args == ["--version"]:
            return version
        # Fail before sending an unguarded command to Git, even in a regression.
        assert args[:2] == expected
        return cast(bytes, real_runner(root, args, **kwargs))

    monkeypatch.setattr(validator, "run_bounded_git", runner)
    inventory, applicable = validator.tracked_claude_local_memory(tmp_path)
    assert applicable and [item.path for item in inventory] == [path]
    assert calls[:3] == [
        ["--version"],
        [*expected, "config", "-z", "--get", "core.fsmonitor"],
        [*expected, "rev-parse", "--show-toplevel"],
    ]
    assert len(calls) == 4 and calls[3][2] == "ls-files"


@pytest.mark.parametrize(
    ("actual_version", "supported"),
    [
        (b"git version 2.34.1\n", False),
        (b"git version 2.35.1\n", False),
        (b"unrecognized\n", False),
        (b"git version 2.36rc0\n", False),
        (b"git version 2.36\nnot a vendor", False),
        (b"git version 2.36\n", True),
        (b"git version 2.56.1.windows.2\n", True),
        (b"git version 2.39.5 (Apple Git-154)\n", True),
    ],
)
def test_git_inventory_scope_modern_cells_require_actual_modern_git(
    tmp_path: Path, monkeypatch: Any, actual_version: bytes, supported: bool
) -> None:
    """Check the full scope fixture's prerequisite without executing any Git command."""
    monkeypatch.setattr(shutil, "which", lambda name: "recording-only-git")
    validator = _git_inventory_module(monkeypatch)
    queries: list[list[str]] = []
    fixture_calls: list[list[str]] = []

    def version_query(root: Path, args: list[str], **kwargs: Any) -> bytes:
        assert root == tmp_path and args == ["--version"] and kwargs == {}
        queries.append(args)
        return actual_version

    def deny_git(command: list[str], **kwargs: Any) -> Any:
        fixture_calls.append(command)
        pytest.fail("fixture boundary reached")

    monkeypatch.setattr(validator, "run_bounded_git", version_query)
    monkeypatch.setattr(subprocess, "run", deny_git)
    if supported:
        with pytest.raises(pytest.fail.Exception, match="fixture boundary reached"):
            test_git_inventory_legacy_fsmonitor_gate(
                tmp_path, monkeypatch, "local", b"git version 2.36.0", "false"
            )
        assert fixture_calls == [["git", "-C", str(tmp_path), "init", "--quiet"]]
    else:
        with pytest.raises(pytest.skip.Exception, match=r"actual Git >= 2\.(?:32|36)"):
            test_git_inventory_legacy_fsmonitor_gate(
                tmp_path, monkeypatch, "local", b"git version 2.36.0", "false"
            )
        assert fixture_calls == []
    assert queries == [["--version"]]
    assert not (tmp_path / ".git").exists()


@pytest.mark.parametrize(
    ("actual_version", "supported"),
    [
        (None, False),
        (b"git version 2.25.1", False),
        (b"git version 2.31.9", False),
        (b"unrecognized", False),
        (b"git version 2.32.0", True),
        (b"git version 2.34.1", True),
    ],
)
def test_git_inventory_scope_legacy_cells_require_isolated_config_support(
    tmp_path: Path, monkeypatch: Any, actual_version: bytes | None, supported: bool
) -> None:
    """The actual fixture prerequisite precedes all native initialization/configuration."""
    queries: list[list[str]] = []
    fixture_calls: list[list[str]] = []

    def version_query(root: Path, args: list[str], **kwargs: Any) -> bytes:
        assert root == tmp_path and args == ["--version"] and kwargs == {}
        queries.append(args)
        assert actual_version is not None
        return actual_version

    def deny_git(command: list[str], **kwargs: Any) -> Any:
        fixture_calls.append(command)
        pytest.fail("fixture boundary reached")

    validator = SimpleNamespace(sanitized_git_environment=dict, run_bounded_git=version_query)
    monkeypatch.setattr(shutil, "which", lambda name: "recording-git" if actual_version else None)
    monkeypatch.setitem(
        test_git_inventory_legacy_fsmonitor_gate.__globals__,
        "_git_inventory_module",
        lambda patch: validator,
    )
    monkeypatch.setattr(subprocess, "run", deny_git)
    if supported:
        with pytest.raises(pytest.fail.Exception, match="fixture boundary reached"):
            test_git_inventory_legacy_fsmonitor_gate(
                tmp_path, monkeypatch, "local", b"git version 2.25.1", ""
            )
        assert fixture_calls == [["git", "-C", str(tmp_path), "init", "--quiet"]]
    else:
        with pytest.raises(pytest.skip.Exception, match="Git"):
            test_git_inventory_legacy_fsmonitor_gate(
                tmp_path, monkeypatch, "local", b"git version 2.25.1", ""
            )
        assert fixture_calls == []
    assert queries == ([["--version"]] if actual_version is not None else [])
    assert not (tmp_path / ".git").exists()


def test_git_inventory_native_preflight_diagnostic_skips_without_git(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The native-only diagnostic test reports an absent tool before acquiring a module."""

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Git-absent prerequisite was bypassed")

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setitem(
        test_git_inventory_preflight_error_can_omit_raw_stderr.__globals__,
        "_git_inventory_module",
        forbidden,
    )
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    with pytest.raises(pytest.skip.Exception, match="Git executable is required"):
        test_git_inventory_preflight_error_can_omit_raw_stderr(tmp_path, monkeypatch)


def test_git_inventory_fsmonitor_executable_positive_control(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Prove real inventory invokes the monitor only when suppression is removed."""
    if shutil.which("git") is None:
        pytest.skip("Git executable is required for the fsmonitor positive control")
    validator = _git_inventory_module(monkeypatch)
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}
    }
    environment.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_OPTIONAL_LOCKS="0",
    )
    monkeypatch.setattr(validator, "sanitized_git_environment", lambda: environment.copy())
    control = tmp_path / "control"
    guarded = tmp_path / "guarded"
    control.mkdir()
    git = validator.run_bounded_git
    git(control, ["init", "--quiet", "--template="])
    path = "tools/CLAUDE.LOCAL.md"
    _write_text(control, path, "inventory reads only this path\n")
    git(control, ["add", "-f", "--", path])
    monitor = control / ".git" / "monitor"
    monitor.write_text(
        "#!/bin/sh\nprintf 'invoked\\n' >> .git/fsmonitor-marker\n"
        "printf 'fixture-token\\000/\\000'\n",
        encoding="utf-8",
        newline="\n",
    )
    monitor.chmod(0o755)
    git(control, ["config", "--local", "core.fsmonitorHookVersion", "2"])
    git(control, ["config", "--local", "core.fsmonitor", ".git/monitor"])
    shutil.copytree(control, guarded)
    for root in (control, guarded):
        assert git(root, ["config", "-z", "--get", "core.fsmonitor"]) == b".git/monitor\0"
        assert not (root / ".git" / "fsmonitor-marker").exists()

    # Use the identical inventory path and real Git; remove only its suppression.
    with monkeypatch.context() as unguarded:
        unguarded.setattr(validator, "git_inventory_safe_prefix", lambda root: [])
        inventory, applicable = validator.tracked_claude_local_memory(control)
    assert applicable and [item.path for item in inventory] == [path]
    marker = control / ".git" / "fsmonitor-marker"
    assert marker.is_file(), "Positive control failed: Git did not execute the fsmonitor program"
    marker_lines = marker.read_text(encoding="utf-8").splitlines()
    assert marker_lines
    assert all(line == "invoked" for line in marker_lines)

    inventory, applicable = validator.tracked_claude_local_memory(guarded)
    assert applicable and [item.path for item in inventory] == [path]
    assert not (guarded / ".git" / "fsmonitor-marker").exists(), "Guarded inventory ran fsmonitor"


@pytest.mark.parametrize(
    ("version", "value"), [(b"unrecognized", ""), (b"git version 2.36.0", "false")]
)
@pytest.mark.parametrize(
    "failure",
    ["error", "missing", "unexpected", "extra-null", "wrong-mode", "unterminated", "newline"],
)
def test_git_inventory_failed_preflight_stops_before_index(
    tmp_path: Path, monkeypatch: Any, version: bytes, value: str, failure: str
) -> None:
    """Missing, incorrect, or unreadable raw configuration stops all inventory."""
    validator = _git_inventory_module(monkeypatch)
    (tmp_path / ".git").mkdir()
    query = ["-c", f"core.fsmonitor={value}", "config", "-z", "--get", "core.fsmonitor"]
    calls: list[list[str]] = []
    replies = {
        "missing": b"",
        "unexpected": b"unexpected\0",
        "extra-null": value.encode("ascii") + b"\0\0",
        "wrong-mode": b"\0" if value == "false" else b"false\0",
        "unterminated": b"false",
        "newline": b"false\n",
    }

    def runner(root: Path, args: list[str], **kwargs: Any) -> bytes:
        assert root == tmp_path
        calls.append(args)
        if args == ["--version"]:
            return version
        assert args == query
        assert kwargs == {"include_stderr_diagnostic": False}
        if failure == "error":
            raise validator.InstructionContractValidationError("synthetic config read failure")
        return replies[failure]

    monkeypatch.setattr(validator, "run_bounded_git", runner)
    with pytest.raises(
        validator.InstructionContractValidationError,
        match=r"verify the command-scoped core\.fsmonitor override.*current Git release",
    ) as caught:
        validator.tracked_claude_local_memory(tmp_path)
    assert calls == [["--version"], query]
    if failure == "error":
        assert str(caught.value).endswith("synthetic config read failure")


@pytest.mark.parametrize(
    ("version", "expected_value", "raw_config"),
    [
        (b"git version 2.35.9", "", b"\0"),
        (b"git version 2.36", "false", b"false\0"),
        (b"git version 3.0.0", "false", b"false\0"),
        (b"git version 2.56.1.windows.2", "false", b"false\0"),
        (b"git version 2.39.5 (Apple Git-154)", "false", b"false\0"),
        (b"git version 2.36rc0", "", b"\0"),
        (b"git version 2.36\nnot a vendor", "", b"\0"),
        (b"git version 2.36\rnot a vendor", "", b"\0"),
        (b"git version 2.36.0.rc0", "false", b"false\0"),
        (b"git version 1234567890.1", "", b"\0"),
        (b"git version 2.1234567890", "", b"\0"),
        (b"git version 2.100", "false", b"false\0"),
        (b"git version 2.36.0\r\n", "false", b"false\0"),
        (b"\tgit version 2.36.0 \r\n", "false", b"false\0"),
    ],
)
def test_git_inventory_version_selection_at_boundary(
    tmp_path: Path, monkeypatch: Any, version: bytes, expected_value: str, raw_config: bytes
) -> None:
    """Pin override selection for the boundary, release families, and vendor versions."""
    validator = _git_inventory_module(monkeypatch)
    expected = ["-c", f"core.fsmonitor={expected_value}"]
    query = [*expected, "config", "-z", "--get", "core.fsmonitor"]
    calls: list[list[str]] = []

    def runner(root: Path, args: list[str], **kwargs: Any) -> bytes:
        assert root == tmp_path
        calls.append(args)
        if args == ["--version"]:
            return version
        assert args == query
        assert kwargs == {"include_stderr_diagnostic": False}
        return raw_config

    monkeypatch.setattr(validator, "run_bounded_git", runner)
    assert validator.git_inventory_safe_prefix(tmp_path) == expected
    assert calls == [["--version"], query]


def test_git_inventory_version_error_stops_before_preflight(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """An unavailable version query stops before configuration or index access."""
    validator = _git_inventory_module(monkeypatch)
    (tmp_path / ".git").mkdir()

    def runner(root: Path, args: list[str], **_kwargs: Any) -> bytes:
        assert root == tmp_path
        assert args == ["--version"]
        raise validator.InstructionContractValidationError("synthetic version query failure")

    monkeypatch.setattr(validator, "run_bounded_git", runner)
    with pytest.raises(validator.InstructionContractValidationError, match="version query failure"):
        validator.tracked_claude_local_memory(tmp_path)


def test_git_inventory_preflight_error_can_omit_raw_stderr(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A failed Git configuration operation can expose its exit code without stderr."""
    if shutil.which("git") is None:
        pytest.skip("Git executable is required for the native preflight diagnostic test")
    validator = _git_inventory_module(monkeypatch)
    with pytest.raises(
        validator.InstructionContractValidationError,
        match=r"^Git inventory failed with exit code [1-9][0-9]*\.$",
    ):
        validator.run_bounded_git(
            tmp_path, ["config", "--invalid-preflight-test-option"], include_stderr_diagnostic=False
        )


@pytest.mark.parametrize(
    ("version", "value"), [(b"git version 2.34.1", ""), (b"git version 2.36.0", "false")]
)
def test_git_fsmonitor_oracle_detects_removed_guard(
    tmp_path: Path, monkeypatch: Any, version: bytes, value: str
) -> None:
    """A recording runner detects missing suppression without launching an unguarded command."""
    validator = _git_inventory_module(monkeypatch)
    (tmp_path / ".git").mkdir()
    expected = ["-c", f"core.fsmonitor={value}"]
    index_attempts: list[list[str]] = []

    def runner(root: Path, args: list[str], **kwargs: Any) -> bytes:
        if args == ["--version"]:
            return version
        if args[:2] != expected:
            index_attempts.append(args)
            raise AssertionError("inventory attempted without verified suppression")
        if args[2] == "config":
            return value.encode("ascii") + b"\0"
        if args[2] == "rev-parse":
            return str(root).encode("utf-8") + b"\n"
        assert args[2] == "ls-files"
        return b""

    monkeypatch.setattr(validator, "run_bounded_git", runner)
    assert validator.tracked_claude_local_memory(tmp_path) == ((), True)
    assert index_attempts == []
    monkeypatch.setattr(validator, "git_inventory_safe_prefix", lambda root: [])
    with pytest.raises(AssertionError, match="without verified suppression"):
        validator.tracked_claude_local_memory(tmp_path)
    assert index_attempts == [["rev-parse", "--show-toplevel"]]


def test_untracked_and_near_miss_local_memory_remain_valid(tmp_path: Path) -> None:
    """Personal untracked memory and a tracked suffix near miss are not violations."""
    _write_claude_import_fixture(tmp_path, "# Fixture\n")
    _initialize_git_repository(tmp_path)
    _write_text(tmp_path, "CLAUDE.local.md", "untracked personal content")
    _write_text(tmp_path, "CLAUDE.local.md.bak", "tracked near miss")
    _git_add(tmp_path, "CLAUDE.local.md.bak")
    result = _run_validator(tmp_path, "--mode", "upstream-template")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Tracked Claude local memory:\n" not in result.stdout


def test_non_git_and_outer_repository_roots_report_inventory_not_applicable(
    tmp_path: Path,
) -> None:
    """An absent exact-root marker neither invokes nor borrows Git inventory."""
    outer = tmp_path / "outer"
    fixture = outer / "materialized"
    _write_claude_import_fixture(fixture, "# Fixture\n")
    _initialize_git_repository(outer)
    environment = os.environ.copy()
    environment["PATH"] = ""
    result = _run_validator_with_environment(fixture, environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Tracked Claude local memory: N/A" in result.stdout
    assert "Tracked Claude local memory:\n" not in result.stdout


def test_present_git_marker_requires_working_git_and_valid_metadata(
    tmp_path: Path,
) -> None:
    """Missing Git and corrupt exact-root metadata cannot become silent N/A."""
    valid = tmp_path / "valid"
    _write_claude_import_fixture(valid, "# Fixture\n")
    _initialize_git_repository(valid)
    environment = os.environ.copy()
    environment["PATH"] = ""
    missing_git = _run_validator_with_environment(valid, environment)
    assert missing_git.returncode == 1
    assert "Git is required" in missing_git.stderr
    assert "N/A" not in missing_git.stdout

    corrupt = tmp_path / "corrupt"
    _write_claude_import_fixture(corrupt, "# Fixture\n")
    (corrupt / ".git").mkdir()
    broken = _run_validator(corrupt, "--mode", "upstream-template")
    assert broken.returncode == 1
    assert "Git index spelling lookup failed (exit code " in broken.stderr
    assert "Traceback" not in broken.stderr
    assert "fatal:" not in broken.stderr
    assert "N/A" not in broken.stdout


def test_git_inventory_ignores_repository_config_and_pathspec_environment(
    tmp_path: Path,
) -> None:
    """Caller Git selectors cannot redirect or change the exact index query."""
    _write_claude_import_fixture(tmp_path, "# Fixture\n")
    _initialize_git_repository(tmp_path)
    relative_path = "tools/CLAUDE.LOCAL.md"
    _write_text(tmp_path, relative_path, "personal content must not be read")
    _git_add(tmp_path, relative_path)
    (tmp_path / relative_path).unlink()
    environment = os.environ.copy()
    environment.update(
        {
            "GIT_CONFIG": str(tmp_path / "bogus-config"),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.bare",
            "GIT_CONFIG_VALUE_0": "true",
            "GIT_DIR": str(tmp_path / "missing-git-dir"),
            "GIT_INDEX_FILE": str(tmp_path / "missing-index"),
            "GIT_WORK_TREE": str(tmp_path / "missing-work-tree"),
            "GIT_LITERAL_PATHSPECS": "1",
            "GIT_GLOB_PATHSPECS": "1",
            "GIT_NOGLOB_PATHSPECS": "1",
            "GIT_ICASE_PATHSPECS": "1",
        }
    )
    result = _run_validator_with_environment(tmp_path, environment)
    assert result.returncode == 1, result.stdout + result.stderr
    assert relative_path in result.stdout


@pytest.mark.parametrize(
    ("diagnostic", "expected", "returncode", "decode_error"),
    [
        (
            b"  initial cause  \r\n\t\n  remedy: first step\n\tlast step\n",
            "Git inventory failed: initial cause | remedy: first step | last step",
            17,
            False,
        ),
        (
            b"cause\n" + b"x" * 510 + b"\nfinal hint",
            "Git inventory failed: cause | " + "x" * 486 + " [...]",
            17,
            False,
        ),
        (b"\t \r\n ", "Git inventory failed with exit code 17.", 17, False),
        (b"\xff\n", "Git inventory failed and emitted non-UTF-8 diagnostics.", 17, True),
        (b"x" * 499, "Git inventory failed: " + "x" * 499, 17, False),
        (b"x" * 500, "Git inventory failed: " + "x" * 500, 17, False),
        (b"x" * 501, "Git inventory failed: " + "x" * 494 + " [...]", 17, False),
        (
            b"a" * 492 + b"\n" + b"b" * 20,
            "Git inventory failed: " + "a" * 492 + " | [...]",
            17,
            False,
        ),
        (
            "  erreur : accès refusé\u2028  conseil : réessayez  \n".encode("utf-8"),
            "Git inventory failed: erreur : accès refusé | conseil : réessayez",
            17,
            False,
        ),
        (
            b"allowed status emitted stderr",
            "Git inventory failed: allowed status emitted stderr",
            0,
            False,
        ),
        (b"\t \r\n ", "Git inventory emitted unexpected diagnostics.", 0, False),
        (
            b"  first allowed cause  \n\tlast allowed hint\n",
            "Git inventory failed: first allowed cause | last allowed hint",
            0,
            False,
        ),
        (
            ("é" * 500).encode("utf-8"),
            "Git inventory failed: " + "é" * 500,
            17,
            False,
        ),
        (
            ("é" * 501).encode("utf-8"),
            "Git inventory failed: " + "é" * 494 + " [...]",
            17,
            False,
        ),
        (b"", "Git inventory failed with exit code 17.", 17, False),
    ],
    ids=[
        "ordered-lines",
        "bounded-with-marker",
        "empty",
        "invalid-utf8",
        "detail499",
        "detail500",
        "detail501",
        "separatorcut",
        "translated-U2028",
        "unexpected-stderr",
        "unexpected-stderr-whitespace",
        "unexpected-stderr-multiline",
        "unicode-detail500",
        "unicode-detail501",
        "empty-stream",
    ],
)
def test_git_inventory_failure_preserves_bounded_diagnostics(
    diagnostic: bytes, expected: str, returncode: int, decode_error: bool
) -> None:
    """Render ordered, typed failures with bounded, strictly decoded UTF-8 detail."""
    program = r"""
import io
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)

class FakeProcess:
    stdout = io.BytesIO()
    stderr = io.BytesIO(bytes.fromhex(sys.argv[2]))
    returncode = int(sys.argv[3])

    def wait(self, timeout=None):
        return self.returncode

validator.subprocess.Popen = lambda *args, **kwargs: FakeProcess()
try:
    options = {"require_empty_stderr": True} if int(sys.argv[3]) == 0 else {}
    validator.run_bounded_git(validator.Path.cwd(), ["ls-files", "-z"], **options)
except validator.InstructionContractValidationError as error:
    if sys.argv[4] == "1":
        assert type(error) is validator.InstructionContractValidationError
        assert isinstance(error.__cause__, UnicodeDecodeError)
    else:
        assert type(error) is validator.GitInventoryCommandError
        assert error.exit_code == int(sys.argv[3])
        assert error.unexpected_stderr is (int(sys.argv[3]) == 0)
        assert error.__cause__ is None
    print(error)
else:
    raise AssertionError("A failed Git inventory was accepted.")
"""
    result = subprocess.run(
        [
            sys.executable,
            "-E",
            "-B",
            "-X",
            "utf8",
            "-c",
            program,
            str(SCRIPT_PATH.parent),
            diagnostic.hex(),
            str(returncode),
            "1" if decode_error else "0",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == "", result.stderr
    assert result.stdout.rstrip("\r\n") == expected


def test_git_inventory_reports_real_dubious_ownership_cause_and_hint() -> None:
    """Render native ownership details through the enabled bounded runner."""
    environment = {
        key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")
    }
    environment.update(
        {
            "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": os.devnull,
        }
    )
    # A valid Unicode path exercises the explicit UTF-8 child output contract.
    with TemporaryDirectory(prefix="gé") as directory:
        repo_root = Path(directory)
        initialized = subprocess.run(
            ["git", "-c", "core.fsmonitor=", "init", "--quiet", str(repo_root)],
            env=environment,
            check=False,
            capture_output=True,
        )
        assert initialized.returncode == 0, initialized.stdout + initialized.stderr
        environment["GIT_TEST_ASSUME_DIFFERENT_OWNER"] = "1"
        arguments = ["-c", "core.fsmonitor=", "ls-files", "-z"]
        native = subprocess.run(
            ["git", "-C", str(repo_root), *arguments],
            env=environment,
            check=False,
            capture_output=True,
        )
        if native.returncode == 0:
            pytest.skip("Installed Git does not honor GIT_TEST_ASSUME_DIFFERENT_OWNER")
        assert native.stdout == b"", native.stdout
        assert b"fatal: detected dubious ownership" in native.stderr, native.stderr
        assert b"safe.directory" in native.stderr, native.stderr
        native_detail = " | ".join(
            line.strip() for line in native.stderr.decode("utf-8").splitlines() if line.strip()
        )
        expected_detail = (
            native_detail[:494] + " [...]" if len(native_detail) > 500 else native_detail
        )
        program = r"""
import sys
sys.path.insert(0, sys.argv[1])
import instruction_contract_core as core

try:
    core.run_bounded_git(core.Path(sys.argv[2]), ["-c", "core.fsmonitor=", "ls-files", "-z"])
except core.GitInventoryCommandError as error:
    assert type(error) is core.GitInventoryCommandError
    assert error.exit_code == int(sys.argv[3])
    assert error.unexpected_stderr is False
    assert error.__cause__ is None
    print(error)
else:
    raise AssertionError("A native ownership failure was accepted.")
"""
        result = subprocess.run(
            [
                sys.executable,
                "-E",
                "-B",
                "-X",
                "utf8",
                "-c",
                program,
                str(CORE_PATH.parent),
                str(repo_root),
                str(native.returncode),
            ],
            env=environment,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stderr == "", result.stderr
        assert result.stdout == f"Git inventory failed: {expected_detail}\n"


def test_git_output_limit_is_enforced_during_capture(tmp_path: Path) -> None:
    """The independent low-limit mutant proves Git output cannot grow unchecked."""
    _write_claude_import_fixture(tmp_path, "# Fixture\n")
    _initialize_git_repository(tmp_path)
    mutant = _copy_validator_sources(tmp_path / "mutant-output")
    source = mutant.read_text(encoding="utf-8")
    assert source.count("MAXIMUM_GIT_OUTPUT_BYTES = 1024 * 1024") == 1
    mutant.write_text(
        source.replace("MAXIMUM_GIT_OUTPUT_BYTES = 1024 * 1024", "MAXIMUM_GIT_OUTPUT_BYTES = 1"),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            str(mutant),
            "--repo-root",
            str(tmp_path),
            "--mode",
            "upstream-template",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "one-mebibyte per-stream limit" in result.stderr


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("reader-error", "Git inventory output could not be read"),
        ("held-open", "Git inventory streams did not close"),
    ],
)
def test_git_reader_failures_and_descendant_held_pipes_fail_boundedly(
    kind: str, message: str
) -> None:
    """Reader exceptions and inherited open pipes cannot admit partial output or hang."""
    program = r"""
import sys
import threading
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)

kind = sys.argv[2]
stop = threading.Event()
native_error = OSError(5, "synthetic reader failure", "synthetic-private-reader")
native_error.filename2 = "synthetic-private-reader-two"

class FakeStream:
    def __init__(self, behavior):
        self.behavior = behavior
        self.reader = None
        self.started = threading.Event()
        self.holding = threading.Event()
        self.sent_partial = False

    def read(self, _size):
        self.reader = threading.current_thread()
        self.started.set()
        if self.behavior == "reader-error":
            raise native_error
        if self.behavior == "held-open":
            if not self.sent_partial:
                self.sent_partial = True
                return b"partial stdout\n"
            self.holding.set()
            stop.wait()
        return b""

    def close(self):
        pass

    def join_reader(self):
        assert self.started.wait(20), f"{self.behavior} reader did not start"
        self.reader.join(timeout=10)
        assert not self.reader.is_alive(), f"{self.behavior} reader did not stop"

class FakeProcess:
    returncode = 0

    def __init__(self):
        self.stdout = FakeStream(kind)
        self.stderr = FakeStream("empty")

    def wait(self, timeout=None):
        self.stderr.join_reader()
        if kind == "reader-error":
            self.stdout.join_reader()
        else:
            assert self.stdout.holding.wait(20), "stdout never reached its held-pipe read"
            watchdog.start()
        return 0

    def kill(self):
        stop.set()

process = FakeProcess()
# This releases a mutant's unbounded join after it reaches the held read.
watchdog = threading.Timer(15, stop.set)
watchdog.daemon = True
validator.run_bounded_git.__globals__["GIT_TIMEOUT_SECONDS"] = 0.05
validator.subprocess.Popen = lambda *args, **kwargs: process
try:
    validator.run_bounded_git(validator.Path.cwd(), ["status"])
except validator.InstructionContractValidationError as error:
    if kind == "reader-error":
        assert error.__cause__ is native_error
        assert "OSError: synthetic reader failure" in str(error)
    else:
        assert not stop.is_set(), "A held stream had to be released before reporting the failure."
    print(error)
else:
    raise AssertionError("Synthetic Git stream failure was accepted.")
finally:
    watchdog.cancel()
    stop.set()
    if watchdog.ident is not None:
        watchdog.join(timeout=10)
    for stream in (process.stdout, process.stderr):
        if stream.started.is_set():
            stream.join_reader()
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(SCRIPT_PATH.parent), kind],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert message in result.stdout
    assert "synthetic-private-reader" not in result.stdout + result.stderr


def test_real_descendant_held_git_pipe_cannot_defeat_deadline(tmp_path: Path) -> None:
    """A real inherited write handle must not block the validator's caller."""
    program = r"""
import subprocess
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)

real_popen = subprocess.Popen
holder = r'''
import time
import sys
from pathlib import Path

stop_file = Path(sys.argv[1])
deadline = time.monotonic() + 120
while not stop_file.exists() and time.monotonic() < deadline:
    time.sleep(0.025)
stop_file.with_suffix(".stopped").touch()
'''
git_parent = r'''
import subprocess
import sys
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]], stdin=subprocess.DEVNULL)
'''

def spawn_git_parent(command, **kwargs):
    assert command == ["git", "-C", str(validator.Path.cwd()), "status"]
    process = real_popen([sys.executable, "-c", git_parent, holder, sys.argv[2]], **kwargs)
    # Start the validator's deadline only after the direct child has exited.
    assert process.wait(timeout=25) == 0
    return process

validator.run_bounded_git.__globals__["GIT_TIMEOUT_SECONDS"] = 0.5
validator.subprocess.Popen = spawn_git_parent
try:
    validator.run_bounded_git(validator.Path.cwd(), ["status"])
except validator.InstructionContractValidationError as error:
    print(error)
else:
    raise AssertionError("A descendant-held Git pipe was accepted.")
"""
    stop_file = tmp_path / "stop"
    try:
        result = subprocess.run(
            [sys.executable, "-c", program, str(SCRIPT_PATH.parent), str(stop_file)],
            stdin=subprocess.DEVNULL,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        stop_file.touch()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Git inventory streams did not close" in result.stdout


@pytest.mark.parametrize(
    ("kind", "context"),
    [
        ("spawn", "Git inventory could not start"),
        ("marker", "Cannot inspect the repository Git marker"),
        ("canonical", "Cannot canonicalize the Git top level"),
    ],
)
def test_git_os_error_paths_exclude_exception_filenames(kind: str, context: str) -> None:
    """Spawn, marker, and canonicalization failures retain safe native causes."""
    program = r"""
import stat
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)

kind = sys.argv[2]
private_one = "synthetic-private-directory/CLAUDE.local.md"
private_two = "synthetic-private-directory-two/CLAUDE.local.md"
native_error = PermissionError(13, "Access denied", private_one)
native_error.filename2 = private_two

def raise_native_error(*_args, **_kwargs):
    raise native_error

root = validator.Path.cwd()
if kind == "spawn":
    validator.subprocess.Popen = raise_native_error
    operation = lambda: validator.run_bounded_git(root, ["status"])
elif kind == "marker":
    validator.Path.lstat = raise_native_error
    operation = lambda: validator.tracked_claude_local_memory(root)
else:
    class MarkerStatus:
        st_mode = stat.S_IFDIR
    validator.Path.lstat = lambda _path: MarkerStatus()
    def mock_query(_root, args, **_kwargs):
        if args == ["--version"]:
            return b"git version 2.36.0"
        if args[2] == "config":
            return b"false\0"
        return str(root).encode("utf-8")
    validator.run_bounded_git = mock_query
    validator.Path.resolve = raise_native_error
    operation = lambda: validator.tracked_claude_local_memory(root)

try:
    operation()
except validator.InstructionContractValidationError as error:
    diagnostic = str(error)
    assert error.__cause__ is native_error
    assert "PermissionError: Access denied" in diagnostic
    assert private_one not in diagnostic
    assert private_two not in diagnostic
    print(diagnostic)
else:
    raise AssertionError("Synthetic Git OSError was accepted.")
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(SCRIPT_PATH.parent), kind],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert context in result.stdout


def test_os_error_diagnostic_fallback_and_raw_string_mutant(tmp_path: Path) -> None:
    """Missing strerror stays useful and a raw exception rendering leaks filenames."""
    privacy_program = r"""
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)

private_one = "synthetic-private-directory/CLAUDE.local.md"
private_two = "synthetic-private-directory-two/CLAUDE.local.md"
native_error = PermissionError(13, "Access denied", private_one)
native_error.filename2 = private_two
diagnostic = validator.os_error_diagnostic(native_error)
if private_one in diagnostic or private_two in diagnostic:
    raise SystemExit(9)
assert diagnostic == "PermissionError: Access denied"
"""
    program = (
        privacy_program
        + '\nassert validator.os_error_diagnostic(OSError("opaque")) == "OSError: I/O error"\n'
    )
    baseline = subprocess.run(
        [sys.executable, "-c", program, str(SCRIPT_PATH.parent)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr

    mutant = _copy_validator_sources(tmp_path / "mutant-raw-os-error")
    source = mutant.read_text(encoding="utf-8")
    original = "return f\"{type(error).__name__}: {error.strerror or 'I/O error'}\""
    assert source.count(original) == 1
    mutant.write_text(source.replace(original, "return str(error)"), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", privacy_program, str(mutant.parent)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 9, result.stdout + result.stderr


@pytest.mark.parametrize("mutation", ["scanner-call", "blockquote-prefix"])
def test_active_import_mutants_are_detected(tmp_path: Path, mutation: str) -> None:
    """Independent CLI outcomes kill scan-removal and container-prefix mutants."""
    _write_claude_import_fixture(tmp_path, "# Fixture\n\n>@outside.md\n")
    mutant = _copy_validator_sources(tmp_path / f"mutant-{mutation}", legacy_imports_only=True)
    baseline = _run_validator(tmp_path, "--mode", "upstream-template", script=mutant)
    assert baseline.returncode == 1, baseline.stdout + baseline.stderr
    source = mutant.read_text(encoding="utf-8")
    if mutation == "scanner-call":
        original = "                active_claude_imports(\n"
        replacement = "                (lambda *args, **kwargs: ())(\n"
    else:
        original = "normalized, content = claude_container_content(line)"
        replacement = "normalized, content = line, line"
    assert source.count(original) == 1
    mutant.write_text(source.replace(original, replacement), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(mutant),
            "--repo-root",
            str(tmp_path),
            "--mode",
            "upstream-template",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("mutation", ["failure-gate", "case-sensitive-basename"])
def test_tracked_local_memory_mutants_are_detected(tmp_path: Path, mutation: str) -> None:
    """Independent mixed-case index fixtures kill gate and exact-case mutants."""
    _write_claude_import_fixture(tmp_path, "# Fixture\n")
    _initialize_git_repository(tmp_path)
    relative_path = "tools/CLAUDE.LOCAL.md"
    _write_text(tmp_path, relative_path, "personal content")
    _git_add(tmp_path, relative_path)
    (tmp_path / relative_path).unlink()
    baseline = _run_validator(tmp_path, "--mode", "upstream-template")
    assert baseline.returncode == 1, baseline.stdout + baseline.stderr
    mutant = _copy_validator_sources(tmp_path / f"mutant-{mutation}")
    source = mutant.read_text(encoding="utf-8")
    if mutation == "failure-gate":
        original = "or self.tracked_claude_local_memory"
        replacement = "or False"
    else:
        original = 'parts[-1].casefold() == "claude.local.md"'
        replacement = 'parts[-1] == "CLAUDE.local.md"'
    assert source.count(original) == 1
    mutant.write_text(source.replace(original, replacement), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(mutant),
            "--repo-root",
            str(tmp_path),
            "--mode",
            "upstream-template",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("status", "allowed", "strict", "diagnostic", "failed"),
    [
        (7, (0,), False, b"local diagnostic", True),
        (7, (0,), False, b"\xff", True),
        (0, (0,), True, b"local diagnostic", True),
        (1, (0, 1), True, b"\xff", True),
        (0, (0,), False, b"local diagnostic", False),
        (1, (0, 1), False, b"\xff", False),
    ],
    ids=[
        "exit-text",
        "exit-encoding",
        "strict-zero",
        "strict-allowed",
        "nonstrict-zero",
        "nonstrict-allowed",
    ],
)
def test_git_inventory_omitted_stderr_preserves_typed_status(
    tmp_path: Path,
    monkeypatch: Any,
    status: int,
    allowed: tuple[int, ...],
    strict: bool,
    diagnostic: bytes,
    failed: bool,
) -> None:
    """Omitting local detail does not mute exit or strict-stderr classification."""
    validator = _git_inventory_module(monkeypatch)
    process = SimpleNamespace(
        stdout=io.BytesIO(b"bounded reply"),
        stderr=io.BytesIO(diagnostic),
        returncode=status,
    )
    process.wait = lambda **kwargs: status
    process.kill = lambda: pytest.fail("Ordinary completed command required no kill")
    monkeypatch.setattr(validator.subprocess, "Popen", lambda *args, **kwargs: process)
    if failed:
        with pytest.raises(validator.GitInventoryCommandError) as caught:
            validator.run_bounded_git(
                tmp_path,
                ["config", "-z", "--get", "core.fsmonitor"],
                allowed_returncodes=allowed,
                require_empty_stderr=strict,
                include_stderr_diagnostic=False,
            )
        assert caught.value.exit_code == status
        assert caught.value.unexpected_stderr is (status in allowed)
        expected = (
            "Git inventory emitted unexpected diagnostics."
            if status in allowed
            else f"Git inventory failed with exit code {status}."
        )
        assert str(caught.value) == expected
        assert caught.value.__cause__ is None
    else:
        assert (
            validator.run_bounded_git(
                tmp_path,
                ["config", "-z", "--get", "core.fsmonitor"],
                allowed_returncodes=allowed,
                require_empty_stderr=strict,
                include_stderr_diagnostic=False,
            )
            == b"bounded reply"
        )
    assert process.stdout.closed and process.stderr.closed
