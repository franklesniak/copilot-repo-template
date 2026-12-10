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
