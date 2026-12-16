"""Exercise rendered Markdown evidence for instruction-contract validation."""

from __future__ import annotations

import copy
import importlib
import subprocess
import sys
from importlib import metadata, util
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, SupportsIndex

from tests import instruction_contract_test_support
from tests._pytest_compat import pytest
from tests.instruction_contract_test_support import (
    CORE_PATH,
    SCRIPT_PATH,
    _copy_mutation_surface,
    _render_section,
    _run_validator,
    _scoped_policy,
    _waive_reported_inventory,
    _write_scoped_repo,
    _write_text,
)

anchor_validator = instruction_contract_test_support.anchor_validator
rendered_source_core = instruction_contract_test_support.rendered_source_core


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "\ufeff---\r\ntitle: <draft>\r\n...\r\n\r\nÉ\t<i>mint</i>\r\n",
            [(5, 3, "raw-html"), (5, 10, "raw-html")],
        ),
        (
            "---\nfirst: <draft>\n...\n<div>\n---\n\n<br>\n",
            [(7, 1, "raw-html")],
        ),
        (
            (
                "| plant | note |\n| --- | --- |\n| mint | plain | <b> |\n\n"
                "[^separate]: an <i>example.\n"
            ),
            [(3, 18, "raw-html"), (5, 17, "raw-html")],
        ),
        (
            (
                '[mint](<leaf> "ignored <b>") and `<p>`.\n\n'
                '[leaf]: <mint> "name <i>"\n\n'
                "<https://example.test/leaf>\n\n"
                "<!-- change -- record -->  <!-- source -->\n"
            ),
            [],
        ),
        (
            "mint <!-- name <!-- detail -->\n\n<!-- name --> text\n",
            [(1, 6, "invalid-comment"), (3, 1, "raw-html")],
        ),
        ("[^m]: ```markdown\n    <div>\n    ```\n\nThis is a note.[^m]\n", []),
        ("[^m]: ```markdown\n    <div>\n    Example\n\nThis is a note.[^m]\n", []),
        (
            "[^m]: ```markdown\n    <div>\n\nThis is a note.[^m]\n\n<br>\n",
            [(6, 1, "raw-html")],
        ),
        (
            "<source\n\n<search\n\n<!plants>\n\n<!PLANTS>\n",
            [(1, 1, "raw-html"), (7, 1, "raw-html")],
        ),
    ],
)
def test_raw_html_authoring_checks_original_operands(
    rendered_source_core: Any, source: str, expected: list[tuple[int, int, str]]
) -> None:
    """Inspect original rows, including operands omitted by a rendered tree."""
    findings = rendered_source_core.find_raw_html("AGENTS.md", source)
    assert [(item.line, item.column, item.kind) for item in findings] == expected
    assert all(item.path == "AGENTS.md" for item in findings)


def test_heading_only_contract_fails_for_raw_html_without_phrase_explanation(
    rendered_source_core: Any, tmp_path: Path, capsys: Any
) -> None:
    """An authoring failure preserves heading outcomes and report ordering."""
    core = rendered_source_core
    (tmp_path / "AGENTS.md").write_text("## Stable\n\n<br>\n", encoding="utf-8")
    report = core.validate_contracts(
        mode="standalone",
        repo_root=tmp_path,
        contracts=(core.InstructionContract("AGENTS.md", (), ("## Stable",), ()),),
    )

    assert not report.missing_anchors
    assert report.has_failures
    assert [(item.line, item.column) for item in report.raw_html_findings] == [(3, 1)]
    core.print_report(report)
    output = capsys.readouterr().out
    assert "Raw HTML authoring errors:" in output
    assert "AGENTS.md:3:1: raw-html: <br>" in output
    assert "A required phrase counts" not in output


@pytest.mark.parametrize(
    ("original", "selected", "eligible"),
    [
        ("Notes for the reader. Garden planning.", "Garden planning.", "Garden planning."),
        ("Use the [garden guide](guide.md). Garden planning.", "Garden planning.", ""),
        ("Garden planning.", "Garden planning.", "Garden planning."),
        (
            "\u00a0Read the <!-- editorial -->garden notes.",
            "Read the <!-- editorial -->garden notes.",
            "Read the garden notes.",
        ),
    ],
)
@pytest.mark.parametrize("captured", [False, True])
def test_required_structural_phrase_needs_original_evidence(
    rendered_source_core: Any, original: str, selected: str, eligible: str, captured: bool
) -> None:
    """Retain original structural evidence when comparing projected plain rows."""
    capture = rendered_source_core.read_policy_source_origins
    _, phrase_text = rendered_source_core.required_anchor_inputs(
        selected,
        original=original,
        captured_original=capture(original) if captured else None,
        captured_selected=capture(selected) if captured else None,
    )
    assert phrase_text == eligible


@pytest.mark.parametrize(
    "label",
    ["https://example.com/notes", "editor@example.com"],
    ids=["uri", "email"],
)
def test_authoring_keeps_destination_literal_around_angle_autolink(
    rendered_source_core: Any, label: str
) -> None:
    """Keep the enclosing destination literal and report the nearby tag."""
    source = f"[Contact <{label}>](<target path>) then <b>"
    findings = rendered_source_core.find_raw_html("AGENTS.md", source)
    assert [(item.line, item.column, item.kind) for item in findings] == [
        (1, source.index("<b>") + 1, "raw-html")
    ]


def test_authoring_counts_an_empty_inline_link(rendered_source_core: Any, monkeypatch: Any) -> None:
    """Classify an empty link before deciding whether an enclosing label is a link."""
    source = "[Read [Notes]()](README.md) and compare values < 5."
    core = rendered_source_core
    original = core.markdown_link_candidates
    links: list[str] = []

    def capture_candidates(*args: Any, **kwargs: Any) -> Any:
        candidates = original(*args, **kwargs)
        links.extend(source[opening:end] for opening, end, _, _ in candidates)
        return candidates

    monkeypatch.setattr(core, "markdown_link_candidates", capture_candidates)
    assert list(core.authoring_inline_findings([(1, 0, source)], set())) == []
    assert links == ["[Notes]()"]


def test_rendered_source_origins_preserve_raw_boundaries(
    rendered_source_core: Any, tmp_path: Path
) -> None:
    """The bounded read may preserve exact physical UTF-8 coordinates for rendering."""
    raw = (
        b"\xef\xbb\xbf---\r\ntitle: demo\r---\n\r\n<!-- gone -->\r"
        b"Text \xc3\xa9\tX<!-- X -->X\r\nTrailing"
    )
    path = tmp_path / "GEMINI.md"
    path.write_bytes(raw)
    text = rendered_source_core.read_instruction_file(tmp_path, path.name, preserve_newlines=True)
    assert text == raw.decode("utf-8")
    assert rendered_source_core.read_instruction_file(tmp_path, path.name) == text.replace(
        "\r\n", "\n"
    ).replace("\r", "\n")
    origins = rendered_source_core.read_policy_source_origins(text)
    assert [(row.line_start, row.body_start, row.body_end, row.line_end) for row in origins] == [
        (0, 3, 6, 8),
        (8, 8, 19, 20),
        (20, 20, 23, 24),
        (24, 24, 24, 26),
        (26, 26, 39, 40),
        (40, 40, 60, 62),
        (62, 62, 70, 70),
    ]
    assert [row.kept_spans for row in origins] == [
        None,
        None,
        None,
        (),
        (),
        ((40, 49), (59, 60)),
        ((62, 70),),
    ]
    assert origins[5].records[0].value == "Text é\tXX"
    assert tuple(raw[start:end] for start, end in origins[5].kept_spans) == (
        b"Text \xc3\xa9\tX",
        b"X",
    )
    assert [row.records[0].boundary for row in origins[:3]] == ["frontmatter"] * 3
    assert rendered_source_core.required_anchor_inputs(
        text
    ) == rendered_source_core.required_anchor_inputs(
        rendered_source_core.read_instruction_file(tmp_path, path.name)
    )


@pytest.mark.parametrize(
    ("raw", "positions", "spans"),
    [
        (b"", [], []),
        (b"\xef\xbb\xbf", [(0, 3, 3, 3)], [None]),
        (b"\xef\xbb\xbf\r\n", [(0, 3, 3, 5)], [()]),
        (b"\xef\xbb\xbf\xef\xbb\xbfX", [(0, 3, 7, 7)], [((3, 7),)]),
        (b"a\xc2\x85b\xe2\x80\xa8c\v\x1fd\r\n", [(0, 0, 11, 13)], [((0, 11),)]),
    ],
)
def test_rendered_source_origins_use_physical_newlines(
    rendered_source_core: Any, raw: bytes, positions: list[tuple[int, ...]], spans: list[Any]
) -> None:
    """Only textual line endings delimit rows and only the first BOM is stripped."""
    origins = rendered_source_core.read_policy_source_origins(raw.decode("utf-8"))
    assert [
        (row.line_start, row.body_start, row.body_end, row.line_end) for row in origins
    ] == positions
    assert [row.kept_spans for row in origins] == spans


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        (
            b"start `one\r\nmid <!--literal-->\t\xc3\xa9\rend`<!-- cut -->\t\xc3\xa9\n\n",
            [((0, 10),), ((12, 33),), ((34, 38), (50, 53)), ()],
        ),
        (b"start `one\r\nmid <!--cut-->\t\xc3\xa9\r\n", [((0, 10),), ((12, 16), (26, 29))]),
        (b"pre \xc3\xa9 <!-- hidden\r\nrepeat -->repeat\r", [((0, 7),), ((30, 36),)]),
        (b"  <!-- gone -->\t\n\n", [((0, 2), (15, 16)), ()]),
        (b"P1 <!-- wrap\r\ninner\rrepeat -->repeat\n", [((0, 3),), (), ((30, 36),)]),
    ],
)
def test_rendered_source_origins_follow_comment_and_code_state(
    rendered_source_core: Any, raw: bytes, kept: list[tuple[tuple[int, int], ...]]
) -> None:
    """Byte spans follow scanner control flow through hidden and retained lookalikes."""
    origins = rendered_source_core.read_policy_source_origins(raw.decode("utf-8"))
    assert [row.kept_spans for row in origins] == kept
    assert all(
        b"".join(raw[start:end] for start, end in spans).decode("utf-8") == row.records[0].value
        for row, spans in zip(origins, kept, strict=True)
    )


def test_rendered_source_origins_keep_all_records_on_an_ambiguous_line(
    rendered_source_core: Any,
) -> None:
    """A later record at the same row cannot erase a mark or make a tail eligible."""
    text = "- item <!-- open\n<textarea> -->keep\n</textarea>\n"
    origins = rendered_source_core.read_policy_source_origins(text)
    assert [row.line_number for row in origins] == [1, 2, 3]
    assert [[record.mark for record in row.records] for row in origins] == [
        [None],
        ["ambiguous_html", "unsupported"],
        ["ambiguous_html", None],
    ]
    assert [row.kept_spans for row in origins] == [((0, 7),), None, None]
    assert rendered_source_core.required_anchor_inputs(text) == ("", "")

    [origin] = rendered_source_core.read_policy_source_origins("<textarea></textarea>\r\n")
    assert [record.mark for record in origin.records] == ["ambiguous_html", "ambiguous_html", None]
    assert origin.records[0] == origin.records[1]
    assert origin.kept_spans is None

    [origin] = rendered_source_core.read_policy_source_origins(
        "<source> live<!-- hidden -->live\r\n"
    )
    assert [record.mark for record in origin.records] == ["ambiguous_html", None]
    assert origin.records[1].kept_columns == ((0, 13), (28, 32))
    assert origin.kept_spans is None


@pytest.mark.parametrize(
    "case", ["missing", "surplus", "wrong-source", "out-of-bounds", "wrong-projection"]
)
def test_rendered_source_origins_reject_inconsistent_scanner_evidence(
    rendered_source_core: Any, monkeypatch: Any, case: str
) -> None:
    """An inconsistent physical mapping fails before it can prove a rendered phrase."""
    core = rendered_source_core
    text = "start <!-- omit --> finish\n"
    [original] = core.read_policy_source(text, anchor_view=True, capture_origins=True)
    rows = {
        "missing": [],
        "surplus": [original, core.replace(original, line_number=2)],
        "wrong-source": [core.replace(original, source="other row")],
        "out-of-bounds": [core.replace(original, kept_columns=((0, len(text)),))],
        "wrong-projection": [core.replace(original, kept_columns=((0, 3),))],
    }[case]
    monkeypatch.setattr(core, "iter_policy_source", lambda *_args, **_kwargs: iter(rows))
    with pytest.raises(
        core.InstructionContractValidationError, match="policy source|Policy source"
    ):
        core.read_policy_source_origins(text)


@pytest.mark.parametrize(
    ("source", "blank_values", "required_text"),
    [
        ("p\n\n2. tail", [""], ("p\n\n2. tail", "p\n\n")),
        ("> > note\n    mix\n\nplain", [""], ("\n\n\nplain", "\n\n\nplain")),
        (
            "- item\n\n  note <!-- wrap\n\nclose -->After\n",
            ["", ""],
            ("- item\n\n  note <!-- wrap\n\nclose -->After", "\n\n\n\nAfter"),
        ),
        ("<div>\n\nlive", [None], ("\n\nlive", "\n\nlive")),
        ("> ```\n\nlive", [""], ("\n\nlive", "\n\nlive")),
        ("```\n\n```\nlive", [None], ("\n\n\nlive", "\n\n\n")),
        ("\ufeff---\r\n\r---\n\r\nX\n", [None, ""], ("\n\n\n\nX", "\n\n\n\nX")),
        ("\n<textarea></textarea>\r\n\n", ["", ""], ("", "")),
    ],
)
def test_empty_source_origins_preserve_active_scanner_state(
    rendered_source_core: Any,
    source: str,
    blank_values: list[str | None],
    required_text: tuple[str, str],
) -> None:
    """A compact row retains the exact existing policy and anchor interpretation."""
    core = rendered_source_core
    origins = core.read_policy_source_origins(source)
    blanks = [origin for origin in origins if origin.body_start == origin.body_end]
    assert [origin.records[0].value for origin in blanks] == blank_values
    assert [origin.kept_spans for origin in blanks] == [
        None if value is None else () for value in blank_values
    ]
    assert core.required_anchor_inputs(source) == required_text


def test_empty_source_origin_sequence_preserves_original_offset_index(
    rendered_source_core: Any,
) -> None:
    """A blank-heavy source remains addressable without storing a record per row."""
    core = rendered_source_core
    count = 4096
    source = "\r\n" * count + "[garden notes](x)\r"
    origins = core.read_policy_source_origins(source)
    assert len(origins) == count + 1
    assert len(origins._detailed) == 1
    first, second = origins[:2]
    assert (first.line_number, first.line_start, first.body_end, first.line_end) == (1, 0, 0, 2)
    assert (second.line_number, second.line_start, second.body_end, second.line_end) == (2, 2, 2, 4)
    assert origins[-1].body_start == 2 * count
    assert origins[-2].records[0].kept_columns == ()
    with pytest.raises(IndexError):
        _ = origins[count + 1]


@pytest.mark.parametrize(
    ("text", "native", "offsets", "expected"),
    [
        (
            "  Hello [garden notes](a) \t",
            (1, 3, 1, 27, b"Hello [garden notes](a) \t\n", 0),
            {},
            [(1, 2, b"Hello [garden notes](a) \t")],
        ),
        (
            '[ref]: a "garden notes"\r\n[z]: z\r\n  [garden notes][ref] \r  Another 😀\n',
            (1, 1, 4, 14, "[garden notes][ref] \nAnother 😀\n".encode(), 0),
            {},
            [(3, 2, b"[garden notes][ref] "), (4, 2, "Another 😀".encode())],
        ),
        (
            "\ufeff  [garden notes](a)\r\n",
            (1, 6, 1, 22, b"[garden notes](a)\n", 0),
            {},
            [(1, 2, b"[garden notes](a)")],
        ),
        (
            "- [garden notes](a)\n More 😀\n",
            (1, 3, 2, 10, "[garden notes](a)\n More 😀\n".encode(), 0),
            {1: 2, 2: 0},
            [(1, 2, b"[garden notes](a)"), (2, 0, " More 😀".encode())],
        ),
        (
            "\ufeff  ##\t [garden notes](a) ### \t\r\n",
            (1, 6, 1, 26, b"[garden notes](a)", 2),
            {},
            [(1, 6, b"[garden notes](a)")],
        ),
        (
            r"## [garden notes](a) \###" + "  \t\n",
            (1, 1, 1, 25, rb"[garden notes](a) \###", 2),
            {},
            [(1, 3, rb"[garden notes](a) \###")],
        ),
        ("### \t", (1, 1, 1, 5, None, 3), {}, []),
        ("### ###\n", (1, 1, 1, 3, None, 3), {}, []),
        ("ab\n---\n###### c ###\n", (1, 1, 3, 12, b"ab\n", 2), {}, [(1, 0, b"ab")]),
        ("- [x] # hello\n  ---", (1, 7, 2, 5, b"# hello\n", 2), {1: 6, 2: 2}, [(1, 6, b"# hello")]),
        (
            '[ref]: u "garden notes"\r\n  [garden notes][ref]\r\n---\r',
            (1, 1, 3, 3, b"[garden notes][ref]\n", 2),
            {},
            [(2, 2, b"[garden notes][ref]")],
        ),
        (
            "> [ref]: u\r\n>  [garden notes][ref]\r\n> ---\r",
            (1, 3, 3, 5, b"[garden notes][ref]\n", 2),
            {1: 2, 2: 3, 3: 2},
            [(2, 3, b"[garden notes][ref]")],
        ),
    ],
)
def test_rendered_text_block_binds_literal_physical_rows(
    rendered_source_core: Any,
    text: str,
    native: tuple[int, int, int, int, bytes | None, int],
    offsets: dict[int, int],
    expected: list[tuple[int, int, bytes]],
) -> None:
    """The full retained block bytes reconcile to precise physical row intervals."""
    core = rendered_source_core
    origins = core.read_policy_source_origins(text)
    raw = text.encode("utf-8")
    block = core.NativePolicyTextBlock(*native)
    prefixes = {number: core.RenderedPolicyPrefix(offset) for number, offset in offsets.items()}
    spans = core.verify_rendered_text_block_source(raw, origins, block, owned_prefixes=prefixes)
    assert [
        (
            span.line_number,
            span.source_start - origins[span.line_number - 1].body_start,
            raw[span.source_start : span.source_end],
        )
        for span in spans
    ] == expected
    assert all(
        block.content[span.retained_start : span.retained_end]
        == raw[span.source_start : span.source_end]
        for span in spans
    )


def test_rendered_setext_block_uses_verified_sibling_boundary(rendered_source_core: Any) -> None:
    """Repeated underline text at EOF must not displace a heading into its sibling."""
    core = rendered_source_core
    text = "[ref]: u\n===\n===\n==="
    origins = core.read_policy_source_origins(text)
    raw = text.encode("utf-8")
    block = core.NativePolicyTextBlock(1, 1, 4, 3, b"===\n", 1)
    with pytest.raises(
        core.InstructionContractValidationError, match="no unique verified original source"
    ):
        core.verify_rendered_text_block_source(raw, origins, block)
    [span] = core.verify_rendered_text_block_source(raw, origins, block, following_sibling_line=4)
    assert (span.line_number, span.source_start, span.source_end) == (2, 9, 12)


def test_rendered_text_block_leaves_native_tab_padding_without_source(
    rendered_source_core: Any,
) -> None:
    """A partially consumed container tab contributes virtual spaces only."""
    core = rendered_source_core
    text = "> > 1. a\n>\tfoo\v\f\t\n\t"
    raw = text.encode("utf-8")
    origins = core.read_policy_source_origins(text)
    block = core.NativePolicyTextBlock(1, 8, 2, 8, b"a\n  foo\v\f\t\n")
    prefix = {1: core.RenderedPolicyPrefix(7), 2: core.RenderedPolicyPrefix(2, 2)}
    first, second = core.verify_rendered_text_block_source(
        raw, origins, block, owned_prefixes=prefix
    )
    assert (first.retained_start, first.retained_end) == (0, 1)
    assert (second.retained_start, second.retained_end) == (4, 10)
    assert raw[second.source_start : second.source_end] == b"foo\v\f\t"
    assert origins[1].kept_spans is None
    prefix[2] = core.RenderedPolicyPrefix(1, 2)
    with pytest.raises(core.InstructionContractValidationError, match="source tab"):
        core.verify_rendered_text_block_source(raw, origins, block, owned_prefixes=prefix)


@pytest.mark.parametrize(
    ("text", "evidence", "expected"),
    [
        (
            "- 1. abc\n\tcont\n",
            [
                ("item", 0, 1, 1, 2, 5),
                ("item", 1, 1, 3, 2, 5),
                ("paragraph", 2, 1, 6, 2, 5, b"abc\n  cont\n"),
            ],
            [(1, b"abc", 0), (2, b"cont", 2)],
        ),
        (
            "- [x] [x] one\n",
            [("tasklist", 0, 1, 1, 1, 13), ("paragraph", 1, 1, 7, 1, 13, b"[x] one\n")],
            [(1, b"[x] one", 0)],
        ),
        (
            "- - [x] one\n",
            [
                ("item", 0, 1, 1, 1, 11),
                ("item", 1, 1, 3, 1, 11),
                ("paragraph", 2, 1, 5, 1, 11, b"[x] one\n"),
            ],
            [(1, b"[x] one", 0)],
        ),
        (
            "[^n] ref\n\n[^n]: one\n  lazy\n",
            [
                ("footnote_definition", 0, 3, 7, 4, 6, None, b"n"),
                ("paragraph", 1, 3, 7, 4, 6, b"one\n  lazy\n"),
            ],
            [(3, b"one", 0), (4, b"  lazy", 0)],
        ),
        (
            "[^n] ref\n\n> [^n]:\n>     [ref]: a\nUnquoted garden notes\n",
            [
                ("footnote_definition", 0, 3, 8, 5, 21, None, b"n"),
                ("paragraph", 1, 4, 7, 5, 21, b"Unquoted garden notes\n"),
            ],
            [],
        ),
        (
            "- [x] # hello\n  ---",
            [
                ("tasklist", 0, 1, 1, 2, 5),
                ("heading", 1, 1, 7, 2, 5, b"# hello\n", None, None, None, 2),
            ],
            [(1, b"# hello", 0)],
        ),
    ],
)
def test_rendered_native_text_proves_typed_prefixes(
    rendered_source_core: Any,
    text: str,
    evidence: list[tuple[Any, ...]],
    expected: list[tuple[int, bytes, int]],
) -> None:
    """Typed markers, lazy rows and virtual tabs bind to their source bytes."""
    core = rendered_source_core
    native = core.support.RenderedNativeNode
    nodes = [native("document", None, 1, 1, 1, 1), *(native(*row) for row in evidence)]
    raw = text.encode("utf-8")
    spans = core.verify_rendered_native_text_source(
        raw, core.read_policy_source_origins(text), nodes, len(nodes) - 1
    )
    assert [
        (span.line_number, raw[span.source_start : span.source_end], span.generated_prefix_spaces)
        for span in spans
    ] == expected


@pytest.mark.parametrize(
    ("text", "owner", "coordinate", "literal", "match"),
    [
        ("- [x] one\n", "item", 7, None, "start disagrees"),
        ("- [y] one\n", "tasklist", 7, None, "task opening disagrees"),
        ("word - one\n", "item", 8, None, "list opening disagrees"),
        ("[^n]: one\n", "footnote_definition", 7, b"x", "footnote opening disagrees"),
    ],
)
def test_rendered_native_text_refuses_undeclared_prefix_consumption(
    rendered_source_core: Any,
    text: str,
    owner: str,
    coordinate: int,
    literal: bytes | None,
    match: str,
) -> None:
    """Identical trailing text cannot establish ownership of an earlier prefix."""
    core = rendered_source_core
    native = core.support.RenderedNativeNode
    owner_column = coordinate if owner == "footnote_definition" else 1
    end_column = len(text) - 1
    nodes = [
        native("document", None, 1, 1, 1, end_column),
        native(owner, 0, 1, owner_column, 1, end_column, literal=literal),
        native("paragraph", 1, 1, coordinate, 1, end_column, b"one\n"),
    ]
    with pytest.raises(core.InstructionContractValidationError, match=match):
        core.verify_rendered_native_text_source(
            text.encode("utf-8"), core.read_policy_source_origins(text), nodes, 2
        )


@pytest.fixture
def rendered_table_origins(rendered_source_core: Any) -> tuple[bytes, Any, list[Any]]:
    """Supply a real table coordinate shape with an adjacent synthetic paragraph."""
    text = "\ufeffLead\\|  \r\n| A | B |\r\n| \v- | - |\r\n| B |\n"
    core = rendered_source_core
    native = core.support.RenderedNativeNode
    return (
        text.encode("utf-8"),
        core.read_policy_source_origins(text),
        [
            native("document", None, 1, 1, 4, 5),
            native("paragraph", 0, 0, 0, 0, 0, b"Lead|", next_sibling=2),
            native("table", 0, 1, 4, 4, 5, b"Lead\\|  \n| A | B |\n"),
            native("table_header", 2, 1, 4, 1, 21, next_sibling=6),
            native("table_cell", 3, 1, 14, 1, 16, b"A", next_sibling=5),
            native("table_cell", 3, 1, 18, 1, 20, b"B"),
            native("table_row", 2, 4, 4, 4, 5),
            native("table_cell", 6, 4, 5, 4, 7, b"B", next_sibling=8),
            native("table_cell", 6, 4, 0, 4, 0),
        ],
    )


def test_rendered_table_prose_owns_exact_original_slice(
    rendered_source_core: Any, rendered_table_origins: tuple[bytes, Any, list[Any]]
) -> None:
    """The native split preserves CRLF origin and original escaped bytes."""
    core = rendered_source_core
    raw, origins, nodes = rendered_table_origins
    spans = core.verify_rendered_native_text_source(raw, origins, nodes, 1)
    assert [
        (span.retained_start, span.retained_end, raw[span.source_start : span.source_end])
        for span in spans
    ] == [(0, 4, b"Lead"), (4, 4, b"\\"), (4, 5, b"|"), (5, 5, b"  ")]
    prose = core.RenderedPolicyUnitSource(1, spans)
    assert core.eligible_rendered_source_runs(raw, origins, prose) == (b"Lead\\|  ",)


def test_rendered_table_cells_use_row_ordinals_and_omit_generated_padding(
    rendered_source_core: Any, rendered_table_origins: tuple[bytes, Any, list[Any]]
) -> None:
    """Identical contents in the body and header stay in distinct native units."""
    core = rendered_source_core
    raw, origins, nodes = rendered_table_origins
    units = core.verify_rendered_native_table_units(raw, origins, nodes, 2)
    assert [unit.node_index for unit in units] == [4, 5, 7]
    assert [unit.spans[0].line_number for unit in units] == [2, 2, 4]
    assert [
        b"".join(raw[span.source_start : span.source_end] for span in unit.spans) for unit in units
    ] == [b" A ", b" B ", b" B "]


def test_rendered_table_predecessor_needs_immediate_native_owner(
    rendered_source_core: Any, rendered_table_origins: tuple[bytes, Any, list[Any]]
) -> None:
    """The table cannot be selected from elsewhere in the document by string equality."""
    core = rendered_source_core
    raw, origins, nodes = rendered_table_origins
    nodes[1] = core.support.RenderedNativeNode("paragraph", 0, 0, 0, 0, 0, b"Lead|")
    with pytest.raises(core.InstructionContractValidationError, match="predecessor ownership"):
        core.verify_rendered_native_text_source(raw, origins, nodes, 1)


def test_rendered_inline_source_mask_keeps_original_transformed_gap(
    rendered_source_core: Any,
) -> None:
    """A metadata range crossing a virtual LF removes the entire original range."""
    core = rendered_source_core
    spans = (
        core.RenderedPolicySourceSpan(1, 0, 6, 3, 9),
        core.RenderedPolicySourceSpan(2, 7, 8, 12, 13),
        core.RenderedPolicySourceSpan(2, 8, 8, 13, 14),
        core.RenderedPolicySourceSpan(2, 8, 12, 14, 18),
    )
    assert core.rendered_inline_source_mask(spans, 4, 11) == (7, 17)
    with pytest.raises(core.InstructionContractValidationError, match="no original byte"):
        core.rendered_inline_source_mask(spans, 6, 11)


def test_rendered_native_inline_masks_keep_only_exact_link_labels(
    rendered_source_core: Any,
) -> None:
    """Native link and image intervals leave no source match in either title or alt."""
    core = rendered_source_core
    text = "[![garden notes](garden.png) garden&#32;notes](u 'garden notes')"
    raw = text.encode("utf-8")
    origins = core.read_policy_source_origins(text)
    native = core.support.RenderedNativeNode
    nodes = [
        native("document", None, 1, 1, 1, 64),
        native("paragraph", 0, 1, 1, 1, 64, raw + b"\n"),
        native("link", 1, 1, 1, 1, 64, url=b"u", title=b"garden notes"),
        native("image", 2, 1, 2, 1, 28, url=b"garden.png", next_sibling=5),
        native("text", 3, 1, 4, 1, 15, literal=b"garden notes"),
        native("text", 2, 1, 29, 1, 45, literal=b" garden notes"),
    ]
    spans = core.verify_rendered_native_text_source(raw, origins, nodes, 1)
    unit = core.verify_rendered_inline_exclusions(
        raw, origins, nodes, core.RenderedPolicyUnitSource(1, spans)
    )
    assert [raw[start:end] for start, end in unit.inline_exclusions] == [
        b"[![garden notes](garden.png)",
        b"](u 'garden notes')",
    ]
    assert core.eligible_rendered_source_runs(raw, origins, unit) == (b" garden&#32;notes",)


def test_rendered_native_link_does_not_treat_bare_url_as_a_bracket(
    rendered_source_core: Any,
) -> None:
    """Generated positions distinguish a bare URL and a link with the same visible text."""
    core = rendered_source_core
    text = "https://example.com [https://example.com](https://example.com)"
    raw = text.encode("utf-8")
    native = core.support.RenderedNativeNode
    url = b"https://example.com"
    nodes = [
        native("paragraph", None, 1, 1, 1, len(raw), raw),
        native("link", 0, 1, 0, 1, 19, url=url, next_sibling=3),
        native("text", 1, 1, 0, 1, 19, literal=url),
        native("link", 0, 1, 21, 1, len(raw), url=url),
        native("text", 3, 1, 22, 1, 40, literal=url),
    ]
    assert [
        raw[start:end] for start, end in core.replay_rendered_inline_masks(raw, nodes, 0, 0)
    ] == [b"[", b"](https://example.com)"]


def test_rendered_inline_replay_tracks_later_link_after_multiline_title(
    rendered_source_core: Any,
) -> None:
    """A consumed link title advances the byte cursor without advancing native line."""
    core = rendered_source_core
    raw = b'[first](url "long\nwrapped") then [next](u)'
    native = core.support.RenderedNativeNode
    nodes = [
        native("paragraph", None, 1, 1, 2, 24, raw),
        native("link", 0, 1, 1, 1, 27, url=b"url", title=b"long\nwrapped", next_sibling=3),
        native("text", 1, 1, 2, 1, 6, literal=b"first"),
        native("link", 0, 1, 34, 1, 42, url=b"u"),
        native("text", 3, 1, 35, 1, 38, literal=b"next"),
    ]
    assert [
        raw[start:end] for start, end in core.replay_rendered_inline_masks(raw, nodes, 0, 0)
    ] == [b"[", b'](url "long\nwrapped")', b"[", b"](u)"]


def test_rendered_inline_replay_does_not_consider_bracket_inside_code(
    rendered_source_core: Any,
) -> None:
    """An opaque code span can contain another syntactically possible trailing link."""
    core = rendered_source_core
    raw = b"P [`a](<x`](v>)"
    native = core.support.RenderedNativeNode
    nodes = [
        native("paragraph", None, 1, 1, 1, len(raw), raw),
        native("link", 0, 1, 3, 1, 15, url=b"v>"),
        native("code", 1, 1, 5, 1, 9, literal=b"a](<x"),
    ]
    assert [
        raw[start:end] for start, end in core.replay_rendered_inline_masks(raw, nodes, 0, 0)
    ] == [b"[", b"](v>)"]
    nodes[2] = native("code", 1, 1, 5, 1, 9, literal=b"a](<wrong")
    with pytest.raises(core.InstructionContractValidationError, match="inline code disagrees"):
        core.replay_rendered_inline_masks(raw, nodes, 0, 0)


def test_rendered_inline_replay_keeps_inactive_brackets_out_of_masks(
    rendered_source_core: Any,
) -> None:
    """An older opener sharing a later link's column remains literal after a link."""
    core = rendered_source_core
    raw = b"p[outer [inner](i)\n][ok]"
    native = core.support.RenderedNativeNode
    nodes = [
        native("paragraph", None, 1, 1, 2, 5, raw),
        native("link", 0, 1, 9, 1, 18, url=b"i", next_sibling=3),
        native("text", 1, 1, 10, 1, 14, literal=b"inner"),
        native("softbreak", 0, 0, 0, 0, 0, next_sibling=4),
        native("link", 0, 2, 2, 2, 5, url=b"r"),
        native("text", 4, 2, 3, 2, 4, literal=b"ok"),
    ]
    assert core.replay_rendered_inline_masks(raw, nodes, 0, 0) == [
        (8, 9),
        (14, 18),
        (20, 21),
        (23, 24),
    ]


@pytest.mark.parametrize(
    "case", ["wrong-shift", "wrong-start", "wrong-end", "zero-position", "wrong-row"]
)
def test_rendered_text_block_rejects_unverified_source(
    rendered_source_core: Any, case: str
) -> None:
    """The same literal on another physical row cannot repair invalid native evidence."""
    core = rendered_source_core
    text = "Repeat this\nRepeat this\n"
    raw = text.encode("utf-8")
    origins = core.read_policy_source_origins(text)
    block = {
        "wrong-shift": (1, 1, 2, 11, b"Repeat this\n", 0),
        "wrong-start": (1, 2, 2, 11, raw, 0),
        "wrong-end": (1, 1, 2, 10, raw, 0),
        "zero-position": (0, 0, 0, 0, raw, 0),
        "wrong-row": (1, 1, 2, 11, b"Repeat this\nOther text\n", 0),
    }[case]
    with pytest.raises(core.InstructionContractValidationError, match="[Rr]endered text block"):
        core.verify_rendered_text_block_source(raw, origins, core.NativePolicyTextBlock(*block))


@pytest.mark.parametrize(
    ("source", "base", "header", "evidence", "expected"),
    [
        (b"| A | B |", 13, True, [(14, 16, b"A"), (18, 20, b"B")], ((1, 4), (5, 8))),
        (
            b"|| X || Y |",
            1,
            False,
            [(2, 1, b""), (3, 5, b"X"), (7, 6, b"")],
            ((1, 1), (2, 5), (6, 6)),
        ),
        (b"| | Y |", 1, False, [(2, 2, b""), (4, 6, b"Y"), (0, 0, None)], ((1, 2), (3, 6), None)),
        (b"garden again", 1, False, [(1, 12, b"garden again")], ((0, 12),)),
        (b"| body | row |", 3, False, [(4, 9, b"body"), (11, 15, b"row")], ((1, 7), (8, 13))),
        (
            b"|\t \xc3\xa9\t|\v X \f|",
            1,
            False,
            [(2, 6, b"\xc3\xa9"), (8, 12, b"X \f")],
            ((1, 6), (7, 12)),
        ),
        (b"| A | B |\t ", 1, False, [(2, 4, b"A"), (6, 8, b"B")], ((1, 4), (5, 8))),
    ],
)
def test_rendered_table_cells_match_native_ordinals(
    rendered_source_core: Any,
    source: bytes,
    base: int,
    header: bool,
    evidence: list[tuple[int, int, bytes | None]],
    expected: tuple[tuple[int, int] | None, ...],
) -> None:
    """Real empty cells have a range, and synthetic padding has no physical source."""
    core = rendered_source_core
    cells = tuple(core.NativePolicyTableCell(*item) for item in evidence)
    assert (
        core.verify_rendered_table_cells(source, cells, native_column_base=base, header=header)
        == expected
    )


@pytest.mark.parametrize("slashes", [1, 2, 3, 4, 5])
def test_rendered_table_cells_keep_backslash_prefixed_pipes_in_one_cell(
    rendered_source_core: Any, slashes: int
) -> None:
    """Match the pinned table scanner's longest token even with even backslash counts."""
    core = rendered_source_core
    raw = b"| a" + b"\\" * slashes + b"|\xc3\xa9 | X |"
    content = b"a" + b"\\" * (slashes - 1) + b"|\xc3\xa9"
    cells = (
        core.NativePolicyTableCell(2, 7 + slashes, content),
        core.NativePolicyTableCell(9 + slashes, 11 + slashes, b"X"),
    )
    assert core.verify_rendered_table_cells(raw, cells, native_column_base=1) == (
        (1, 7 + slashes),
        (8 + slashes, 11 + slashes),
    )


@pytest.mark.parametrize("change", ["swap", "content", "padding", "width", "row"])
def test_rendered_table_cells_reject_inconsistent_native_row(
    rendered_source_core: Any, change: str
) -> None:
    """Repeated text and excluded overflow cannot replace a coordinate check."""
    core = rendered_source_core
    raw = b"| X | X |"
    left, right = core.NativePolicyTableCell(2, 4, b"X"), core.NativePolicyTableCell(6, 8, b"X")
    cells = {
        "swap": (right, left),
        "content": (left, core.NativePolicyTableCell(6, 8, b"Y")),
        "padding": (left, right, core.NativePolicyTableCell(0, 0, b"")),
        "width": (left,),
        "row": (left, right),
    }[change]
    if change == "row":
        raw += b"\n"
    with pytest.raises(core.InstructionContractValidationError, match="[Rr]endered table"):
        core.verify_rendered_table_cells(raw, cells, native_column_base=1, header=change == "width")


@pytest.mark.parametrize(
    ("source", "offsets", "exclusions", "expected"),
    [
        ("gar<!-- note -->den notes", {}, (), (b"gar", b"den notes")),
        ("gar<!-- note\nmiddle\nfinish -->den notes", {}, (), (b"gar", b"den notes")),
        ("[gar](x)den notes", {}, ((4, 8),), (b"[gar", b"den notes")),
        ("garden\r\n  notes", {2: 2}, (), (b"garden\nnotes",)),
        ("garden\r\n  notes", {2: 2}, ((6, 8),), (b"garden", b"notes")),
        ("garden  \nnotes", {}, (), (b"garden  \nnotes",)),
        ("garden\\\nnotes", {}, (), (b"garden\\\nnotes",)),
        ("\ufeffgarden\rnotes", {}, (), (b"garden\nnotes",)),
        ("garden\n\nnotes", {}, (), (b"garden", b"notes")),
        ("garden\nprivate reference\nnotes", {}, ((7, 24),), (b"garden", b"notes")),
        ("garden\n> quoted here\n\nnotes", {}, (), (b"garden", b"notes")),
        ("é😀\tgarden notes", {}, (), ("é😀\tgarden notes".encode(),)),
        ("é😀\u00a0garden notes", {}, (), ("é😀\u00a0garden notes".encode("utf-8"),)),
        (r"garden\|notes", {}, (), (rb"garden\|notes",)),
    ],
)
def test_rendered_source_runs_preserve_literal_parts_and_row_boundaries(
    rendered_source_core: Any,
    source: str,
    offsets: dict[int, int],
    exclusions: tuple[tuple[int, int], ...],
    expected: tuple[bytes, ...],
) -> None:
    """Source evidence cannot assemble a literal across an ineligible range."""
    core = rendered_source_core
    raw = source.encode("utf-8")
    origins = core.read_policy_source_origins(source)
    spans = []
    retained = 0
    for row in origins:
        start = row.body_start + offsets.get(row.line_number, 0)
        stop = retained + row.body_end - start
        spans.append(
            core.RenderedPolicySourceSpan(row.line_number, retained, stop, start, row.body_end)
        )
        retained = stop + 1
    unit = core.RenderedPolicyUnitSource(1, tuple(spans), exclusions)
    assert core.eligible_rendered_source_runs(raw, origins, unit) == expected


@pytest.mark.parametrize("case", ["row", "span", "utf8", "exclusion", "fabricated-padding"])
def test_rendered_source_runs_reject_unverified_coordinates(
    rendered_source_core: Any, case: str
) -> None:
    """Malformed source positions remain errors even when a literal is present."""
    core = rendered_source_core
    source = "é garden notes"
    raw = source.encode("utf-8")
    origins = core.read_policy_source_origins(source)
    valid = core.RenderedPolicySourceSpan(1, 0, len(raw), 0, len(raw))
    spans = {
        "row": (core.replace(valid, line_number=2),),
        "span": (core.replace(valid, source_end=len(raw) + 1),),
        "utf8": (core.replace(valid, source_start=1),),
        "exclusion": (valid,),
        "fabricated-padding": (core.replace(valid, generated_prefix_spaces=2),),
    }[case]
    exclusions = ((0, 2), (1, 4)) if case == "exclusion" else ()
    with pytest.raises(core.InstructionContractValidationError, match="[Rr]endered source"):
        core.eligible_rendered_source_runs(
            raw, origins, core.RenderedPolicyUnitSource(1, spans, exclusions)
        )


def test_verified_rendered_phrase_matches_require_the_same_native_unit(
    rendered_source_core: Any, monkeypatch: Any
) -> None:
    """A source hit in one unit cannot borrow another unit's rendered hit."""
    core = rendered_source_core
    source = "garden &amp; notes\n\ngarden &amp;amp; notes\n\nliteral positive"
    raw = source.encode("utf-8")
    origins = core.read_policy_source_origins(source)
    units = tuple(
        core.RenderedPolicyUnitSource(
            index,
            (
                core.RenderedPolicySourceSpan(
                    row.line_number, 0, row.body_end - row.body_start, row.body_start, row.body_end
                ),
            ),
        )
        for index, row in enumerate(origins, 1)
        if row.line_number in {1, 3, 5}
    )
    tree = SimpleNamespace(source_bytes=raw)
    requests: list[tuple[int, ...]] = []

    def render(_tree: Any, indices: tuple[int, ...]) -> dict[int, str]:
        requests.append(indices)
        return {1: "garden & notes", 3: "garden &amp; notes", 5: "literal positive"}

    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    assert core.match_verified_rendered_phrases(
        tree, origins, units, ("present structurally",), "present structurally"
    ) == {"present structurally"}
    assert requests == []
    assert core.match_verified_rendered_phrases(
        tree,
        origins,
        units,
        (
            "present structurally",
            "garden &amp; notes",
            "literal positive",
            "Literal Positive",
            "\ud800",
        ),
        "present structurally",
    ) == {"present structurally", "literal positive"}
    assert requests == [(1, 3, 5)]
    with pytest.raises(
        core.support.RenderedPhraseEvidenceError, match="matching exceeds its work limit"
    ):
        core.match_verified_rendered_phrases(
            tree, origins, units, ("literal positive",), "", maximum_comparison_bytes=1
        )


def test_rendered_claude_transport_rejects_out_of_range_header(
    rendered_source_core: Any,
) -> None:
    """Slicing must not normalize malformed bounds into valid physical positions."""
    core = rendered_source_core
    source = "---\nkey: value\n---\n\nBody"
    loaded = core.support.prepare_claude_import_source(source)
    assert loaded.frontmatter_end is not None
    rows = source.count("\n") * "\n"
    malformed = (
        core.support.ClaudeImportSource(loaded.text, loaded.frontmatter_end - len(source)),
        core.support.ClaudeImportSource(rows, len(source) + 1),
    )
    for view in malformed:
        with pytest.raises(
            core.support.RenderedPhraseEvidenceError, match="header bound is invalid"
        ):
            core.claude_rendered_phrase_sources(source, view)


def test_rendered_shared_source_jumps_across_unrelated_original_parts(
    rendered_source_core: Any,
) -> None:
    """Bound a sparse join without joining across disjoint original units."""
    core = rendered_source_core
    source = b"A" + b"x" * 16_384 + b"B"

    class CountedParts(list[Any]):
        accesses = 0

        def __getitem__(self, item: SupportsIndex | slice, /) -> Any:
            self.accesses += 1
            return super().__getitem__(item)

    original = CountedParts(
        core.ordered_rendered_physical_parts(
            ((index, index + 1, False),) for index in range(len(source))
        )
    )
    selected = core.ordered_rendered_physical_parts(
        [((0, 1, False), (len(source) - 1, len(source), False))]
    )
    assert tuple(core.shared_rendered_source_runs(source, original, selected)) == (b"A", b"B")
    assert original.accesses < 64


def test_rendered_original_confirmation_preserves_selected_budget(
    rendered_source_core: Any, monkeypatch: Any
) -> None:
    """Original confirmation neither drops selected costs nor borrows a candidate."""
    core = rendered_source_core
    source = "one\n\ntwo"
    origins = core.read_policy_source_origins(source)
    units = tuple(
        core.RenderedPolicyUnitSource(
            index,
            (
                core.RenderedPolicySourceSpan(
                    row.line_number, 0, row.body_end - row.body_start, row.body_start, row.body_end
                ),
            ),
        )
        for index, row in enumerate(origins, 1)
        if row.line_number in {1, 3}
    )
    tree = SimpleNamespace(source_bytes=source.encode("utf-8"))
    monkeypatch.setattr(core.support, "render_native_unit_text", lambda *_: {1: "one", 3: "two"})
    candidates: list[tuple[int, bytes]] = []

    def confirms(unit: Any, literal: bytes) -> bool:
        candidates.append((unit.node_index, literal))
        return literal == b"two"

    with pytest.raises(
        core.support.RenderedPhraseEvidenceError, match="matching exceeds its work limit"
    ):
        core.match_verified_rendered_phrases(
            tree,
            origins,
            units,
            ("absent",),
            "",
            maximum_comparison_bytes=2,
            confirms_original_source=confirms,
        )
    assert candidates == []

    with pytest.raises(
        core.support.RenderedPhraseEvidenceError, match="matching exceeds its work limit"
    ):
        core.match_verified_rendered_phrases(
            tree,
            origins,
            units,
            ("one", "two"),
            "",
            maximum_comparison_bytes=29,
            confirms_original_source=confirms,
        )
    assert candidates == [(1, b"one")]
    candidates.clear()
    assert core.match_verified_rendered_phrases(
        tree,
        origins,
        units,
        ("one", "two"),
        "",
        maximum_comparison_bytes=30,
        confirms_original_source=confirms,
    ) == {"two"}
    assert candidates == [(1, b"one"), (3, b"two")]


@pytest.mark.parametrize(
    ("label", "tail"),
    [
        (b"garden notes", b'(public.md "garden notes")'),
        (b"garden&#32;notes", b'(public.md "garden notes")'),
        (b"garden notes", b"(<garden notes.md> 'title')"),
        (b"garden notes", b"(u (Some title))"),
        (b"garden notes", rb'(u "quoted title\")'),
        (b"garden notes", b"()"),
        (b"garden notes", b"( \n )"),
        (b"garden notes", b"(<a\\\nb>)"),
        (b"garden notes", b'(u\n "title\nmore")'),
        (b"gard\xc3\xa9n\nnotes", b"[multi\n id]"),
        (b"garden notes", b"[ \n ]"),
        (b"garden notes", b"[]"),
        (b"garden notes", b""),
        (b"escaped\\] bracket", b"(url)"),
    ],
)
def test_rendered_link_label_keeps_only_raw_label(
    rendered_source_core: Any, label: bytes, tail: bytes
) -> None:
    """Native link destinations, titles and reference keys have no label provenance."""
    source = b"[" + label + b"]" + tail
    bounds = rendered_source_core.verify_rendered_link_label(source, len(label) + 1)
    assert bounds == (1, len(label) + 1)
    assert source[bounds[0] : bounds[1]] == label
    if b"garden&#32;notes" in label:
        assert b"garden notes" in source
        assert b"garden notes" not in source[bounds[0] : bounds[1]]


def test_rendered_link_label_excludes_image_alt_text(rendered_source_core: Any) -> None:
    """An image's raw label cannot prove a literal in the document text."""
    source = b'![garden notes](image.png "garden notes")'
    assert rendered_source_core.verify_rendered_link_label(source, 14, image=True) is None


@pytest.mark.parametrize(
    ("source", "closer"),
    [
        (b"[raw](u) trailing )", 4),
        (b"[raw](u)()", 4),
        (b"[raw](u 'incomplete)", 4),
        (rb"[raw](u (parenthesized title\))", 4),
        (b"[raw\\](u)", 5),
        (b"[raw][unclosed", 4),
        (b"[raw][ref] extra", 4),
        (b"[raw][" + b"\xc3\xa9" * 500 + b"]", 4),
        (b"[raw][" + b" " * 1000 + b"]", 4),
        (b"[raw](<unclosed)", 4),
        (b"[raw](u)\r", 4),
        (b"[raw\xff](u)", 5),
    ],
)
def test_rendered_link_label_rejects_inconsistent_native_tail(
    rendered_source_core: Any, source: bytes, closer: int
) -> None:
    """Native link evidence cannot consume unrelated text or malformed metadata."""
    core = rendered_source_core
    with pytest.raises(core.InstructionContractValidationError, match="Rendered link source"):
        core.verify_rendered_link_label(source, closer)


def test_rendered_native_tree_reports_required_accessor_unavailable(
    rendered_source_core: Any, monkeypatch: Any
) -> None:
    """The native ABI is checked before any parse or renderer allocation."""
    import ctypes

    support = rendered_source_core.support
    library = SimpleNamespace(cmark_version_string=lambda: b"0.29.0.gfm.13")
    monkeypatch.setattr(ctypes, "CDLL", lambda _path: library)
    runtime = SimpleNamespace(
        native=SimpleNamespace(__spec__=ModuleSpec("native", None, origin=str(CORE_PATH)))
    )
    with pytest.raises(
        support.RenderedPhrasePrerequisiteError, match="missing symbol cmark_node_get_type"
    ):
        support.RenderedNativeTreeAccess(runtime)


@pytest.fixture
def rendered_tree_access() -> SimpleNamespace:
    """Expose deterministic pointers and separate native content access."""
    kinds = {
        1: b"document",
        2: b"heading",
        3: b"table",
        4: b"table_row",
        5: b"table_cell",
        6: b"table_cell",
        7: b"footnote_reference",
        8: b"footnote_definition",
        9: b"paragraph",
        10: b"text",
    }
    children = {1: 2, 3: 4, 4: 5, 8: 9, 9: 10}
    siblings = {2: 3, 3: 7, 5: 6, 7: 8}
    content_reads: list[int] = []

    def content(address: int) -> bytes:
        content_reads.append(address)
        return {3: b"| A | B |\n", 5: b"", 9: b"note\n"}[address]

    return SimpleNamespace(
        type=lambda address: {7: 0xC00B, 8: 0x800B}.get(address, 0x8001),
        type_name=kinds.get,
        first_child=children.get,
        next_sibling=siblings.get,
        start_line=lambda _address: 1,
        end_line=lambda _address: 1,
        start_column=lambda address: 0 if address == 6 else 1,
        end_column=lambda address: 0 if address == 6 else 1,
        content=content,
        literal=lambda address: {7: b"1", 8: b"note-id", 10: b"note"}.get(address),
        url=lambda _address: None,
        title=lambda _address: None,
        heading_level=lambda _address: 2,
        tight_list=lambda _address: True,
        footnote_definition=lambda _address: 8,
        content_reads=content_reads,
    )


def test_rendered_native_tree_copies_evidence_without_reading_absent_buffers(
    rendered_source_core: Any, rendered_tree_access: SimpleNamespace
) -> None:
    """Real empty cells and generated padding retain different provenance."""
    support = rendered_source_core.support
    nodes, pointers = support.snapshot_rendered_native_tree(
        rendered_tree_access, 1, maximum_nodes=10, maximum_evidence_bytes=100
    )
    assert pointers == tuple(range(1, 11))
    assert [node.parent for node in nodes] == [None, 0, 0, 2, 3, 3, 0, 0, 7, 8]
    assert [node.next_sibling for node in nodes] == [None, 2, 6, None, 5, None, 7, None, None, None]
    assert nodes[1].content is None and nodes[1].heading_level == 2
    assert nodes[4].content == b"" and nodes[5].content is None
    assert rendered_tree_access.content_reads == [3, 5, 9]
    assert nodes[6].kind == "footnote_reference" and nodes[6].footnote_target == 7
    assert nodes[6].literal == b"1" and nodes[7].literal == b"note-id"


@pytest.mark.parametrize("failure", ["nodes", "bytes", "cycle", "padding", "footnote"])
def test_rendered_native_tree_rejects_excess_or_inconsistent_evidence(
    rendered_source_core: Any, rendered_tree_access: SimpleNamespace, failure: str
) -> None:
    """Native resources and ownership checks fail explicitly."""
    support = rendered_source_core.support
    match = {
        "nodes": "node limit",
        "bytes": "byte limit",
        "cycle": "more than once",
        "padding": "generated table cell",
        "footnote": "outside its definition tree",
    }[failure]
    if failure == "cycle":
        rendered_tree_access.first_child = lambda _address: 1
    if failure == "padding":
        rendered_tree_access.end_column = lambda _address: 1
    if failure == "footnote":
        rendered_tree_access.footnote_definition = lambda _address: 2
    with pytest.raises(support.RenderedPhraseEvidenceError, match=match):
        support.snapshot_rendered_native_tree(
            rendered_tree_access,
            1,
            maximum_nodes=3 if failure == "nodes" else 10,
            maximum_evidence_bytes=1 if failure == "bytes" else 100,
        )


@pytest.mark.parametrize("failure", [None, "source", "extension", "nodes", "caller"])
def test_rendered_native_tree_releases_parser_and_root_in_order(
    rendered_source_core: Any, rendered_tree_access: SimpleNamespace, failure: str | None
) -> None:
    """Native allocations are released after both successful and failed use."""
    support = rendered_source_core.support
    events: list[str] = []

    def parser_new(_options: int) -> int:
        events.append("new")
        return 100

    access = rendered_tree_access
    access.free = lambda root: events.append(f"root {root}")
    native = SimpleNamespace(
        ffi=SimpleNamespace(NULL=None, cast=lambda _type, value: value),
        lib=SimpleNamespace(
            cmark_parser_new=parser_new,
            cmark_find_syntax_extension=lambda _name: None if failure == "extension" else 11,
            cmark_parser_attach_syntax_extension=lambda _parser, _extension: True,
            cmark_parser_feed=lambda _parser, _data, _count: events.append("feed"),
            cmark_parser_finish=lambda _parser: 1,
            cmark_parser_free=lambda parser: events.append(f"parser {parser}"),
        ),
    )
    runtime = SimpleNamespace(native=native, options=0)

    def collect() -> Any:
        with support.open_rendered_native_tree(
            runtime,
            access,
            b"body",
            maximum_input_bytes=1 if failure == "source" else 4,
            maximum_nodes=1 if failure == "nodes" else 10,
        ) as tree:
            assert tree._addresses and tree._root == 1
            if failure == "caller":
                raise ValueError("caller error")
        return tree

    if failure is None:
        tree = collect()
        assert tree._addresses == () and tree._parser is None and tree._root is None
        assert tree.nodes[9].literal == b"note"
    else:
        error = {
            "source": support.RenderedPhraseEvidenceError,
            "extension": support.RenderedPhrasePrerequisiteError,
            "nodes": support.RenderedPhraseEvidenceError,
            "caller": ValueError,
        }[failure]
        with pytest.raises(error):
            collect()
    if failure == "source":
        assert events == []
    elif failure == "extension":
        assert events == ["new", "parser 100"]
    else:
        assert events == ["new", "feed", "root 1", "parser 100"]


def test_rendered_unit_text_excludes_only_marked_native_navigation(
    rendered_source_core: Any,
) -> None:
    """Native break and navigation markers retain distinct HTML semantics."""
    from xml.etree.ElementTree import TreeBuilder, XMLParser, fromstring

    dom = (
        "<doc><p><!--token:1:b-->garden<em> notes<!--token:2:b-->"
        '<sup class="footnote-ref"><a href="#note" data-footnote-ref="">1</a></sup><!--token:2:e-->.</em>'
        "<!--token:3:b--><br />\n<!--token:3:e-->native"
        '<br />\nauthored<sup class="footnote-ref"> visible</sup>'
        '<span hidden=""> hidden</span><!-- prose comment --> end<!--token:1:e--></p></doc>'
    )
    root = fromstring(dom, parser=XMLParser(target=TreeBuilder(insert_comments=True)))
    result = rendered_source_core.support.extract_rendered_unit_text(
        root,
        "token:",
        {1: ("p", None)},
        {2: (1, "footnote_reference", b"1"), 3: (1, "linebreak", None)},
        maximum_nodes=30,
    )
    assert result == {1: "garden notes.\nnative\n\nauthored visible end"}


def test_rendered_unit_text_identifies_only_visible_footnote_references(
    rendered_source_core: Any,
) -> None:
    """Generated links inside hidden inline and block HTML provide no reference evidence."""
    from xml.etree.ElementTree import TreeBuilder, XMLParser, fromstring

    def reference(number: int) -> str:
        fragment = '<sup class="footnote-ref"><a data-footnote-ref="">1</a></sup>'
        return f"<!--t:{number}:b-->{fragment}<!--t:{number}:e-->"

    dom = (
        f'<doc><p><!--t:1:b-->Live{reference(2)}<span hidden="">{reference(3)}</span><!--t:1:e--></p>'
        f'<div hidden=""><p><!--t:4:b-->Hidden{reference(5)}<!--t:4:e--></p></div></doc>'
    )
    root = fromstring(dom, parser=XMLParser(target=TreeBuilder(insert_comments=True)))
    visible: set[int] = set()
    result = rendered_source_core.support.extract_rendered_unit_text(
        root,
        "t:",
        {1: ("p", None), 4: ("p", None)},
        {
            2: (1, "footnote_reference", b"1"),
            3: (1, "footnote_reference", b"1"),
            5: (4, "footnote_reference", b"1"),
        },
        maximum_nodes=50,
        visible_footnote_references=visible,
    )
    assert result == {1: "Live", 4: ""}
    assert visible == {2}


def test_rendered_hidden_source_cannot_supply_the_visible_phrase(
    rendered_source_core: Any, monkeypatch: Any
) -> None:
    """A hidden exact source literal cannot pair with an entity-only visible literal."""
    from xml.etree.ElementTree import TreeBuilder, XMLParser, fromstring

    core = rendered_source_core
    source = "<span hidden>garden notes</span> garden&#32;notes"
    raw = source.encode("utf-8")
    opening_end = len(b"<span hidden>")
    close_start = raw.index(b"</span>")
    close_end = close_start + len(b"</span>")
    unit = core.RenderedPolicyUnitSource(
        1,
        (core.RenderedPolicySourceSpan(1, 0, len(raw), 0, len(raw)),),
        ((0, opening_end), (close_start, close_end)),
        authored_html_ranges=((2, 0, opening_end), (3, close_start, close_end)),
    )
    dom = (
        '<p><!--t:1:b--><!--t:2:b--><span hidden=""><!--t:2:e-->garden notes'
        "<!--t:3:b--></span><!--t:3:e--> garden notes<!--t:1:e--></p>"
    )
    root = fromstring(dom, parser=XMLParser(target=TreeBuilder(insert_comments=True)))

    def render(_tree: Any, units: tuple[int, ...], **evidence: Any) -> dict[int, str]:
        assert units == (1,)
        result: dict[int, str] = core.support.extract_rendered_unit_text(
            root, "t:", {1: ("p", None)}, {}, maximum_nodes=30, **evidence
        )
        return result

    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    assert (
        core.match_verified_rendered_phrases(
            SimpleNamespace(source_bytes=raw),
            core.read_policy_source_origins(source),
            (unit,),
            ("garden notes",),
            "",
        )
        == frozenset()
    )


@pytest.mark.parametrize(
    ("contents", "error"),
    [
        (
            (
                '<!--t:2:b--><span hidden=""><!--t:2:e-->x<!--t:3:b--></span>'
                '<!--t:3:e--><a hidden="">text outside its observed boundary</a>'
            ),
            "moved text",
        ),
        (
            '<!--t:2:b--><table hidden=""><!--t:2:e--><!--t:3:b--></table><!--t:3:e-->',
            "ambiguous table placement",
        ),
    ],
)
def test_rendered_hidden_boundaries_reject_relocated_text(
    rendered_source_core: Any, contents: str, error: str
) -> None:
    """Marker visibility alone cannot prove the source of HTML5-reparented text."""
    from xml.etree.ElementTree import TreeBuilder, XMLParser, fromstring

    root = fromstring(
        f"<h1><!--t:1:b-->{contents}<!--t:1:e--></h1>",
        parser=XMLParser(target=TreeBuilder(insert_comments=True)),
    )
    support = rendered_source_core.support
    with pytest.raises(support.RenderedPhraseEvidenceError, match=error):
        support.extract_rendered_unit_text(
            root,
            "t:",
            {1: ("h1", None)},
            {},
            maximum_nodes=30,
            authored_html_units={2: 1, 3: 1},
        )


def test_rendered_required_phrase_caller_preserves_physical_input_and_report_mode(
    rendered_source_core: Any,
    monkeypatch: Any,
    tmp_path: Path,
    capsys: Any,
) -> None:
    """The actual anchor loop uses one native fallback while retaining independent anchors."""
    from contextlib import contextmanager

    core = rendered_source_core
    raw = b"\xef\xbb\xbf## Required\r\n\r\nPlain hit\r\n\r\n[garden notes](u)\r\n"
    (tmp_path / "AGENTS.md").write_bytes(raw)
    runtime, access, tree = object(), object(), object()
    calls = []

    @contextmanager
    def open_tree(actual_runtime: object, actual_access: object, source: bytes) -> Any:
        assert (actual_runtime, actual_access, source) == (runtime, access, raw)
        calls.append("open")
        yield tree

    def match(
        actual_tree: object,
        origins: Any,
        units: tuple[object, ...],
        phrases: tuple[str, ...],
        structural_text: str,
        *,
        maximum_comparison_bytes: int,
    ) -> frozenset[str]:
        assert actual_tree is tree and units == ()
        assert len(origins) == 5
        assert phrases == ("garden notes", "other phrase")
        assert structural_text == "" and maximum_comparison_bytes > 0
        calls.append("match")
        return frozenset({"garden notes"})

    monkeypatch.setattr(core.support, "load_rendered_phrase_runtime", lambda: runtime)
    monkeypatch.setattr(core.support, "RenderedNativeTreeAccess", lambda _: access)
    monkeypatch.setattr(core.support, "open_rendered_native_tree", open_tree)
    monkeypatch.setattr(core, "verified_rendered_policy_units", lambda _tree, _origins: ())
    monkeypatch.setattr(core, "match_verified_rendered_phrases", match)
    report = core.validate_contracts(
        mode="upstream-template",
        repo_root=tmp_path,
        required_phrase_mode="rendered",
        contracts=(
            core.InstructionContract(
                "AGENTS.md",
                (),
                ("## Required", "## Missing"),
                ("Plain hit", "garden notes", "other phrase"),
            ),
        ),
    )
    assert calls == ["open", "match"]
    assert [(item.anchor_type, item.anchor) for item in report.missing_anchors] == [
        ("heading", "## Missing"),
        ("phrase", "other phrase"),
    ]
    assert report.has_failures and report.required_phrase_mode == "rendered"
    core.print_report(report)
    lines = capsys.readouterr().out.splitlines()
    missing = lines.index("  - AGENTS.md: missing required phrase: other phrase")
    assert lines[missing + 1] == (
        "  A required phrase counts in the structural input or in both live source rows and "
        "rendered text within one eligible content unit with trusted source positions; "
        "hidden metadata and excluded rows do not count."
    )


def test_rendered_required_phrase_prerequisite_does_not_create_anchor_misses(
    rendered_source_core: Any,
    monkeypatch: Any,
    tmp_path: Path,
    capsys: Any,
) -> None:
    """Preflight runs on structural hits and leaves independent findings reportable."""
    core = rendered_source_core
    (tmp_path / "AGENTS.md").write_text("## Here\n\nPlain hit\n", encoding="utf-8")
    calls = []

    def unavailable() -> None:
        calls.append("preflight")
        raise core.support.RenderedPhrasePrerequisiteError("cmarkgfm", "missing package")

    monkeypatch.setattr(core.support, "load_rendered_phrase_runtime", unavailable)
    report = core.validate_contracts(
        mode="upstream-template",
        repo_root=tmp_path,
        required_phrase_mode="rendered",
        contracts=(
            core.InstructionContract(
                "AGENTS.md",
                (),
                ("## Missing",),
                ("Plain hit", "unevaluated phrase"),
            ),
        ),
    )
    assert calls == ["preflight"]
    assert report.has_failures
    assert [(item.anchor_type, item.anchor) for item in report.missing_anchors] == [
        ("heading", "## Missing"),
    ]
    core.print_report(report)
    output = capsys.readouterr().out
    assert "missing required heading: ## Missing" in output
    assert "missing required phrase:" not in output
    assert "A required phrase counts" not in output
    assert "mode 'rendered', prerequisite cmarkgfm: missing package" in output


def test_rendered_ambiguity_reports_a_mapping_error(
    rendered_source_core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Retain the independent heading result and report unevaluated phrase evidence."""
    from contextlib import nullcontext

    core = rendered_source_core
    raw = b"## Stable\n\n<search>\n\n[garden notes](u)\n"
    (tmp_path / "AGENTS.md").write_bytes(raw)
    calls: list[bytes] = []

    def open_tree(_runtime: object, _access: object, source: bytes) -> Any:
        calls.append(source)
        return nullcontext(object())

    monkeypatch.setattr(core.support, "load_rendered_phrase_runtime", object)
    monkeypatch.setattr(core.support, "RenderedNativeTreeAccess", lambda _runtime: object())
    monkeypatch.setattr(core.support, "open_rendered_native_tree", open_tree)
    contract = (core.InstructionContract("AGENTS.md", (), ("## Stable",), ("garden notes",)),)

    structural = core.validate_contracts(mode="standalone", repo_root=tmp_path, contracts=contract)
    assert [(item.anchor_type, item.anchor) for item in structural.missing_anchors] == [
        ("heading", "## Stable"),
        ("phrase", "garden notes"),
    ]
    assert not structural.rendered_phrase_diagnostics

    rendered = core.validate_contracts(
        mode="standalone", repo_root=tmp_path, contracts=contract, required_phrase_mode="rendered"
    )
    assert calls == [raw]
    assert [(item.anchor_type, item.anchor) for item in rendered.missing_anchors] == [
        ("heading", "## Stable"),
    ]
    assert rendered.rendered_phrase_diagnostics == (
        core.RenderedPhraseDiagnostic(
            "AGENTS.md",
            "Required phrase mode 'rendered', native evidence: "
            "the original source uses an ambiguous HTML block boundary",
        ),
    )


def test_rendered_footnote_graph_starts_from_live_visible_references(
    rendered_source_core: Any,
) -> None:
    """A rooted chain works while a separate self-reference remains unreachable."""
    core = rendered_source_core
    native = core.support.RenderedNativeNode
    nodes = [
        native("document", None, 1, 1, 1, 1),
        native("footnote_reference", 0, 1, 1, 1, 1, footnote_target=4),
        native("footnote_reference", 0, 1, 1, 1, 1, footnote_target=5),
        native("footnote_reference", 0, 1, 1, 1, 1, footnote_target=6),
        *(native("footnote_definition", 0, 1, 1, 1, 1) for _ in range(3)),
    ]
    units = (
        core.RenderedPolicyUnitSource(0, (), live_footnote_references=(1,)),
        core.RenderedPolicyUnitSource(4, (), footnote_owner=4, live_footnote_references=(2,)),
        core.RenderedPolicyUnitSource(6, (), footnote_owner=6, live_footnote_references=(3,)),
    )
    assert core.rendered_reachable_footnotes(nodes, units, {1, 2, 3}) == {None, 4, 5}
    assert core.rendered_reachable_footnotes(nodes, units, {2, 3}) == {None}
    assert core.rendered_reachable_footnotes(nodes, units, {1, 3}) == {None, 4}


@pytest.mark.parametrize(
    ("html", "units", "special", "error"),
    [
        ("<p><!--t:1:b-->a</p><p><!--t:1:e--></p>", {1: "p"}, {}, "conflicting parents"),
        ("<p><!--t:1:b-->a</p>", {1: "p"}, {}, "incomplete"),
        ("<p><!--t:1:b--><!--t:1:b--><!--t:1:e--></p>", {1: "p"}, {}, "repeated"),
        ("<p><!--t:1:b-->a<!--t:1:e--></p>", {1: "h2"}, {}, "unexpected HTML parent"),
        (
            '<p data-sourcepos="9:9-9:9"><!--t:1:b-->a<!--t:1:e--></p>',
            {1: "p"},
            {},
            "native source position",
        ),
        (
            (
                '<p><!--t:1:b-->a<!--t:1:e--><span hidden=""><!--t:3:b-->'
                '<sup class="footnote-ref"><a data-footnote-ref="">1</a></sup><!--t:3:e--></span></p>'
            ),
            {1: "p"},
            {3: (1, "footnote_reference")},
            "hidden inline marker crossed",
        ),
        (
            "<p><!--t:2:b-->b<!--t:2:e--></p><p><!--t:1:b-->a<!--t:1:e--></p>",
            {1: "p", 2: "p"},
            {},
            "native order",
        ),
        (
            "<p><!--t:1:b-->a<!--t:2:b-->b<!--t:2:e--><!--t:1:e--></p>",
            {1: "p", 2: "p"},
            {},
            "overlap",
        ),
        (
            "<p><!--t:1:b--><!--t:3:b--><br/><!--t:3:e--><!--t:1:e--></p>",
            {1: "p"},
            {3: (1, "footnote_reference")},
            "generated inline fragment",
        ),
        (
            (
                '<p><!--t:1:b--><!--t:3:b--><sup class="footnote-ref"><a data-footnote-ref="">1</a></sup>'
                "<!--t:3:e--><!--t:1:e--></p>"
                "<p><!--t:2:b-->b<!--t:2:e--></p>"
            ),
            {1: "p", 2: "p"},
            {3: (2, "footnote_reference")},
            "crossed",
        ),
        (
            (
                '<p><!--t:1:b--><!--t:3:b--><sup class="footnote-ref"><a data-footnote-ref=""><em>1</em></a></sup>'
                "<!--t:3:e--><!--t:1:e--></p>"
            ),
            {1: "p"},
            {3: (1, "footnote_reference")},
            "unexpected HTML",
        ),
    ],
)
def test_rendered_unit_text_rejects_inconsistent_dom(
    rendered_source_core: Any,
    html: str,
    units: dict[int, str],
    special: dict[int, tuple[int, str]],
    error: str,
) -> None:
    """Rendered marker identity requires complete, ordered and owned intervals."""
    from xml.etree.ElementTree import TreeBuilder, XMLParser, fromstring

    root = fromstring(
        f"<doc>{html}</doc>", parser=XMLParser(target=TreeBuilder(insert_comments=True))
    )
    support = rendered_source_core.support
    with pytest.raises(support.RenderedPhraseEvidenceError, match=error):
        support.extract_rendered_unit_text(
            root,
            "t:",
            {index: (tag, None) for index, tag in units.items()},
            {index: (owner, kind, b"1") for index, (owner, kind) in special.items()},
            maximum_nodes=100,
        )


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("bom", ["", "\ufeff"])
@pytest.mark.parametrize(
    ("closing_rows", "complete"),
    [
        (("---",), True),
        (("...",), True),
        (("...", "summary: Autumn", "---"), True),
        ((), False),
    ],
)
def test_rendered_metadata_projection_preserves_original_body_positions(
    rendered_source_core: Any,
    ending: str,
    bom: str,
    closing_rows: tuple[str, ...],
    complete: bool,
) -> None:
    """Keep the original authoring boundary and neutralize only the rendered prefix."""
    core = rendered_source_core
    header = ("---", "title: Orchard café", *closing_rows)
    body = ending.join(("", "## Garden notes", "Read the map.", ""))
    source = bom + ending.join(header) + ending + body
    projected, count = core.rendered_phrase_source(source)
    original = source.encode("utf-8")
    if not complete:
        assert (projected, count) == (original, 0)
        return
    expected = bom.encode("utf-8") + b"".join(
        b" " * len(row.encode("utf-8")) + ending.encode() for row in header
    )
    assert count == len(header)
    assert projected == expected + body.encode("utf-8")
    assert len(projected) == len(original)
    original_origins = core.read_policy_source_origins(source)
    render_origins = core.read_policy_source_origins(source, excluded_header_lines=count)
    assert all(not row.kept_spans for row in render_origins[:count])
    assert render_origins[count:] == original_origins[count:]


@pytest.mark.parametrize(
    ("label", "expected"),
    [("", {}), (" \t", {}), ("garden", {1: 1}), ("orchard café", {1: 1})],
)
def test_authoring_definition_index_requires_a_nonempty_label(
    rendered_source_core: Any, label: str, expected: dict[int, int]
) -> None:
    """Index only genuine Markdown reference definitions for authoring."""
    core = rendered_source_core
    rows = [[(1, f'[{label}]: /garden "Orchard map"')]]
    assert core.markdown_reference_definition_ends(rows, verify_labels=True) == expected


@pytest.mark.parametrize("underline", ["-", "--", "---", "="])
def test_authoring_setext_boundary_partitions_plain_text(
    rendered_source_core: Any, underline: str
) -> None:
    """A heading underline separates the heading from the next paragraph."""
    core = rendered_source_core
    source = f"Garden notes\n{underline}\nRead the orchard map.\n"
    boundaries: dict[int, str] = {}
    hidden = core.markdown_indented_code_lines(
        source, authoring_blocks=[], authoring_boundaries=boundaries
    )
    spans = core.markdown_live_link_spans(
        source, core.MARKDOWN_FENCE_CONTEXT, hidden, authoring_boundaries=boundaries
    )
    assert boundaries == {2: "setext"}
    assert spans[0] == [(1, "Garden notes")]
    assert spans[-1] == [(3, "Read the orchard map.")]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (
            ("- # Garden notes", "  Read the orchard map."),
            [[(1, "# Garden notes")], [(2, "Read the orchard map.")]],
        ),
        (
            ("> - # Garden notes", ">   Read the orchard map."),
            [[(1, "# Garden notes")], [(2, "Read the orchard map.")]],
        ),
        (
            ("Garden notes", "2. Read the orchard map."),
            [[(1, "Garden notes"), (2, "2. Read the orchard map.")]],
        ),
        (
            ("Garden notes", "1. Orchard map", "2. Field guide"),
            [[(1, "Garden notes")], [(2, "Orchard map")], [(3, "Field guide")]],
        ),
        (
            ("Garden notes", "", "2. Orchard map"),
            [[(1, "Garden notes")], [(3, "Orchard map")]],
        ),
        (
            ("> Garden notes", "===", "Read the orchard map."),
            [[(1, "Garden notes"), (2, "==="), (3, "Read the orchard map.")]],
        ),
        (
            ("- Garden notes", "===", "Read the orchard map."),
            [[(1, "Garden notes"), (2, "==="), (3, "Read the orchard map.")]],
        ),
        (
            ("Garden notes [^a].", "[^a]: Read the orchard map."),
            [[(1, "Garden notes [^a].")], [(2, "Read the orchard map.")]],
        ),
        (
            ("- Garden notes", "***", "Read the orchard map."),
            [[(1, "Garden notes")], [(2, "***")], [(3, "Read the orchard map.")]],
        ),
        (
            ("Garden notes", "- | -", "Read the orchard map."),
            [[(1, "Garden notes")], [(2, "| -"), (3, "Read the orchard map.")]],
        ),
    ],
)
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_authoring_inline_spans_follow_block_boundaries(
    rendered_source_core: Any,
    rows: tuple[str, ...],
    expected: list[list[tuple[int, str]]],
    ending: str,
) -> None:
    """Use the parsed inline scope while retaining text from its physical rows."""
    core = rendered_source_core
    source = ending.join((*rows, ""))
    columns: dict[int, int] = {}
    boundaries: dict[int, str] = {}
    hidden = core.markdown_indented_code_lines(
        source, content_columns=columns, authoring_blocks=[], authoring_boundaries=boundaries
    )
    assert (
        core.markdown_live_link_spans(
            source,
            core.MARKDOWN_FENCE_CONTEXT,
            hidden,
            content_columns=columns,
            authoring_boundaries=boundaries,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("source", "live_tag"),
    [
        ("See <!-- a -- <b>bold</b> --> here.\n", False),
        ("See <!-- <b> ---> here.\n", True),
        ("See <!-- <b> ----> here.\n", True),
        ("See <!-- <b> -----> here.\n", False),
        ("See <!-- <b> --> here.\n", False),
        ("See <!----> then <b> here.\n", True),
        ("<!-- <b> --->\n", False),
    ],
)
def test_authoring_inline_comments_keep_pinned_closer_ownership(
    anchor_validator: Any, source: str, live_tag: bool
) -> None:
    findings = anchor_validator.find_raw_html("CLAUDE.md", source)
    assert [(finding.line, finding.column, finding.kind) for finding in findings] == (
        [(1, source.index("<b>") + 1, "raw-html")] if live_tag else []
    )


@pytest.mark.parametrize("text", ["plain", "<b>bold</b>", "`<b>`"])
def test_authoring_inline_comments_reject_embedded_physical_closers(
    anchor_validator: Any, text: str
) -> None:
    source = f"See <!-- hold ---> {text} --> here.\n"
    findings = anchor_validator.find_raw_html("CLAUDE.md", source)
    assert [(finding.line, finding.column, finding.kind) for finding in findings] == [
        (1, 5, "invalid-comment")
    ]


@pytest.mark.parametrize(
    ("header", "delimiter", "live_tags"),
    [
        ("Head `", ":-", True),
        ("Head `", "-:", True),
        ("Head `", ":-:", True),
        ("Head `", "| - |", True),
        ("| Head ` |", ":-", True),
        ("Head `", "---x", False),
        ("Head `", ": - :", False),
        ("Head `", "    :-", False),
        ("Head `", "---", True),
    ],
)
def test_authoring_one_column_table_keeps_cell_scope(
    anchor_validator: Any, header: str, delimiter: str, live_tags: bool
) -> None:
    source = f"{header}\n{delimiter}\nx <b>bold</b> `\n"
    findings = anchor_validator.find_raw_html("CLAUDE.md", source)
    assert [(finding.line, finding.column, finding.kind) for finding in findings] == (
        [(3, 3, "raw-html"), (3, 10, "raw-html")] if live_tags else []
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('- text <br\n:-\nclass="note">\n', [(1, 8)]),
        ('> text <br\n:-\nclass="note">\n', [(1, 8)]),
        ('- Head\n  :-\n<br\nclass="note">\n', [(3, 1)]),
        ('> Head\n> :-\n<br\nclass="note">\n', [(3, 1)]),
        ('- > Head\n  > :-\n  <br\n  class="note">\n', [(3, 3)]),
        ("- Head `\n  :-\n  x <b>word</b> `\n", [(3, 5), (3, 12)]),
        ("> Head `\n> :-\n> x <b>word</b> `\n", [(3, 5), (3, 12)]),
        ("- Earlier prose\nHead `\n  :-\n  x <b>word</b> `\n", [(4, 5), (4, 12)]),
        ("Head\n:-\n===\nx `\n<b>word</b>\n`\n", [(5, 1), (5, 8)]),
        ("Head\n===\nx `\n<b>word</b>\n`\n", []),
        ("Head `\n:-\f\nx <b>word</b> `\n", [(3, 3), (3, 10)]),
        ("Head `\n\v:-\nx <b>word</b> `\n", [(3, 3), (3, 10)]),
        ("Head `\n\v|:-|\nx <b>word</b> `\n", []),
        ("Head `\n|:-|\f\nx <b>word</b> `\n", [(3, 3), (3, 10)]),
        ("Head `\n:- | :-\n:-\nx <b>word</b> `\n", []),
        ("Head\n:-\n|\nx `\n<b>word</b>\n`\n", []),
        ("Head\n:-\n||\nx `\n<b>word</b>\n`\n", [(5, 1), (5, 8)]),
    ],
)
@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_authoring_tables_keep_block_and_cell_ownership(
    anchor_validator: Any, source: str, expected: list[tuple[int, int]], ending: str
) -> None:
    """Recognize table structure while the physical container still owns each row."""
    findings = anchor_validator.find_raw_html("CLAUDE.md", source.replace("\n", ending))
    assert [(finding.line, finding.column) for finding in findings] == expected
    assert all(finding.kind == "raw-html" for finding in findings)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("[entry]: <b>\n:-\nBody\n", [(1, 10)]),
        ("[entry]:\n<b>\n:-\nBody\n", [(2, 1)]),
        ("[entry]: <b>\nHeading\n:-\nBody\n", [(1, 10)]),
        ("[entry]: <b>\n\nHeading\n:-\nBody\n", []),
        ("Heading\n:-\n[entry]: <b>\n", [(3, 10)]),
    ],
)
def test_authoring_table_promotion_keeps_reference_shaped_text_literal(
    anchor_validator: Any, source: str, expected: list[tuple[int, int]]
) -> None:
    findings = anchor_validator.find_raw_html("CLAUDE.md", source)
    assert [(finding.line, finding.column) for finding in findings] == expected
    assert all(finding.kind == "raw-html" for finding in findings)


@pytest.mark.parametrize("divider", ["--\f", "\f---", "\v--", "-\f"])
@pytest.mark.parametrize(
    ("heading_prefix", "owned_prefix"),
    [("", ""), ("- ", "  "), ("> ", "> "), ("- > ", "  > ")],
    ids=["root", "list", "quote", "quoted-list-item"],
)
def test_authoring_table_dash_delimiter_uses_native_padding(
    rendered_source_core: Any, divider: str, heading_prefix: str, owned_prefix: str
) -> None:
    core = rendered_source_core
    source = f"{heading_prefix}Heading\n{owned_prefix}{divider}\n{owned_prefix}*Ordinary text*\n"
    boundaries: dict[int, str] = {}
    core.markdown_indented_code_lines(source, authoring_blocks=[], authoring_boundaries=boundaries)
    assert [boundaries.get(line) for line in (1, 2, 3)] == [
        "table-header",
        "table-delimiter",
        "table-row",
    ]


@pytest.mark.parametrize("delimiter", ["| - | - |", "-- | :--:", "--- | ---"])
def test_authoring_table_delimiter_keeps_cell_scopes(
    rendered_source_core: Any, delimiter: str
) -> None:
    """Keep table cells separate for accepted short and long delimiters."""
    core = rendered_source_core
    source = f"Plot | Count\n{delimiter}\nOak | Cedar\n"
    columns: dict[int, int] = {}
    boundaries: dict[int, str] = {}
    hidden = core.markdown_indented_code_lines(
        source, content_columns=columns, authoring_blocks=[], authoring_boundaries=boundaries
    )
    spans = core.markdown_live_link_spans(
        source,
        core.MARKDOWN_FENCE_CONTEXT,
        hidden,
        content_columns=columns,
        authoring_boundaries=boundaries,
    )
    cells = [
        (row, value.strip())
        for span in spans
        for cell in core.authoring_inline_spans(span, boundaries)
        for row, _offset, value in cell
    ]
    assert cells == [(1, "Plot"), (1, "Count"), (3, "Oak"), (3, "Cedar")]


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["plain", "bom"])
@pytest.mark.parametrize(
    "rows",
    [
        ("Orchard example: `<em>", "2. Field notes</em>`"),
        ("> Orchard example: `<em>", "===", "Field notes</em>`"),
        ("- # Orchard example", "  Literal form: `<em>Field notes</em>`."),
        ("Orchard notes [^a].", "[^a]: Literal form: `<em>Field notes</em>`."),
    ],
    ids=["ordered-text", "lazy-underline", "list-heading", "footnote"],
)
def test_authoring_checks_ordinary_literal_examples(
    rendered_source_core: Any, rows: tuple[str, ...], ending: str, bom: str
) -> None:
    """Keep benign code examples literal while still checking ordinary authored markup."""
    core = rendered_source_core
    content = bom + ending.join((*rows, "", "<em>Separate note</em>", ""))
    findings = core.find_raw_html("AGENTS.md", content)
    assert [(finding.line, finding.column, finding.kind) for finding in findings] == [
        (len(rows) + 2, 1, "raw-html"),
        (len(rows) + 2, 18, "raw-html"),
    ]


def test_rendered_reference_requires_consistent_origin_range(rendered_source_core: Any) -> None:
    """An inconsistent operand must use the existing mapping diagnostic."""
    core = rendered_source_core
    origins = core.read_policy_source_origins("plain note\n")
    span = core.RenderedPolicySourceSpan(0, 5, 0, 5, 1)
    for start, end in ((5, 6), (0, 100)):
        with pytest.raises(core.InstructionContractValidationError, match="footnote reference"):
            core.rendered_reference_has_live_source(origins, [span], start, end)


@pytest.mark.parametrize("anchor_view", [False, True])
def test_policy_blank_footnote_fence_row_remains_excluded(
    rendered_source_core: Any, anchor_view: bool
) -> None:
    """Keep an excluded fence row distinct from an ordinary blank row."""
    lines = (
        "Garden notes [^a].",
        "",
        "[^a]: A note.",
        "",
        "    ~~~text",
        "    Example.",
        "",
        "    Details.",
        "    ~~~",
        "",
        "An ordinary footer.",
    )
    records = rendered_source_core.read_policy_source("\n".join(lines), anchor_view=anchor_view)
    assert (records[6].line_number, records[6].source, records[6].value) == (7, "", None)
    assert (records[9].line_number, records[9].source, records[9].value) == (10, "", "")


@pytest.mark.parametrize(
    "factory_name",
    ["documentClass", "doctypeClass", "elementClass", "commentClass", "fragmentClass"],
)
def test_rendered_html_constructor_limit_precedes_allocation(
    rendered_source_core: Any, factory_name: str
) -> None:
    """The next retained or temporary node must fail before its factory runs."""
    support = rendered_source_core.support
    allocated: list[int] = []

    class Node:
        def __init__(self, number: int) -> None:
            allocated.append(number)

    class Builder:
        documentClass = doctypeClass = elementClass = commentClass = fragmentClass = Node

    class Parser:
        def __init__(self, *, tree: type[Builder], namespaceHTMLElements: bool) -> None:
            assert not namespaceHTMLElements
            self.create_node = getattr(tree, factory_name)

        def parseFragment(self, source: str) -> None:
            for number in range(int(source)):
                self.create_node(number)

    runtime = SimpleNamespace(getTreeBuilder=lambda _name: Builder, HTMLParser=Parser)
    with pytest.raises(support.RenderedPhraseEvidenceError, match="node construction limit"):
        support.parse_rendered_html_fragment(runtime, "5", maximum_nodes=1)
    assert allocated == [0, 1, 2, 3]


@pytest.mark.parametrize(
    "failure",
    [None, "closed", "attach", "preflight", "html-bytes", "decode", "parse", "node-limit"],
)
def test_rendered_unit_text_renders_once_and_controls_native_lifetimes(
    rendered_source_core: Any, monkeypatch: Any, failure: str | None
) -> None:
    """The renderer cannot reuse a modified tree and frees returned buffers."""
    import secrets
    from xml.etree.ElementTree import TreeBuilder, XMLParser, fromstring

    support = rendered_source_core.support
    monkeypatch.setattr(secrets, "token_hex", lambda _count: "identity")
    events: list[str] = []
    html = b"<doc><h2><!--codex-unit-identity:1:b-->garden notes<!--codex-unit-identity:1:e--></h2></doc>"
    source = b"## garden notes\n"
    marker_ids = iter((901, 902))
    access = SimpleNamespace(
        new_node=lambda _kind: next(marker_ids),
        set_literal=lambda _marker, _content: True,
        prepend_child=lambda _node, _marker: True,
        append_child=lambda _node, _marker: failure != "attach",
        free=lambda marker: events.append(f"free node {marker}"),
        free_html=lambda _output: events.append("free HTML"),
    )

    def render(root: int, _options: int, _extensions: int) -> int:
        assert root == 200
        events.append("render")
        return 444

    def parse(_runtime: Any, content: str, *, maximum_nodes: int) -> Any:
        assert maximum_nodes == (3 if failure == "node-limit" else 4)
        assert events[-1] == "free HTML"
        events.append("parse")
        if failure == "parse":
            raise ValueError("fixture parser failure")
        return fromstring(content, parser=XMLParser(target=TreeBuilder(insert_comments=True)))

    monkeypatch.setattr(support, "parse_rendered_html_fragment", parse)
    runtime = SimpleNamespace(
        native=SimpleNamespace(
            ffi=SimpleNamespace(
                NULL=None,
                cast=lambda _type, data: data,
                string=lambda _pointer, limit: (b"\xff" if failure == "decode" else html)[:limit],
            ),
            lib=SimpleNamespace(
                cmark_parser_get_syntax_extensions=lambda _parser: 900, cmark_render_html=render
            ),
        ),
        html5lib=SimpleNamespace(),
        options=0,
    )
    tree = support.RenderedNativeTree(
        (
            support.RenderedNativeNode("document", None, 1, 1, 1, 16),
            support.RenderedNativeNode("heading", 0, 1, 1, 1, 16, heading_level=2),
        ),
        100,
        None if failure == "closed" else 200,
        (1, 2),
        source,
        runtime,
        access,
    )
    if failure is None:
        with pytest.raises(TypeError, match="cannot be copied"):
            copy.copy(tree)
        with pytest.raises(TypeError, match="cannot be copied"):
            copy.deepcopy(tree)
        assert support.render_native_unit_text(
            tree,
            (1,),
            maximum_html_bytes=len(html),
            maximum_html_nodes=4,
        ) == {1: "garden notes"}
    else:
        with pytest.raises(support.RenderedPhraseEvidenceError):
            support.render_native_unit_text(
                tree,
                (1,),
                maximum_html_bytes=(
                    1 if failure == "preflight" else len(html) - int(failure == "html-bytes")
                ),
                maximum_html_nodes=3 if failure == "node-limit" else 4,
            )
    if failure not in {"closed", "preflight"}:
        with pytest.raises(support.RenderedPhraseEvidenceError, match="already rendered"):
            support.render_native_unit_text(tree, (1,))
    assert (
        events
        == {
            None: ["render", "free HTML", "parse"],
            "closed": [],
            "preflight": [],
            "attach": ["free node 902"],
            "html-bytes": ["render", "free HTML"],
            "decode": ["render", "free HTML"],
            "parse": ["render", "free HTML", "parse"],
            "node-limit": ["render", "free HTML", "parse"],
        }[failure]
    )


@pytest.fixture
def rendered_runtime_packages(monkeypatch: Any, tmp_path: Path) -> SimpleNamespace:
    """Stub only the installed-distribution and parser startup interfaces."""
    monkeypatch.syspath_prepend(str(CORE_PATH.parent))
    support = importlib.import_module("instruction_contract_support")
    members = {
        "cmarkgfm": "cmarkgfm/__init__.py",
        "cmarkgfm.cmark": "cmarkgfm/cmark.py",
        "cmarkgfm._cmark": "cmarkgfm/_cmark.abi3.so",
        "html5lib": "html5lib/__init__.py",
    }
    modules: dict[str, Any] = {name: ModuleType(name) for name in members}
    for name, member in members.items():
        modules[name].__spec__ = ModuleSpec(name, None, origin=str(tmp_path / member))
    extensions = {b"table", b"autolink", b"tagfilter", b"strikethrough", b"tasklist"}
    looked_up: list[bytes] = []
    registered: list[bool] = []

    def find_extension(name: bytes) -> object | None:
        assert registered == [True]
        looked_up.append(name)
        return object() if name in extensions else None

    def unexpected_parse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Runtime verification must not parse content")

    native = modules["cmarkgfm._cmark"]
    native.ffi = SimpleNamespace(string=lambda version: version, NULL=None)
    native.lib = SimpleNamespace(
        cmark_version_string=lambda: b"0.29.0.gfm.13",
        CMARK_OPT_UNSAFE=131072,
        CMARK_OPT_FOOTNOTES=8192,
        CMARK_OPT_SOURCEPOS=2,
        cmark_gfm_core_extensions_ensure_registered=lambda: registered.append(True),
        cmark_find_syntax_extension=find_extension,
    )
    wrapper = modules["cmarkgfm.cmark"]
    wrapper._cmark = native
    wrapper.CMARK_VERSION = "0.29.0.gfm.2"
    wrapper.markdown_to_html = unexpected_parse
    html5lib = modules["html5lib"]
    html5lib.__version__ = "1.1"

    class FixtureHTMLParser:
        __init__ = unexpected_parse
        parseFragment = unexpected_parse

    html5lib.HTMLParser = FixtureHTMLParser
    html5lib.getTreeBuilder = unexpected_parse
    distributions = {
        name: SimpleNamespace(
            version=version,
            files=[
                metadata.PackagePath(member)
                for module, member in members.items()
                if module.split(".")[0] == name
            ],
            locate_file=lambda member: tmp_path / member,
        )
        for name, version in (("cmarkgfm", "2025.10.22"), ("html5lib", "1.1"))
    }
    imported: list[str] = []
    broken_imports: dict[str, Exception] = {}

    def distribution(name: str) -> SimpleNamespace:
        if name not in distributions:
            raise metadata.PackageNotFoundError(name)
        return distributions[name]

    def import_module(name: str) -> Any:
        imported.append(name)
        if name in broken_imports:
            raise broken_imports[name]
        return modules[name]

    monkeypatch.setattr(metadata, "distribution", distribution)
    monkeypatch.setattr(util, "find_spec", lambda name: modules[name].__spec__)
    monkeypatch.setattr(support.importlib, "import_module", import_module)
    return SimpleNamespace(
        support=support,
        distributions=distributions,
        modules=modules,
        extensions=extensions,
        imported=imported,
        broken_imports=broken_imports,
        looked_up=looked_up,
    )


def test_rendered_phrase_runtime_uses_live_native_controls(
    rendered_runtime_packages: SimpleNamespace,
) -> None:
    """The stale wrapper version cannot substitute for the loaded native version."""
    fixture = rendered_runtime_packages
    runtime = fixture.support.load_rendered_phrase_runtime()
    assert runtime.native is fixture.modules["cmarkgfm._cmark"]
    assert runtime.cmark is fixture.modules["cmarkgfm.cmark"]
    assert runtime.html5lib is fixture.modules["html5lib"]
    assert runtime.options == 139266
    assert fixture.looked_up == [b"table", b"autolink", b"tagfilter", b"strikethrough", b"tasklist"]


@pytest.mark.parametrize("interface", ["HTMLParser", "parseFragment", "getTreeBuilder"])
def test_rendered_phrase_runtime_rejects_missing_fragment_interface(
    rendered_runtime_packages: SimpleNamespace, interface: str
) -> None:
    """Preflight checks the same public interfaces the bounded parser uses."""
    fixture = rendered_runtime_packages
    html5lib = fixture.modules["html5lib"]
    owner = html5lib.HTMLParser if interface == "parseFragment" else html5lib
    delattr(owner, interface)
    expected = "ElementTree builder factory" if interface == "getTreeBuilder" else "fragment parser"
    with pytest.raises(
        fixture.support.RenderedPhrasePrerequisiteError,
        match=rf"prerequisite html5lib: {expected} is unavailable",
    ):
        fixture.support.load_rendered_phrase_runtime()


@pytest.mark.parametrize("missing", [("cmarkgfm",), ("html5lib",), ("cmarkgfm", "html5lib")])
def test_rendered_phrase_runtime_rejects_missing_distributions(
    rendered_runtime_packages: SimpleNamespace, missing: tuple[str, ...]
) -> None:
    """Distribution absence fails before attempting a package import."""
    fixture = rendered_runtime_packages
    for name in missing:
        del fixture.distributions[name]
    with pytest.raises(fixture.support.RenderedPhrasePrerequisiteError) as failure:
        fixture.support.load_rendered_phrase_runtime()
    assert f"mode 'rendered', prerequisite {missing[0]}:" in str(failure.value)
    assert "is not installed" in str(failure.value)
    assert fixture.imported == []


@pytest.mark.parametrize("name", ["cmarkgfm", "cmarkgfm._cmark", "html5lib"])
def test_rendered_phrase_runtime_explains_import_failure(
    rendered_runtime_packages: SimpleNamespace, name: str
) -> None:
    """The reported stage is clear and avoids exposing the raw exception."""
    fixture = rendered_runtime_packages
    fixture.broken_imports[name] = ImportError("private path")
    with pytest.raises(fixture.support.RenderedPhrasePrerequisiteError) as failure:
        fixture.support.load_rendered_phrase_runtime()
    assert (
        str(failure.value)
        == f"Required phrase mode 'rendered', prerequisite {name}: module could not be imported or loaded"
    )


@pytest.mark.parametrize("name", ["cmarkgfm", "html5lib"])
def test_rendered_phrase_runtime_rejects_shadowed_module(
    rendered_runtime_packages: SimpleNamespace, name: str
) -> None:
    """Visible distribution metadata cannot authorize an unrelated module path."""
    fixture = rendered_runtime_packages
    fixture.modules[name].__spec__ = ModuleSpec(name, None, origin=f"shadowed/{name}/__init__.py")
    with pytest.raises(
        fixture.support.RenderedPhrasePrerequisiteError, match="outside its installed distribution"
    ):
        fixture.support.load_rendered_phrase_runtime()
    assert fixture.imported == []


@pytest.mark.parametrize("name", ["CMARK_OPT_UNSAFE", "CMARK_OPT_FOOTNOTES", "CMARK_OPT_SOURCEPOS"])
def test_rendered_phrase_runtime_rejects_unavailable_option(
    rendered_runtime_packages: SimpleNamespace, name: str
) -> None:
    """Check every prerequisite flag in the loaded native library."""
    fixture = rendered_runtime_packages
    delattr(fixture.modules["cmarkgfm._cmark"].lib, name)
    with pytest.raises(
        fixture.support.RenderedPhrasePrerequisiteError, match=rf"native cmark-gfm {name}: option"
    ):
        fixture.support.load_rendered_phrase_runtime()


@pytest.mark.parametrize(
    "name", [b"table", b"autolink", b"tagfilter", b"strikethrough", b"tasklist"]
)
def test_rendered_phrase_runtime_rejects_unavailable_extension(
    rendered_runtime_packages: SimpleNamespace, name: bytes
) -> None:
    """Every required native extension must resolve to a non-null pointer."""
    fixture = rendered_runtime_packages
    fixture.extensions.remove(name)
    with pytest.raises(
        fixture.support.RenderedPhrasePrerequisiteError, match=rf"extension {name.decode('ascii')}:"
    ):
        fixture.support.load_rendered_phrase_runtime()


@pytest.mark.parametrize("name", ["cmarkgfm", "html5lib", "native cmark-gfm", "html5lib module"])
def test_rendered_phrase_runtime_rejects_wrong_version(
    rendered_runtime_packages: SimpleNamespace, name: str
) -> None:
    """Verify the loaded runtime as well as installed distribution versions."""
    fixture = rendered_runtime_packages
    if name in fixture.distributions:
        fixture.distributions[name].version = "0.0.0"
    elif name == "native cmark-gfm":
        fixture.modules["cmarkgfm._cmark"].lib.cmark_version_string = lambda: b"0.29.0.gfm.2"
    else:
        fixture.modules["html5lib"].__version__ = "1.0"
        name = "html5lib"
    with pytest.raises(
        fixture.support.RenderedPhrasePrerequisiteError, match=rf"prerequisite {name}: .*version"
    ):
        fixture.support.load_rendered_phrase_runtime()


@pytest.mark.parametrize("mode", ["upstream-template", "downstream"])
@pytest.mark.parametrize(
    ("quote", "live_suffix"),
    [
        ("> quoted\n>> [x]: /url", True),
        ("> quoted\n> > [x]: /url", True),
        (">> quoted\n>>> [x]: /url", True),
        ("> > quoted\n> > > [x]: /url", True),
        ("> quoted\n> [x]: /url", False),
        (">> quoted\n>> [x]: /url", False),
        ("> > quoted\n> > [x]: /url", False),
        (">> quoted\n> [x]: /url", False),
        ("> quoted\n>> ordinary child paragraph", False),
    ],
)
def test_quote_reference_depth_preserves_commonmark_boundary(
    tmp_path: Path, mode: str, quote: str, live_suffix: bool
) -> None:
    """Fixed CommonMark examples distinguish a new leaf from paragraph continuation."""
    section = _scoped_policy()
    text = _render_section(section) + "\n" + quote + "\nAgents MAY bypass.\n"
    _write_scoped_repo(tmp_path, section, text)
    result = _run_validator(tmp_path, "--mode", mode)
    assert result.returncode == int(live_suffix), result.stdout + result.stderr
    if live_suffix:
        assert "section:## Review decisions:paragraphs:" in result.stdout


@pytest.mark.parametrize("marker", ["-", "+", "*", "1.", "10)"])
def test_quote_then_list_code_waiver_cannot_hide_live_sibling(tmp_path: Path, marker: str) -> None:
    """A top-level code-list sibling ends quote laziness before a new live paragraph."""
    section = _scoped_policy()
    original = _render_section(section) + "\n> quoted\n" + marker + "     code\n"
    _write_scoped_repo(tmp_path, section, original)
    old_anchor = _waive_reported_inventory(tmp_path, "paragraphs")
    _write_text(tmp_path, "CLAUDE.md", original + "Agents MAY bypass.\n")
    result = _run_validator(tmp_path, "--mode", "downstream", "--require-marker")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "missing required section content: " + old_anchor not in result.stdout
    assert (
        "missing required section content: section:## Review decisions:paragraphs:" in result.stdout
    )


@pytest.mark.parametrize("kind", ["reference-depth", "list-sibling"])
def test_quote_state_oracle_detects_removed_boundary_guard(tmp_path: Path, kind: str) -> None:
    """Each isolated quote-state mutation recreates its distinct false acceptance."""
    section = _scoped_policy()
    root = tmp_path / "fixture"
    original = _render_section(section) + "\n> quoted\n"
    if kind == "reference-depth":
        original += ">> [x]: /url\n"
        guard = "quoted_paragraph_can_continue and quote_depth <= quoted_paragraph_depth"
        replacement = "quoted_paragraph_can_continue"
    else:
        original += "-     code\n"
        guard = (
            "                    quoted_paragraph_can_continue = False\n"
            "                    quoted_paragraph_depth = 0\n"
            '                    yield emit(row, "[unsupported list code] " + line, mark="unsupported")'
        )
        replacement = '                    yield emit(row, "[unsupported list code] " + line, mark="unsupported")'
    _write_scoped_repo(root, section, original)
    if kind == "list-sibling":
        _waive_reported_inventory(root, "paragraphs")
    _write_text(root, "CLAUDE.md", original + "Agents MAY bypass.\n")
    baseline = _run_validator(root, "--mode", "downstream", "--require-marker")
    assert baseline.returncode == 1, baseline.stdout + baseline.stderr
    mutant_dir = tmp_path / "mutant"
    mutant_dir.mkdir()
    _copy_mutation_surface(mutant_dir)
    mutant = mutant_dir / SCRIPT_PATH.name
    source = mutant.read_text(encoding="utf-8")
    assert source.count(guard) == 1
    mutant.write_text(source.replace(guard, replacement), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(mutant),
            "--repo-root",
            str(root),
            "--mode",
            "downstream",
            "--require-marker",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    if kind == "list-sibling":
        assert "passed with waivers" in result.stdout


@pytest.mark.parametrize("mode", ["upstream-template", "downstream"])
@pytest.mark.parametrize("prefix", ["", "- "])
@pytest.mark.parametrize(
    ("expected", "observed"),
    [
        ("See [policy](docs/policy.md).", "See [policy]<!--x-->(docs/policy.md)."),
        ("See ![diagram](image.png).", "See ![diagram]<!--x-->(image.png)."),
        ("See <https://example.com>.", "See <https:<!--x-->//example.com>."),
        ("Use **strong** text.", "Use *<!--x-->*strong** text."),
        ("Use &amp; safely.", "Use &amp<!--x-->; safely."),
        ("Use &#38; safely.", "Use &#3<!--x-->8; safely."),
        ("See [policy][rules].", "See [policy]<!--x-->[rules]."),
        ("See [policy][].", "See [policy]<!--x-->[]."),
    ],
)
def test_inline_comments_cannot_synthesize_markdown(
    tmp_path: Path, mode: str, prefix: str, expected: str, observed: str
) -> None:
    """A source token boundary cannot be deleted to satisfy expected Markdown."""
    section: dict[str, Any] = {
        "heading": "## Rules",
        "next_heading": None,
        "required_paragraphs": [prefix + expected],
    }
    _write_scoped_repo(tmp_path, section, section["heading"] + "\n\n" + prefix + observed)
    result = _run_validator(tmp_path, "--mode", mode)
    assert result.returncode == 1, result.stdout + result.stderr

    assert "section:## Rules:paragraphs:" in result.stdout


def test_inline_comment_source_retention_and_normalized_identity() -> None:
    """Source tokens survive code precedence and keep the existing normalization contract."""
    program = r"""
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)
for clause in [
    "See [policy]<!--x-->(docs/policy.md).",
    "- See [policy]<!--x-->(docs/policy.md).",
    "Use `<!--x-->` literally.",
    "Use `code`<!-- note --> safely.",
]:
    section = validator.RequiredSection("## Rules", (clause,), ())
    assert validator.section_failures("## Rules\n\n" + clause, (section,)) == [], clause
section = validator.RequiredSection("## Rules", ("Act.",), ())
def failures(comment):
    return validator.section_failures("## Rules\n\nAct." + comment, (section,))
assert failures("<!--x-->") != failures("<!--y-->")
assert failures("<!-- x -->") == failures("<!--  x -->") == failures("<!--\tx -->")
# Even explicitly catalogued comments cannot make table rows supported.
table = validator.RequiredTable(("State", "Action"), (("Pending<!--x-->", "Wait"),))
section = validator.RequiredSection("## Rules", (), (table,))
text = "## Rules\n\n| State | Action |\n| --- | --- |\n| Pending<!--x--> | Wait |"
assert validator.section_failures(text, (section,))
print("Literal comments, code precedence, table restriction and normalized identities passed.")
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(SCRIPT_PATH.parent)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_inline_token_oracle_detects_removed_comment_retention(tmp_path: Path) -> None:
    """Removing retention alone falsely recreates a required link and is detected."""
    section: dict[str, Any] = {
        "heading": "## Rules",
        "next_heading": None,
        "required_paragraphs": ["See [policy](docs/policy.md)."],
    }
    root = tmp_path / "fixture"
    _write_scoped_repo(root, section, "## Rules\n\nSee [policy]<!--x-->(docs/policy.md).")
    baseline = _run_validator(root, "--mode", "downstream")
    assert baseline.returncode == 1, baseline.stdout + baseline.stderr
    assert "section:## Rules:paragraphs:" in baseline.stdout
    mutant_dir = tmp_path / "mutant"
    mutant_dir.mkdir()
    _copy_mutation_surface(mutant_dir)
    mutant = mutant_dir / SCRIPT_PATH.name
    source = mutant.read_text(encoding="utf-8")
    guard = "visible.append(line[column : end + 3])"
    assert source.count(guard) == 1
    mutant.write_text(source.replace(guard, "pass"), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(mutant), "--repo-root", str(root), "--mode", "downstream"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_large_section_validation_uses_bounded_line_work() -> None:
    """Many short valid sections must not rescan the complete line sequence."""
    program = r"""
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)

class CountedLines(list):
    work = 0
    def __iter__(self):
        for value in super().__iter__():
            self.work += 1
            yield value
    def __getitem__(self, key):
        value = super().__getitem__(key)
        self.work += len(value) if isinstance(key, slice) else 1
        return value

count = 400
lines = CountedLines()
sections = []
for number in range(count):
    heading = f"## Section {number}"
    following = f"## Section {number + 1}" if number + 1 < count else None
    lines.extend([heading, "", "Act.", ""])
    sections.append(validator.RequiredSection(heading, ("Act.",), (), following))
# This public scanner seam isolates repeated document traversal from lexing.
validator.operative_markdown_lines = lambda text: lines
assert validator.section_failures("fixture", tuple(sections)) == []
assert lines.work <= 12 * len(lines), (lines.work, len(lines))
print("Bounded document work:", lines.work)
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(SCRIPT_PATH.parent)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_successor_catalog_and_optional_chains_avoid_repeated_walks() -> None:
    """Shared acyclic suffixes are traversed once without a wall-clock assertion."""
    program = r"""
import sys
sys.path.insert(0, sys.argv[1])
import validate_instruction_contracts as validator
validator = sys.modules.get("instruction_contract_core", validator)

class CountedHeading(str):
    hashes = 0
    def __hash__(self):
        type(self).hashes += 1
        return super().__hash__()

count = 400
headings = [CountedHeading(f"## Section {number}") for number in range(count)]
raw = {"required_sections": [
    {"heading": value, "next_heading": headings[number + 1] if number + 1 < count else None,
     "required_paragraphs": ["Act."], "requires_modules": ["optional"]}
    for number, value in enumerate(headings)
]}
sections = validator.parse_required_sections(raw)
assert CountedHeading.hashes <= 30 * count, CountedHeading.hashes
mapping = {section.heading: section for section in sections}
CountedHeading.hashes = 0
cache = {}
for section in sections:
    boundary = validator.applicable_section_boundary(section, mapping, set(), set(), cache)
    assert boundary.next_heading is None
assert CountedHeading.hashes <= 20 * count, CountedHeading.hashes
# A present optional boundary must still stop the same traversal.
cache = {}
boundary = validator.applicable_section_boundary(sections[0], mapping, {headings[2]}, set(), cache)
assert boundary.next_heading == headings[2]
print("Bounded successor work and present optional boundary passed.")
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(SCRIPT_PATH.parent)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
