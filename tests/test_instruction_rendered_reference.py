"""Compare installed GFM and the actual rendered required-phrase caller."""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from tests._instruction_rendered_reference_recording import (
    installed_reference_runtime,
    observe_reference,
)
from tests._pytest_compat import pytest

pytestmark = pytest.mark.upstream_template_only

ROOT = Path(__file__).resolve().parents[1]
PHRASE = "garden notes"


@dataclass(frozen=True)
class Example:
    """An expected result specified independently of Markdown parsing."""

    source: str
    phrase: bool
    source_leg: bool
    rendered_leg: bool
    structural: bool = False
    heading: str = "## Stable"
    heading_present: bool = True
    phrase_text: str = PHRASE
    source_mark: str | None = None
    authored_tags: tuple[str, ...] = ()
    projected_header_lines: int = 0


@pytest.fixture
def core(monkeypatch: Any) -> Any:
    """Load the installed entry points' common anchor implementation."""
    monkeypatch.syspath_prepend(str(ROOT / ".github/scripts"))
    return importlib.import_module("instruction_contract_core")


@pytest.mark.parametrize("closer", ["---", "..."], ids=["dash", "dot"])
@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_rendered_fallback_uses_projected_metadata_and_original_body(
    core: Any,
    tmp_path: Path,
    monkeypatch: Any,
    closer: str,
    ending: str,
) -> None:
    """Exercise a live site in the rendered document with an ordinary metadata header."""
    support = core.support
    runtime = installed_reference_runtime(support, support.load_rendered_phrase_runtime)
    monkeypatch.setattr(support, "load_rendered_phrase_runtime", lambda: runtime)
    header = ending.join(("---", "title: Orchard café", closer, ""))
    body = ending.join(("", "## Stable", "", "[garden notes](garden.md)", ""))
    source = "\ufeff" + header + body
    (tmp_path / "AGENTS.md").write_bytes(source.encode("utf-8"))

    rendered: list[bytes] = []
    open_native = support.open_rendered_native_tree

    def record_open(runtime: Any, access: Any, raw: bytes) -> Any:
        rendered.append(raw)
        return open_native(runtime, access, raw)

    monkeypatch.setattr(support, "open_rendered_native_tree", record_open)
    assert "garden notes" not in core.required_anchor_inputs(source)[1]
    result = core.validate_contracts(
        mode="upstream-template",
        repo_root=tmp_path,
        contracts=(core.InstructionContract("AGENTS.md", (), ("## Stable",), ("garden notes",)),),
        required_phrase_mode="rendered",
    )
    assert not result.has_failures
    assert len(rendered) == 1
    body_at = len(("\ufeff" + header).encode("utf-8"))
    assert rendered[0][body_at:] == body.encode("utf-8")
    assert b"title" not in rendered[0][:body_at]
    observe_reference("case_verified")


@pytest.mark.parametrize(
    "metadata_line",
    ["note: <!--", "\x60\x60\x60", "note: \x60"],
    ids=["comment", "fence", "tick"],
)
@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_rendered_metadata_cannot_activate_body_scanner_state(
    core: Any, monkeypatch: Any, tmp_path: Path, metadata_line: str, ending: str
) -> None:
    """Excluded YAML metadata must not hide retained rendered body text."""
    support = core.support
    runtime = installed_reference_runtime(support, support.load_rendered_phrase_runtime)
    monkeypatch.setattr(support, "load_rendered_phrase_runtime", lambda: runtime)
    source = "\ufeff" + ending.join(
        ("---", metadata_line, "...", "", "[garden notes](garden.md)", "")
    )
    (tmp_path / "AGENTS.md").write_bytes(source.encode("utf-8"))
    assert "garden notes" not in core.required_anchor_inputs(source)[1]

    result = core.validate_contracts(
        mode="upstream-template",
        repo_root=tmp_path,
        contracts=(core.InstructionContract("AGENTS.md", (), (), ("garden notes",)),),
        required_phrase_mode="rendered",
    )

    assert not result.rendered_phrase_diagnostics
    assert not result.raw_html_findings
    assert not result.missing_anchors
    observe_reference("case_verified")


def test_rendered_html_pinned_builder_accepts_exact_fragment_limit(
    core: Any,
) -> None:
    """Exercise the pinned fragment scaffolding and preserve ElementTree outcomes."""
    from xml.etree.ElementTree import Comment, tostring

    support = core.support
    runtime = installed_reference_runtime(support, support.load_rendered_phrase_runtime)
    html = "<p>Garden <em>notes</em><!-- ordinary comment --></p>"
    root = support.parse_rendered_html_fragment(runtime.html5lib, html, maximum_nodes=4)
    assert len(list(root.iter())) == 4
    assert root[0][1].tag is Comment
    assert tostring(root[0], encoding="unicode") == html
    with pytest.raises(support.RenderedPhraseEvidenceError, match="node construction limit"):
        support.parse_rendered_html_fragment(runtime.html5lib, html, maximum_nodes=3)
    observe_reference("case_verified")


@pytest.mark.parametrize(
    ("rows", "kind", "expected"),
    [
        pytest.param(
            ("Plot | Count", "- | -", "Oak | Cedar"),
            "list",
            (("Plot | Count",), ("| -", "Oak | Cedar")),
            id="bare-bullet",
        ),
        pytest.param(
            ("Plot | Count", "- | x", "Oak | Cedar"),
            "list",
            (("Plot | Count",), ("| x", "Oak | Cedar")),
            id="invalid-delimiter",
        ),
        pytest.param(
            ("Plot | Count", "| - | - |", "Oak | Cedar"),
            "table",
            (("Plot",), ("Count",), ("Oak",), ("Cedar",)),
            id="framed-table",
        ),
        pytest.param(
            ("> Plot | Count", "> | - | - |", "> Oak | Cedar"),
            "table",
            (("Plot",), ("Count",), ("Oak",), ("Cedar",)),
            id="quote-table",
        ),
        pytest.param(
            ("- Plot | Count", "  | - | - |", "  Oak | Cedar"),
            "table",
            (("Plot",), ("Count",), ("Oak",), ("Cedar",)),
            id="list-table",
        ),
        pytest.param(
            ("> Orchard", "===", "Field notes"),
            "block_quote",
            (("Orchard", "===", "Field notes"),),
            id="lazy-underline",
        ),
        pytest.param(
            (">> Orchard", "> Field notes"),
            "block_quote",
            (("Orchard", "Field notes"),),
            id="partial-quote",
        ),
        pytest.param(
            ("> Orchard", "> > Field notes"),
            "block_quote",
            (("Orchard",), ("Field notes",)),
            id="explicit-quote",
        ),
        pytest.param(
            ("Orchard [^a].", "[^a]: Field notes."),
            "footnote_definition",
            (("Orchard [^a].",), ("Field notes.",)),
            id="adjacent-note",
        ),
        pytest.param(
            ("- Orchard", "***", "Field notes"),
            "thematic_break",
            (("Orchard",), ("***",), ("Field notes",)),
            id="thematic",
        ),
    ],
)
def test_authoring_block_boundaries_match_native_grammar(
    core: Any, rows: tuple[str, ...], kind: str, expected: tuple[tuple[str, ...], ...]
) -> None:
    """Correlate ordinary authoring spans with the actual pinned GFM block parser."""
    support = core.support
    runtime = installed_reference_runtime(support, support.load_rendered_phrase_runtime)
    source = "\n".join((*rows, ""))
    raw = source.encode()
    observe_reference("native_parse", bytes=len(raw))
    with support.open_rendered_native_tree(
        runtime, support.RenderedNativeTreeAccess(runtime), raw
    ) as tree:
        native_kinds = {node.kind for node in tree.nodes}
    assert kind in native_kinds
    if kind == "list":
        assert "table" not in native_kinds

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
    assert (
        tuple(
            tuple(text.strip() for _row, _offset, text in part)
            for span in spans
            for part in core.authoring_inline_spans(span, boundaries)
        )
        == expected
    )
    observe_reference("case_verified", native_kind=kind)


@pytest.mark.parametrize("depth", [32, 33])
@pytest.mark.parametrize("form", ["inline", "reference"])
def test_authoring_destination_depth_matches_native_grammar(
    core: Any, form: str, depth: int
) -> None:
    """Retain literal destinations beyond the native nesting limit in both forms."""
    support = core.support
    runtime = installed_reference_runtime(support, support.load_rendered_phrase_runtime)
    target = "orchard" + "(" * depth + "notes" + ")" * depth
    if form == "reference":
        definition = f"[Orchard]: {target}"
        source = f"{definition}\n\nRead [Orchard].\n"
        spans = [[(1, definition)]]
        candidate = bool(core.markdown_reference_definition_ends(spans, verify_labels=True))
        legacy = core.markdown_reference_definition_ends(spans)
    else:
        source = f"[Orchard]({target})"
        candidate = bool(
            core.markdown_link_candidates(source, [0], [len(source)], authoring_tokens=[])
        )
        legacy = core.markdown_link_candidates(source, [0], [len(source)])
    raw = source.encode()
    observe_reference("native_parse", bytes=len(raw))
    with support.open_rendered_native_tree(
        runtime, support.RenderedNativeTreeAccess(runtime), raw
    ) as tree:
        native = any(node.kind == "link" for node in tree.nodes)
    assert native is candidate is (depth == 32)
    assert legacy
    observe_reference("case_verified", has_link=native)


def expected_authoring_locations(example: Example) -> list[tuple[int, int, str]]:
    """Map explicitly selected fixture tags to one-based original text positions."""
    source = example.source.removeprefix("\ufeff")
    cursor = 0
    locations = []
    for tag in example.authored_tags:
        start = source.index(tag, cursor)
        before = re.split(r"\r\n?|\n", source[:start])
        locations.append((len(before), len(before[-1]) + 1, "raw-html"))
        cursor = start + len(tag)
    return locations


def verify_example(example: Example, core: Any, monkeypatch: Any, tmp_path: Path) -> None:
    """Distinguish the real report from its separately observed evidence legs."""
    phrase = example.phrase_text
    raw = example.source.encode("utf-8")
    physical_rows = tuple(
        match
        for match in re.finditer(rb"([^\r\n]*)(?:\r\n|\r|\n|$)", raw)
        if match.start() < len(raw)
    )
    expected_native = bytearray(raw)
    for index, physical in enumerate(physical_rows[: example.projected_header_lines]):
        start = physical.start()
        if index == 0 and raw.startswith(b"\xef\xbb\xbf"):
            start += 3
        expected_native[start : physical.end(1)] = b" " * (physical.end(1) - start)
    native_source = bytes(expected_native)
    (tmp_path / "AGENTS.md").write_bytes(raw)
    contracts = (core.InstructionContract("AGENTS.md", (), (example.heading,), (phrase,)),)
    structural = core.validate_contracts(mode="standalone", repo_root=tmp_path, contracts=contracts)
    authoring_expected = expected_authoring_locations(example)
    authoring_structural = [
        (item.line, item.column, item.kind) for item in structural.raw_html_findings
    ]
    assert authoring_structural == authoring_expected
    assert structural.has_failures == bool(structural.missing_anchors or authoring_expected)
    assert [(item.anchor_type, item.anchor) for item in structural.missing_anchors] == [
        *([] if example.heading_present else [("heading", example.heading)]),
        *([] if example.structural else [("phrase", phrase)]),
    ]

    if example.source_mark is not None:
        [marked] = core.read_policy_source(example.source, anchor_view=True)
        assert marked.mark == example.source_mark

    opened_sources: list[bytes] = []
    source_runs: list[bytes] = []
    rendered_text: list[str] = []
    renders: list[tuple[int, ...]] = []

    original_runtime = core.support.load_rendered_phrase_runtime
    original_open = core.support.open_rendered_native_tree
    original_render = core.support.render_native_unit_text
    original_source = core.eligible_rendered_source_runs

    def open_tree(runtime: Any, access: Any, source: bytes) -> Any:
        observe_reference("native_parse", bytes=len(source))
        opened_sources.append(source)
        return original_open(runtime, access, source)

    def render(tree: Any, indices: tuple[int, ...], **kwargs: Any) -> dict[int, str]:
        observe_reference("native_render", units=len(indices))
        renders.append(indices)
        result: dict[int, str] = original_render(tree, indices, **kwargs)
        rendered_text.extend(result.values())
        return result

    def source(tree_bytes: bytes, origins: Any, unit: Any) -> tuple[bytes, ...]:
        assert tree_bytes == native_source
        for span in unit.spans:
            row_index = span.line_number - 1
            assert row_index >= example.projected_header_lines
            assert (
                tree_bytes[span.source_start : span.source_end]
                == raw[span.source_start : span.source_end]
            )
            row = origins[row_index]
            physical = physical_rows[row_index]
            bom_length = 3 if row_index == 0 and raw.startswith(b"\xef\xbb\xbf") else 0
            assert row.line_number == span.line_number
            assert (row.line_start, row.body_start, row.body_end, row.line_end) == (
                physical.start(),
                physical.start() + bom_length,
                physical.end(1),
                physical.end(),
            )
            assert row.body_start <= span.source_start <= span.source_end <= row.body_end
        result: tuple[bytes, ...] = original_source(tree_bytes, origins, unit)
        source_runs.extend(result)
        return result

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, original_runtime),
    )
    monkeypatch.setattr(core.support, "open_rendered_native_tree", open_tree)
    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    monkeypatch.setattr(core, "eligible_rendered_source_runs", source)

    report = core.validate_contracts(
        mode="standalone",
        repo_root=tmp_path,
        contracts=contracts,
        required_phrase_mode="rendered",
    )
    assert not report.rendered_phrase_diagnostics
    authoring_rendered = [(item.line, item.column, item.kind) for item in report.raw_html_findings]
    assert authoring_rendered == authoring_expected
    assert report.has_failures == bool(report.missing_anchors or authoring_expected)
    assert [(item.anchor_type, item.anchor) for item in report.missing_anchors] == [
        *([] if example.heading_present else [("heading", example.heading)]),
        *([] if example.phrase else [("phrase", phrase)]),
    ]
    assert opened_sources == ([] if example.structural else [native_source])
    assert len(renders) == (0 if example.structural else 1)
    assert any(phrase.encode() in run for run in source_runs) is example.source_leg
    assert any(phrase in text for text in rendered_text) is example.rendered_leg
    observe_reference(
        "case_verified",
        structural_hit=example.structural,
        phrase_hit=example.phrase,
        required_heading_hit=example.heading_present,
        source_leg_hit=example.source_leg,
        rendered_leg_hit=example.rendered_leg,
        render_count=len(renders),
        source_mark=example.source_mark,
        authoring_locations=[
            {"line": line, "column": column, "kind": kind}
            for line, column, kind in authoring_rendered
        ],
        authoring_passed=not authoring_rendered,
    )


@pytest.mark.parametrize(
    "example",
    [
        pytest.param(
            Example("## Stable\n\n[garden notes](u)\n", True, True, True),
            id="visible-label",
        ),
        pytest.param(
            Example(
                "## Stable\n\n[garden&#32;notes](u 'garden notes')\n",
                False,
                False,
                True,
            ),
            id="title",
        ),
        pytest.param(
            Example("## Stable\n\n![garden notes](u)\n", False, False, False),
            id="image-alt",
        ),
        pytest.param(
            Example(
                "## Stable\n\n[garden&#32;notes][garden notes]\n\n[garden notes]: u\n",
                False,
                False,
                True,
            ),
            id="reference-key",
        ),
        pytest.param(Example("## Stable\n\n> garden notes\n", False, False, False), id="quote"),
        pytest.param(
            Example("## Stable\n\n- [garden](u)\n- [notes](u)\n", False, False, False),
            id="separate-items",
        ),
        pytest.param(
            Example("## Stable\n\n| garden | notes |\n| --- | --- |\n", False, False, False),
            id="separate-cells",
        ),
        pytest.param(
            Example("## Stable\n\ngarden notes\n", True, False, False, structural=True),
            id="ordinary-structural",
        ),
        pytest.param(
            Example(
                "## [garden notes](u)\n",
                True,
                True,
                True,
                heading="## garden notes",
                heading_present=False,
            ),
            id="formatted-heading",
        ),
    ],
)
def test_reference_content_units(
    example: Example, core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Reach real production results for each independent unit boundary."""
    verify_example(example, core, monkeypatch, tmp_path)


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["plain", "bom"])
@pytest.mark.parametrize(
    "body",
    [
        "[garden notes](u)",
        "- [garden notes](u)",
        "1. [garden notes](u)",
        "## [garden notes](u) ###",
    ],
    ids=["paragraph", "bullet", "ordered", "atx"],
)
def test_reference_generated_coordinates(
    body: str,
    bom: str,
    ending: str,
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """Generate every physical encoding for paragraph, list and heading units."""
    text = bom + ending.join(("## Stable", "", body, ""))
    verify_example(Example(text, True, True, True), core, monkeypatch, tmp_path)


@pytest.mark.parametrize(
    "example",
    [
        pytest.param(
            Example(
                "## garden notes ###\n",
                True,
                False,
                False,
                structural=True,
                heading="## garden notes ###",
            ),
            id="literal-closing-markers",
        ),
        pytest.param(
            Example(
                "## garden notes ###\n",
                False,
                False,
                False,
                heading="## garden notes",
                heading_present=False,
                phrase_text="garden notes ###",
            ),
            id="exclude-closing-markers-from-rendered-phrase",
        ),
        pytest.param(
            Example(
                "## garden notes# < 2\n",
                True,
                True,
                True,
                heading="## garden notes# < 2",
                phrase_text="garden notes#",
            ),
            id="keep-unseparated-hash",
        ),
        pytest.param(
            Example(
                "##\t[garden notes](u)\t###\n",
                True,
                True,
                True,
                heading="## garden notes",
                heading_present=False,
            ),
            id="tab-separators",
        ),
        pytest.param(
            Example(
                "####### [garden notes](u)\n",
                True,
                True,
                True,
                heading="###### garden notes",
                heading_present=False,
            ),
            id="excess-opening-depth",
        ),
        pytest.param(
            Example(
                '## [garden&#32;notes](u "garden notes")\n',
                False,
                False,
                True,
                heading="## garden notes",
                heading_present=False,
            ),
            id="double-quoted-heading-title",
        ),
        pytest.param(
            Example(
                "## [garden&#32;notes](u 'garden notes')\n",
                False,
                False,
                True,
                heading="## garden notes",
                heading_present=False,
            ),
            id="single-quoted-heading-title",
        ),
        pytest.param(
            Example(
                "## [garden&#32;notes](u (garden notes))\n",
                False,
                False,
                True,
                heading="## garden notes",
                heading_present=False,
            ),
            id="parenthesized-heading-title",
        ),
        pytest.param(
            Example(
                "## [garden&#32;notes](<garden notes>)\n",
                False,
                False,
                True,
                heading="## garden notes",
                heading_present=False,
            ),
            id="heading-link-destination",
        ),
    ],
)
def test_reference_heading_delimiters(
    example: Example, core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Check the phrase and the independent literal heading identity."""
    verify_example(example, core, monkeypatch, tmp_path)


@pytest.mark.parametrize(
    "example",
    [
        pytest.param(
            Example("## Stable\n\n| [garden notes](u) |\n| --- |\n", True, True, True),
            id="retained-table-heading-cell",
        ),
        pytest.param(
            Example(
                "## Stable\n\n| crop |\n| --- |\n| [garden notes](u) |\n",
                True,
                True,
                True,
            ),
            id="retained-table-body-cell",
        ),
        pytest.param(
            Example(
                "## Stable\n\n| crop |\n| --- |\n| kale | [garden notes](u) |\n",
                False,
                False,
                False,
            ),
            id="table-overflow-cell",
        ),
        pytest.param(
            Example(
                "## Stable\n\n| crop |\n| --- |\n| garden |\n| notes |\n",
                False,
                False,
                False,
                phrase_text="garden\nnotes",
            ),
            id="separate-table-rows",
        ),
        pytest.param(
            Example(
                "---\nlabel: garden notes\n---\n\n## Stable\n",
                False,
                False,
                False,
                projected_header_lines=3,
            ),
            id="front-matter-only",
        ),
        pytest.param(
            Example(
                "---\nlabel: garden notes\n---\n\n## Stable\n\n[garden notes](u)\n",
                True,
                True,
                True,
                projected_header_lines=3,
            ),
            id="body-after-front-matter",
        ),
        pytest.param(
            Example("## Stable\n\n<!-- garden notes -->\n", False, False, False),
            id="comment-only",
        ),
        pytest.param(
            Example("## Stable\n\n[gar<!-- ordinary -->den notes](u)\n", False, False, True),
            id="comment-gap",
        ),
        pytest.param(
            Example(
                "## Stable\n\n```markdown\n[garden notes](u)\n```\n",
                False,
                False,
                False,
            ),
            id="fenced-example",
        ),
        pytest.param(
            Example("## Stable\n\n    [garden notes](u)\n", False, False, False),
            id="indented-example",
        ),
        pytest.param(
            Example(
                "## Stable\n\n\t## garden notes\n",
                False,
                False,
                False,
                heading="## garden notes",
                heading_present=False,
            ),
            id="tab-indented-heading-example",
        ),
        pytest.param(
            Example(
                "## [garden notes](u) <!-- a -- b -->\n",
                False,
                False,
                False,
                heading="## [garden notes](u) <!-- a -- b -->",
                heading_present=False,
                source_mark="unsupported",
            ),
            id="unsupported-inline-mark",
        ),
        pytest.param(
            Example("## Stable\n\n[garden notes]: u\n", False, False, False),
            id="reference-definition-only",
        ),
        pytest.param(
            Example("## Stable\n\n> > [garden notes](u)\n", False, False, False),
            id="nested-quote",
        ),
        pytest.param(
            Example("## Stable\n\n> Notebook\n[garden notes](u)\n", False, False, False),
            id="lazy-quote",
        ),
        pytest.param(
            Example("## Stable\n\nCheck 1 < 2 in garden notes.\n", True, True, True),
            id="ordinary-less-than",
        ),
        pytest.param(
            Example(r"Look at \> garden notes < 2." + "\n\n## Stable\n", True, True, True),
            id="escaped-greater-than",
        ),
        pytest.param(
            Example(
                "## Stable\n\n[garden &amp; notes](u)\n\n[garden &amp;amp; notes](u)\n",
                False,
                True,
                True,
                phrase_text="garden &amp; notes",
            ),
            id="two-independent-entity-witnesses",
        ),
    ],
)
def test_reference_source_eligibility(
    example: Example, core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Require both text legs and the original coordinates of the same content unit."""
    verify_example(example, core, monkeypatch, tmp_path)


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["plain", "bom"])
@pytest.mark.parametrize(
    ("body", "phrase", "source_leg", "rendered_leg"),
    [
        pytest.param("[garden\nnotes](u)", "garden\nnotes", True, True, id="soft-break"),
        pytest.param("[garden  \nnotes](u)", "garden\nnotes", False, True, id="space-hard-break"),
        pytest.param("[garden\\\nnotes](u)", "garden\nnotes", False, True, id="escape-hard-break"),
        pytest.param(
            "[garden<!-- ordinary -->\nnotes](u)",
            "garden\nnotes",
            False,
            True,
            id="comment-before-break",
        ),
        pytest.param("[garden  notes](u)", "garden  notes", True, True, id="literal-double-space"),
        pytest.param(
            "[garden\u00a0notes](u)",
            "garden notes",
            False,
            False,
            id="nbsp-is-distinct",
        ),
        pytest.param("[garden\u00a0notes](u)", "garden\u00a0notes", True, True, id="literal-nbsp"),
        pytest.param("[Garden notes](u)", "garden notes", False, False, id="case-sensitive"),
    ],
)
def test_reference_literal_physical_rows(
    body: str,
    phrase: str,
    source_leg: bool,
    rendered_leg: bool,
    bom: str,
    ending: str,
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """Compare distinct physical encodings while preserving the configured literal."""
    text = bom + ("## Stable\n\n" + body + "\n").replace("\n", ending)
    example = Example(
        text, source_leg and rendered_leg, source_leg, rendered_leg, phrase_text=phrase
    )
    verify_example(example, core, monkeypatch, tmp_path)


@pytest.mark.parametrize(
    ("fault", "diagnostic"),
    [
        ("missing-row", "Inconsistent policy source at physical line 3."),
        ("extra-row", "Policy source has records outside its physical lines."),
        ("changed-row", "Inconsistent policy source at physical line 3."),
        ("bad-span", "Invalid policy source span at physical line 3."),
    ],
    ids=["missing-row", "extra-row", "changed-row", "bad-span"],
)
def test_reference_rejects_inconsistent_source_rows(
    fault: str,
    diagnostic: str,
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """Run real runtime preflight and reject corrupted source before native evaluation."""
    text = "## Stable\n\n[garden notes](u)\n"
    raw = text.encode("utf-8")
    (tmp_path / "AGENTS.md").write_bytes(raw)
    contracts = (core.InstructionContract("AGENTS.md", (), ("## Stable",), (PHRASE,)),)
    original_runtime = core.support.load_rendered_phrase_runtime
    original_rows = core.iter_policy_source

    def corrupt_rows(*args: Any, **kwargs: Any) -> Iterator[Any]:
        rows = list(original_rows(*args, **kwargs))
        if not kwargs.get("capture_origins"):
            yield from rows
            return
        assert len(rows) == 3
        last = rows[-1]
        replacements = {
            "missing-row": [],
            "extra-row": [last, replace(last, line_number=4)],
            "changed-row": [replace(last, source="unrelated notes")],
            "bad-span": [replace(last, kept_columns=((0, len(last.source) + 1),))],
        }
        yield from rows[:-1]
        yield from replacements[fault]

    def unexpected_parser(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("Incomplete origin evidence reached native parsing")

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, original_runtime),
    )
    monkeypatch.setattr(core, "iter_policy_source", corrupt_rows)
    monkeypatch.setattr(core.support, "open_rendered_native_tree", unexpected_parser)
    report = core.validate_contracts(
        mode="standalone",
        repo_root=tmp_path,
        contracts=contracts,
        required_phrase_mode="rendered",
    )
    assert report.has_failures and not report.missing_anchors
    assert report.rendered_phrase_diagnostics == (
        core.RenderedPhraseDiagnostic(
            "AGENTS.md",
            "Required phrase mode 'rendered', native evidence: " + diagnostic,
        ),
    )
    observe_reference("case_verified", render_count=0, diagnostic=diagnostic)


@pytest.mark.parametrize(
    ("source", "selected", "original", "found"),
    [
        (
            b"\xef\xbb\xbf---\r\nkey: caf\xc3\xa9\r\n---\r\n\r\n[garden notes](v).\r\n",
            b"\n\n\n\n[garden notes](v).\r\n",
            b"\xef\xbb\xbf   \r\n          \r\n   \r\n\r\n[garden notes](v).\r\n",
            True,
        ),
        (
            b"---\xc2\xa0\n\n[ref garden notes]: /old\n\nCut ---\n\nVisit [Map][ref garden notes].\n",
            b"\n\n\n\n\n\nVisit [Map][ref garden notes].\n",
            b"---\xc2\xa0\n\n[ref garden notes]: /old\n\nCut ---\n\nVisit [Map][ref garden notes].\n",
            False,
        ),
        (
            b"---\nkey: note\n---\n\n[winter notes](v).\n",
            b"\n\n\n\n[winter notes](v).\n",
            None,
            False,
        ),
    ],
)
def test_reference_claude_loaded_phrase_preserves_original_geometry(
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
    source: bytes,
    selected: bytes,
    original: bytes | None,
    found: bool,
) -> None:
    """Check the actual validator, with only the selected native view rendered."""
    (tmp_path / "CLAUDE.md").write_bytes(source)
    contracts = (core.InstructionContract("CLAUDE.md", (), (), (PHRASE,)),)
    native_runtime = core.support.load_rendered_phrase_runtime
    native_open = core.support.open_rendered_native_tree
    native_render = core.support.render_native_unit_text
    reads: list[bytes] = []
    renders: list[bytes] = []

    def open_tree(runtime: Any, access: Any, raw: bytes) -> Any:
        observe_reference("native_parse", bytes=len(raw))
        reads.append(raw)
        return native_open(runtime, access, raw)

    def render(tree: Any, *args: Any, **kwargs: Any) -> Any:
        observe_reference("native_render", units=len(args[0]))
        renders.append(tree.source_bytes)
        return native_render(tree, *args, **kwargs)

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    monkeypatch.setattr(core.support, "open_rendered_native_tree", open_tree)
    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    report = core.validate_contracts(
        mode="standalone", repo_root=tmp_path, contracts=contracts, required_phrase_mode="rendered"
    )
    assert reads == ([selected] if original is None else [selected, original])
    assert renders == [selected]
    assert not report.rendered_phrase_diagnostics and not report.raw_html_findings
    assert [(item.anchor_type, item.anchor) for item in report.missing_anchors] == (
        [] if found else [("phrase", PHRASE)]
    )
    assert report.warnings.count("Claude frontmatter was removed from 'CLAUDE.md'.") == 1
    observe_reference("case_verified", render_count=1, found=found)


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize(
    ("bom", "body"),
    [
        ("", "## Stable\n\nGarden instructions."),
        ("\ufeff", "## Stable\n\nGarden <!-- note --> instructions."),
        ("\ufeff", "## Stable\n\n- Orchard\n  - Volunteer notes"),
        ("", "<textarea></textarea>\n\n## Stable"),
    ],
)
def test_claude_anchor_origin_reuse_matches_fresh_classification(
    core: Any, ending: str, bom: str, body: str
) -> None:
    """Preserve heading and phrase views when reusing verified original and selected rows."""
    header = "---\u00a0\n\nArchive notes\n\nCut ---\n\n"
    if ending == "\r":
        header = "---\u00a0\n\nArchive notes\rOther record\n\nCut ---\r\n\r\n"
    else:
        header = header.replace("\n", ending)
    source = bom + header + (body + "\n").replace("\n", ending)
    loaded = core.support.prepare_claude_import_source(source)
    assert loaded.frontmatter_end is not None
    consumed = source.removeprefix("\ufeff")[: loaded.frontmatter_end]
    row_offset = consumed.count("\r") - consumed.count("\r\n")
    original = source.replace("\r\n", "\n").replace("\r", "\n")
    original_origins = core.capture_reusable_anchor_origins(source)
    selected_origins = core.capture_reusable_anchor_origins(loaded.text)
    assert original_origins is not None and selected_origins is not None
    expected = core.required_anchor_inputs(
        loaded.text, original=original, original_row_offset=row_offset
    )
    actual = core.required_anchor_inputs(
        loaded.text,
        original=original,
        original_row_offset=row_offset,
        captured_original=original_origins,
        captured_selected=selected_origins,
    )
    assert actual == expected


def test_claude_rendered_phrase_miss_requires_selected_native_view(
    core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Bypassing only the selected renderer changes only its required-phrase result."""
    source = "---\u00a0\n\n[garden notes](garden.md)\n\nCut ---\n\n## Stable\n"
    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    sibling = "## Required sibling"
    contracts = (core.InstructionContract("CLAUDE.md", (), ("## Stable", sibling), (PHRASE,)),)
    native_runtime = core.support.load_rendered_phrase_runtime
    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    assert PHRASE not in core.required_anchor_inputs(source)[1]

    def validate() -> Any:
        return core.validate_contracts(
            mode="standalone",
            repo_root=tmp_path,
            contracts=contracts,
            required_phrase_mode="rendered",
        )

    observed = validate()
    assert [(item.anchor_type, item.anchor) for item in observed.missing_anchors] == [
        ("heading", sibling),
        ("phrase", PHRASE),
    ]
    assert not observed.rendered_phrase_diagnostics

    def original_view_only(
        runtime: Any,
        access: Any,
        text: str,
        _loaded: Any,
        phrases: tuple[str, ...],
        *,
        maximum_comparison_bytes: int,
        **_captured: Any,
    ) -> tuple[frozenset[str], frozenset[str]]:
        projected, header_rows = core.rendered_phrase_source(text)
        origins = core.read_policy_source_origins(text, excluded_header_lines=header_rows)
        with core.support.open_rendered_native_tree(runtime, access, projected) as tree:
            units = core.verified_rendered_policy_units(tree, origins)
            matches = core.match_verified_rendered_phrases(
                tree, origins, units, phrases, "", maximum_comparison_bytes=maximum_comparison_bytes
            )
        return frozenset(matches), frozenset()

    monkeypatch.setattr(core, "match_claude_rendered_phrases", original_view_only)
    bypassed = validate()
    assert bypassed.has_failures
    assert [(item.anchor_type, item.anchor) for item in bypassed.missing_anchors] == [
        ("heading", sibling)
    ]
    assert bypassed.warnings == observed.warnings
    assert bypassed.raw_html_findings == observed.raw_html_findings
    assert bypassed.applied_waivers == observed.applied_waivers


@pytest.mark.parametrize(
    "fault",
    [
        "AssertionError",
        "AttributeError",
        "MemoryError",
        "RuntimeError",
        "TypeError",
        "ValueError",
        "node-limit",
        "byte-limit",
        "no-budget",
    ],
)
def test_original_nested_reference_fragment_failure_is_local(
    core: Any, monkeypatch: Any, fault: str
) -> None:
    """A failed fragment cannot contribute proof and its work is charged once."""
    runtime = installed_reference_runtime(core.support, core.support.load_rendered_phrase_runtime)
    fragment = "<p>Garden <em>notes</em>.</p>"
    projection_calls: list[int] = []
    parser_calls: list[int] = []

    def project(*_args: Any) -> tuple[str, int, dict[int, Any]]:
        projection_calls.append(1)
        return fragment, 0, {}

    production_parse = core.support.parse_rendered_html_fragment

    def parse(parser: Any, source: str, *, maximum_nodes: int) -> Any:
        parser_calls.append(maximum_nodes)
        assert source == fragment
        if fault == "node-limit":
            return production_parse(parser, source, maximum_nodes=1)
        failure = {
            "AssertionError": AssertionError,
            "AttributeError": AttributeError,
            "MemoryError": MemoryError,
            "RuntimeError": RuntimeError,
            "TypeError": TypeError,
            "ValueError": ValueError,
        }[fault]
        raise failure("Injected fixture failure")

    monkeypatch.setattr(core, "project_original_nested_anchors", project)
    monkeypatch.setattr(core.support, "parse_rendered_html_fragment", parse)
    budget = {"no-budget": 0, "byte-limit": len(fragment) - 1}.get(fault, len(fragment))
    proof, cost = core.prove_original_nested_reference_visibility(
        runtime, None, 1, {2}, {}, remaining_bytes=budget
    )
    assert proof is None
    assert cost == (0 if fault == "no-budget" else len(fragment))
    assert len(projection_calls) == int(fault != "no-budget")
    assert len(parser_calls) == int(fault not in {"no-budget", "byte-limit"})


@pytest.mark.parametrize("has_visible_reference", [False, True])
def test_reference_claude_loaded_footnote_keeps_original_visibility(
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
    has_visible_reference: bool,
) -> None:
    """The removed opener cannot make an originally hidden reference eligible."""
    first = "A <span hidden>before---Note.[^n]</span>."
    extra = "\n\nSeparately visible.[^n]" if has_visible_reference else ""
    source = f"---\u00a0\n\n{first}{extra}\n\n[^n]: Visit [garden notes](v).\n"
    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    contracts = (core.InstructionContract("CLAUDE.md", (), (), (PHRASE,)),)
    native_runtime = core.support.load_rendered_phrase_runtime
    native_render = core.support.render_native_unit_text
    rendered: list[bytes] = []

    def render(tree: Any, *args: Any, **kwargs: Any) -> Any:
        observe_reference("native_render", units=len(args[0]))
        rendered.append(tree.source_bytes)
        return native_render(tree, *args, **kwargs)

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    report = core.validate_contracts(
        mode="standalone", repo_root=tmp_path, contracts=contracts, required_phrase_mode="rendered"
    )
    assert rendered == [
        f"\n\nNote.[^n]</span>.{extra}\n\n[^n]: Visit [garden notes](v).\n".encode()
    ]
    assert not report.rendered_phrase_diagnostics
    assert [(item.anchor_type, item.anchor) for item in report.missing_anchors] == (
        [] if has_visible_reference else [("phrase", PHRASE)]
    )
    assert [(row.line, row.column) for row in report.raw_html_findings] == [
        (3, 3),
        (3, first.index("</span>") + 1),
    ]
    observe_reference("case_verified", render_count=1, found=has_visible_reference)


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("blank", ["", " \t"], ids=["empty-row", "whitespace-row"])
def test_reference_claude_loaded_phrase_accepts_equivalent_rendered_link_label(
    core: Any, monkeypatch: Any, tmp_path: Path, ending: str, blank: str
) -> None:
    """Keep the rendered phrase when both views retain the same Markdown body."""
    support = core.support
    runtime = installed_reference_runtime(support, support.load_rendered_phrase_runtime)
    monkeypatch.setattr(support, "load_rendered_phrase_runtime", lambda: runtime)
    document = "Keep the [garden notes <https://example.com>](guide.md)." + ending
    metadata = ending.join(("---", "title: Orchard", "---", blank, ""))
    contract = core.InstructionContract("CLAUDE.md", (), (), (PHRASE,))
    warning = "Claude frontmatter was removed from 'CLAUDE.md'."
    for prefix in ("", metadata):
        (tmp_path / "CLAUDE.md").write_bytes((prefix + document).encode("utf-8"))
        report = core.validate_contracts(
            mode="standalone",
            repo_root=tmp_path,
            contracts=(contract,),
            required_phrase_mode="rendered",
        )
        assert not report.missing_anchors
        assert not report.rendered_phrase_diagnostics
        assert not report.raw_html_findings
        assert report.warnings.count(warning) == bool(prefix)


def test_reference_claude_loaded_table_ignores_projected_metadata(
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """Projected metadata cannot change body structure or erase an independent miss."""
    source = (
        "---\n\na: |\n  <table hidden>\n\n...\n\nCut ---\n\n"
        "## [Heading marker](v)\n\n"
        "- Visit [List marker](v) here.[^edge]\n\n"
        "| Field | Value |\n| --- | --- |\n| A | [Cell marker](v) |\n\n"
        "After [Tail marker](v).\n\n"
        "[^edge]: [Foot marker](v).\n"
    )
    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    contracts = (
        core.InstructionContract(
            "CLAUDE.md", (), (), ("List marker", "Missing rule", "Tail marker")
        ),
    )
    native_runtime = core.support.load_rendered_phrase_runtime
    native_render = core.support.render_native_unit_text
    render_count = 0

    def render(tree: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal render_count
        render_count += 1
        observe_reference("native_render", units=len(args[0]))
        return native_render(tree, *args, **kwargs)

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    report = core.validate_contracts(
        mode="standalone", repo_root=tmp_path, contracts=contracts, required_phrase_mode="rendered"
    )
    assert render_count == 1 and not report.raw_html_findings
    assert [(item.anchor_type, item.anchor) for item in report.missing_anchors] == [
        ("phrase", "Missing rule"),
    ]
    assert not report.rendered_phrase_diagnostics
    observe_reference("case_verified", render_count=1)


@pytest.mark.parametrize(
    ("link", "suffix", "unverified"),
    [
        ("[map ---A[^n]](v)", "", False),
        ("[map ---A[^n] and more.[^n]](v)", "", False),
        ("[map *before---A[^n] after*](v).", "", True),
        ("[map *before---A[^n] after*](v).", "\n\nSeparately visible.[^n]", False),
    ],
)
def test_reference_claude_preserves_repaired_original_footnotes(
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
    link: str,
    suffix: str,
    unverified: bool,
) -> None:
    """Original nested anchors require verified ownership or a separate visible path."""
    source = f"---\u00a0\n\n{link}{suffix}\n\n[^n]: Visit [garden notes](v).\n"
    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    contracts = (core.InstructionContract("CLAUDE.md", (), (), (PHRASE,)),)
    native_runtime = core.support.load_rendered_phrase_runtime
    native_render = core.support.render_native_unit_text
    renders: list[bytes] = []

    def render(tree: Any, *args: Any, **kwargs: Any) -> Any:
        renders.append(tree.source_bytes)
        observe_reference("native_render", units=len(args[0]))
        return native_render(tree, *args, **kwargs)

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    report = core.validate_contracts(
        mode="standalone", repo_root=tmp_path, contracts=contracts, required_phrase_mode="rendered"
    )
    selected = "\n\n" + source.split("---", 2)[-1]
    assert renders == [selected.encode("utf-8")]
    assert not report.missing_anchors and not report.raw_html_findings
    assert bool(report.rendered_phrase_diagnostics) is unverified
    assert report.has_failures is unverified
    if unverified:
        (diagnostic,) = report.rendered_phrase_diagnostics
        assert "original HTML placement cannot be verified" in diagnostic.message
    observe_reference("case_verified", render_count=1, unverified=unverified)


@pytest.mark.parametrize("plain", [False, True], ids=["rendered-fallback", "structural-hit"])
def test_reference_alternate_metadata_keeps_structural_and_rendered_routes(
    core: Any, monkeypatch: Any, tmp_path: Path, plain: bool
) -> None:
    """Open the pinned parser only for a structural miss after alternate metadata."""
    path = ".github/decision-making-stakeholders.md"
    header_phrase = f"Visit {PHRASE}."
    body = header_phrase if plain else "Visit [garden notes](v)."
    metadata = f"---\r\ntitle: Notes\r\r{header_phrase}\r...\n"
    source = f"\ufeff{metadata}\n{body}\r\n"
    file = tmp_path / path
    file.parent.mkdir()
    file.write_bytes(source.encode("utf-8"))
    contracts = (core.InstructionContract(path, (), (), (PHRASE,)),)
    native_runtime = core.support.load_rendered_phrase_runtime
    native_open = core.support.open_rendered_native_tree
    opened: list[bytes] = []

    def open_tree(runtime: Any, access: Any, raw: bytes) -> Any:
        opened.append(raw)
        observe_reference("native_parse", bytes=len(raw))
        return native_open(runtime, access, raw)

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    monkeypatch.setattr(core.support, "open_rendered_native_tree", open_tree)
    report = core.validate_contracts(
        mode="standalone", repo_root=tmp_path, contracts=contracts, required_phrase_mode="rendered"
    )
    assert not report.missing_anchors and not report.rendered_phrase_diagnostics
    blank_phrase = " " * len(header_phrase)
    expected = f"\ufeff   \r\n            \r\r{blank_phrase}\r   \n\n{body}\r\n".encode()
    assert opened == ([] if plain else [expected])
    observe_reference("case_verified", render_count=len(opened), structural=plain)


@pytest.mark.parametrize("plain", [False, True])
@pytest.mark.parametrize("corrupt_capture", [False, True])
def test_reference_claude_reuses_rows_and_preserves_structural_fast_path(
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
    plain: bool,
    corrupt_capture: bool,
) -> None:
    """A failed optional row capture affects only a phrase that needs rendering."""
    body = "Visit garden notes." if plain else "Visit [garden notes](v)."
    source = f"---\u00a0\n\nCut ---\r\n\r\n{body}\r\n"
    selected = f"\n\n\n\n{body}\r\n"
    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    contracts = (core.InstructionContract("CLAUDE.md", (), (), (PHRASE,)),)
    native_runtime = core.support.load_rendered_phrase_runtime
    native_open = core.support.open_rendered_native_tree
    native_render = core.support.render_native_unit_text
    read = core.read_policy_source_origins
    origins: list[str] = []
    opened: list[bytes] = []
    renders: list[bytes] = []

    def capture(text: str) -> Any:
        origins.append(text)
        if corrupt_capture and text == selected:
            raise core.InstructionContractValidationError("inconsistent selected rows")
        return read(text)

    def open_tree(runtime: Any, access: Any, raw: bytes) -> Any:
        opened.append(raw)
        observe_reference("native_parse", bytes=len(raw))
        return native_open(runtime, access, raw)

    def render(tree: Any, *args: Any, **kwargs: Any) -> Any:
        renders.append(tree.source_bytes)
        observe_reference("native_render", units=len(args[0]))
        return native_render(tree, *args, **kwargs)

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    monkeypatch.setattr(core, "read_policy_source_origins", capture)
    monkeypatch.setattr(core.support, "open_rendered_native_tree", open_tree)
    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    report = core.validate_contracts(
        mode="standalone", repo_root=tmp_path, contracts=contracts, required_phrase_mode="rendered"
    )
    assert origins == [selected, source, *([selected] if corrupt_capture and not plain else [])]
    assert not report.missing_anchors and not report.raw_html_findings
    if plain or corrupt_capture:
        assert not opened and not renders
    else:
        assert opened == [selected.encode(), source.encode()]
        assert renders == [selected.encode()]
    assert bool(report.rendered_phrase_diagnostics) is (corrupt_capture and not plain)
    if corrupt_capture and not plain:
        (diagnostic,) = report.rendered_phrase_diagnostics
        assert "inconsistent selected rows" in diagnostic.message
    observe_reference("case_verified", render_count=len(renders), corrupt=corrupt_capture)


def test_reference_claude_original_preflight_keeps_diagnostic_precedence(
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """An optional selected-capture failure must not replace the original error."""
    source = (
        "---\nkey: note\n...\n\n<textarea>\n</textarea>\n\nCut ---\n\nVisit [garden notes](v).\n"
    )
    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    native_runtime = core.support.load_rendered_phrase_runtime
    selected = core.support.prepare_claude_import_source(source).text
    read = core.read_policy_source_origins

    def capture(text: str, *, excluded_header_lines: int = 0) -> Any:
        if text == selected:
            raise core.InstructionContractValidationError("inconsistent selected rows")
        return read(text, excluded_header_lines=excluded_header_lines)

    def unexpected_parse(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("Neither view should parse after the original source check fails")

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    monkeypatch.setattr(core, "read_policy_source_origins", capture)
    monkeypatch.setattr(core.support, "open_rendered_native_tree", unexpected_parse)
    report = core.validate_contracts(
        mode="standalone",
        repo_root=tmp_path,
        contracts=(core.InstructionContract("CLAUDE.md", (), (), (PHRASE,)),),
        required_phrase_mode="rendered",
    )
    assert not report.missing_anchors
    assert report.raw_html_findings
    (diagnostic,) = report.rendered_phrase_diagnostics
    assert "original source uses an ambiguous HTML block boundary" in diagnostic.message
    assert "inconsistent selected rows" not in diagnostic.message
    observe_reference("case_verified", render_count=0, diagnostic=diagnostic.message)


@pytest.mark.parametrize(
    ("opener", "metadata_closed", "unverified"),
    [
        ("<article>", True, False),
        ('<div title="x">', True, False),
        ('<table title="x">', True, False),
        ('<table title="x">', False, True),
    ],
)
def test_reference_claude_keeps_independent_miss_with_original_html(
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
    capsys: Any,
    opener: str,
    metadata_closed: bool,
    unverified: bool,
) -> None:
    """A settled selected miss survives an unrelated original placement diagnostic."""
    separator = "...\n\n" if metadata_closed else ""
    source = f"---\n\na: |\n  {opener}\n\n{separator}Cut ---\n\nVisit [garden notes](v).\n"
    (tmp_path / "CLAUDE.md").write_bytes(source.encode("utf-8"))
    native_runtime = core.support.load_rendered_phrase_runtime
    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, native_runtime),
    )
    report = core.validate_contracts(
        mode="standalone",
        repo_root=tmp_path,
        contracts=(core.InstructionContract("CLAUDE.md", (), (), (PHRASE, "missing rule")),),
        required_phrase_mode="rendered",
    )
    assert bool(report.raw_html_findings) is not metadata_closed
    assert report.has_failures
    assert [(item.anchor_type, item.anchor) for item in report.missing_anchors] == [
        ("phrase", "missing rule"),
    ]
    assert bool(report.rendered_phrase_diagnostics) is unverified
    if unverified:
        (diagnostic,) = report.rendered_phrase_diagnostics
        assert "original HTML placement cannot be verified" in diagnostic.message
    core.print_report(report)
    lines = capsys.readouterr().out.splitlines()
    position = next(
        index for index, line in enumerate(lines) if "missing required phrase: missing rule" in line
    )
    assert lines[position + 1] == (
        "  A required phrase counts in the structural input or in both live source rows "
        "and rendered text within one eligible content unit with trusted source positions; "
        "hidden metadata and excluded rows do not count."
    )
    observe_reference("case_verified", unverified=unverified)


def test_reference_excludes_inapplicable_file_before_loading(
    core: Any,
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """Only the applicable required-phrase source is opened or parsed."""
    raw = b"## Stable\n\n[garden notes](u)\n"
    (tmp_path / "AGENTS.md").write_bytes(raw)
    (tmp_path / "LOCAL.md").write_bytes(b"\xff")
    contracts = (
        core.InstructionContract("AGENTS.md", ("enabled",), ("## Stable",), (PHRASE,)),
        core.InstructionContract("LOCAL.md", ("excluded",), ("## Stable",), (PHRASE,)),
    )
    original_runtime = core.support.load_rendered_phrase_runtime
    real_open = core.support.open_rendered_native_tree
    parsed: list[bytes] = []

    def open_tree(runtime: Any, access: Any, source: bytes) -> Any:
        observe_reference("native_parse", bytes=len(source))
        parsed.append(source)
        return real_open(runtime, access, source)

    monkeypatch.setattr(
        core.support,
        "load_rendered_phrase_runtime",
        lambda: installed_reference_runtime(core.support, original_runtime),
    )
    monkeypatch.setattr(core.support, "open_rendered_native_tree", open_tree)
    report = core.validate_contracts(
        mode="standalone",
        repo_root=tmp_path,
        contracts=contracts,
        included_modules={"enabled"},
        required_phrase_mode="rendered",
    )
    assert not report.has_failures
    assert [item.path for item in report.contracts_checked] == ["AGENTS.md"]
    assert [item.path for item in report.skipped_contracts] == ["LOCAL.md"]
    assert parsed == [raw]
    observe_reference("case_verified", checked="AGENTS.md", skipped="LOCAL.md")
