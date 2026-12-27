"""Independent expectations for the two readings of shared Markdown components."""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import itertools
import re
import string
import sys
from collections import Counter
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests._pytest_compat import pytest
from tests.markdown_destination_oracle import destination_end
from tests.test_instruction_profile import ROOT

if TYPE_CHECKING:
    import instruction_contract_core as core
    from pytest import MonkeyPatch
else:
    sys.path.insert(0, str(ROOT / ".github/scripts"))
    core = importlib.import_module("instruction_contract_core")

pytestmark = pytest.mark.upstream_template_only


def scan_reading(text: str, *, github: bool) -> tuple[tuple[int, str], ...]:
    """Collect one reading against the same source that the public scanner receives."""
    work = core.MarkdownComponentWork()
    labels: set[str] = set()
    definitions: set[int] = set()
    spans = core.markdown_link_spans(
        text, core.MARKDOWN_FENCE_CONTEXT, labels, definitions, github=github, work=work
    )
    return tuple(
        (line, target)
        for span in spans
        for line, _, _, target in core.markdown_span_link_occurrences(
            span, labels, definitions, github=github, work=work
        )
    )


def test_destination_ends_match_independent_grammar() -> None:
    # The owner approved this fixed sequence for the issue's 66,429-case suite.
    alphabet = ("a", " ", "\r", "\n", "\\", "(", ")", "<", ">")
    count = 0
    sequence = sha256()
    for length in range(1, 6):
        for symbols in itertools.product(alphabet, repeat=length):
            value = "".join(symbols)
            count += 1
            sequence.update(value.encode("utf-8") + b"\0")
            relative_lengths = {
                boundary: destination_end(value, reference_boundary=boundary)
                for boundary in (False, True)
            }
            for prefix in ("", "text:"):
                source = prefix + value
                start = len(prefix)
                _, closes = core.markdown_delimiter_pairs(source)
                spaces = core.MarkdownSpanWork(source).destination_spaces(github=True)
                for reference_boundary in (False, True):
                    expected = destination_end(source, start, reference_boundary=reference_boundary)
                    relative_length = relative_lengths[reference_boundary]
                    normalized_end = None if relative_length is None else start + relative_length
                    assert expected == normalized_end, (value, start, reference_boundary)
                    actual = core.github_markdown_link_destination(
                        source, start, closes, spaces, reference_boundary=reference_boundary
                    )
                    target_margin = int(value.startswith("<"))
                    expected_component = (
                        None
                        if expected is None
                        else (expected, start + target_margin, expected - target_margin)
                    )
                    assert actual == expected_component, (value, start, reference_boundary)
                    if actual is not None:
                        end, target_start, target_end = actual
                        assert start <= target_start <= target_end <= end <= len(source)
    assert count == 66_429
    assert (
        sequence.hexdigest() == "8737116465d9c0334072a2767c31853f48680198df8833d7943a62fde84d3380"
    )


@pytest.mark.parametrize("value", ["a\t", "a\f)", "a\v)", "a\x7f)", "a\u00a0)", "<a\\\r\nb>", ")"])
def test_destination_ends_preserve_nonordinary_boundaries(value: str) -> None:
    _, closes = core.markdown_delimiter_pairs(value)
    spaces = core.MarkdownSpanWork(value).destination_spaces(github=True)
    for reference_boundary in (False, True):
        actual = core.github_markdown_link_destination(
            value, 0, closes, spaces, reference_boundary=reference_boundary
        )
        assert (actual[0] if actual is not None else None) == destination_end(
            value, reference_boundary=reference_boundary
        )


@pytest.mark.parametrize(
    ("text", "common", "github", "combined"),
    [
        (
            "[A](one.md) [B](two.md)",
            ((1, "one.md"), (1, "two.md")),
            ((1, "one.md"), (1, "two.md")),
            ((1, "one.md"), (1, "two.md")),
        ),
        (r'[A](one.md "Some \"words\"")', ((1, "one.md"),), ((1, "one.md"),), ((1, "one.md"),)),
        (r'[A](one.md "Caption\")', (), ((1, "one.md"),), ((1, "one.md"),)),
        (r'[A](one.md "Caption\\") then "suffix"', ((1, "one.md"),), (), ((1, "one.md"),)),
        ('[A](<one.md> "caption")', ((1, "one.md"),), ((1, "one.md"),), ((1, "one.md"),)),
        ("[A](<alpha\\\nbeta.md>)", (), ((1, "alpha\\\nbeta.md"),), ((1, "alpha\\\nbeta.md"),)),
        ("[A](a\x7f.md)", (), ((1, "a\x7f.md"),), ((1, "a\x7f.md"),)),
        ('[A](path(with.md "title")', (), ((1, "path(with.md"),), ((1, "path(with.md"),)),
        ("[A](\vone.md\f)", (), ((1, "one.md\f"),), ((1, "one.md\f"),)),
        (
            "[A]: one.md\n[B]: two.md",
            ((1, "one.md"), (2, "two.md")),
            ((1, "one.md"), (2, "two.md")),
            ((1, "one.md"), (2, "two.md")),
        ),
        (
            '[A]: one.md "caption\\"\n[B]: two.md',
            (),
            ((1, "one.md"), (2, "two.md")),
            ((1, "one.md"), (2, "two.md")),
        ),
        ('[A]: one.md\n  "title" junk', ((1, "one.md"),), ((1, "one.md"),), ((1, "one.md"),)),
        (
            "[A]: one.md\n[A]: two.md\n[unused]: one.md",
            ((1, "one.md"), (2, "two.md"), (3, "one.md")),
            ((1, "one.md"), (2, "two.md"), (3, "one.md")),
            ((1, "one.md"), (2, "two.md"), (3, "one.md")),
        ),
        (
            "Heading\n\n> [A](one.md)\n\n- [B](two.md)",
            ((3, "one.md"), (5, "two.md")),
            ((3, "one.md"), (5, "two.md")),
            ((3, "one.md"), (5, "two.md")),
        ),
        (
            r'[A](one.md "Caption\") and [B](one.md)',
            ((1, "one.md"),),
            ((1, "one.md"), (1, "one.md")),
            ((1, "one.md"), (1, "one.md")),
        ),
        ("[A]: <one.md>", ((1, "one.md"),), ((1, "one.md"),), ((1, "one.md"),)),
        ("[A](one.md (nested (title)))", (), (), ()),
        (
            r"[A](dir\(/set(one).md)",
            ((1, r"dir\(/set(one).md"),),
            ((1, r"dir\(/set(one).md"),),
            ((1, r"dir\(/set(one).md"),),
        ),
        (
            r"[A](example\raw.md)",
            ((1, r"example\raw.md"),),
            ((1, r"example\raw.md"),),
            ((1, r"example\raw.md"),),
        ),
        (
            "| Entry |\n| --- |\n| [A](one.md) |",
            ((3, "one.md"),),
            ((3, "one.md"),),
            ((3, "one.md"),),
        ),
    ],
)
def test_keeps_exact_occurrences_from_both_readings(
    text: str,
    common: tuple[tuple[int, str], ...],
    github: tuple[tuple[int, str], ...],
    combined: tuple[tuple[int, str], ...],
) -> None:
    assert scan_reading(text, github=False) == common
    assert scan_reading(text, github=True) == github
    assert core.markdown_link_targets_from_text(text) == combined


def test_same_physical_line_preserves_order_and_duplicate_targets() -> None:
    text = (
        "Heading\n\n> [GitHub](first\x7f.md) [Shared](same.md) [Again](same.md) "
        r'[Common](last.md "Caption\\") then "suffix"'
    )
    shared = ((3, "same.md"), (3, "same.md"))
    assert scan_reading(text, github=False) == (*shared, (3, "last.md"))
    assert scan_reading(text, github=True) == ((3, "first\x7f.md"), *shared)
    assert core.markdown_link_targets_from_text(text) == (
        (3, "first\x7f.md"),
        *shared,
        (3, "last.md"),
    )


@pytest.mark.parametrize(
    ("prefix", "indent", "kept_indent"),
    [
        ("", "   ", ""),
        ("> ", ">   ", ""),
        ("> ", "\t", "\t"),
        ("- ", "    ", ""),
    ],
    ids=["paragraph", "marked-quote", "lazy-quote", "list"],
)
@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n"], ids=["lf", "cr", "crlf"])
def test_document_parses_normalized_lines_and_preserves_raw_destination(
    prefix: str, indent: str, kept_indent: str, newline: str
) -> None:
    text = f"{prefix}[A](<alpha\\{newline}{indent}beta.md>)"
    target = f"alpha\\{newline}{kept_indent}beta.md"
    assert core.markdown_link_targets_from_text(text) == ((1, target),)
    assert core.markdown_link_targets_from_text(text.replace("\\" + newline, newline)) == ()


def test_inline_component_grammar_distinguishes_raw_cr_and_crlf() -> None:
    assert destination_end("<alpha\rbeta.md>)") == 15
    assert destination_end("<alpha\\\r\nbeta.md>)") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("> [A]: <alpha\\\n\tbeta.md>", ((1, "alpha\\\n\tbeta.md"),)),
        ("> [A]: one.md\n[B](<alpha\\\n\tbeta.md>)", ((1, "one.md"), (2, "alpha\\\n\tbeta.md"))),
        (
            "- > [A]: one.md\n[B](<alpha\\\n  \tbeta.md>)",
            ((1, "one.md"), (2, "alpha\\\n\tbeta.md")),
        ),
        (
            "- > [A]: one.md\n[B](<alpha\\\n\tbeta.md>)",
            ((1, "one.md"), (2, "alpha\\\n  beta.md")),
        ),
        ("> [A]: <alpha\\\n>   beta.md>", ((1, "alpha\\\nbeta.md"),)),
        (
            "- > [A]: one.md\n\n[B](<alpha\\\n  \tbeta.md>)",
            ((1, "one.md"), (3, "alpha\\\nbeta.md")),
        ),
    ],
    ids=[
        "inside-definition",
        "after-definition",
        "outer-margin",
        "partial-tab",
        "explicit-quote",
        "new-paragraph",
    ],
)
def test_definition_mask_preserves_original_github_container_view(
    text: str, expected: tuple[tuple[int, str], ...]
) -> None:
    assert scan_reading(text, github=True) == expected
    assert core.markdown_link_targets_from_text(text) == expected


def test_github_document_title_replaces_nul_before_comparing_readings() -> None:
    text = '[A](one.md "a\0b\\")'
    assert scan_reading(text, github=False) == ()
    assert scan_reading(text, github=True) == ((1, "one.md"),)
    assert core.markdown_link_targets_from_text(text) == ((1, "one.md"),)


@pytest.mark.parametrize("marker", ["-", "-\t", "-  "], ids=["empty", "tab", "spaces"])
def test_list_margin_only_row_does_not_bridge_definition_and_inline_link(
    monkeypatch: MonkeyPatch, marker: str
) -> None:
    text = f"[B]: z.md\n{marker}\n  [A](a.md)\n\n[Other](other.md)"
    expected = ((1, "z.md"), (3, "a.md"), (5, "other.md"))
    assert scan_reading(text, github=False) == expected
    assert scan_reading(text, github=True) == expected

    readings: set[bool] = set()
    extract = core.markdown_span_link_occurrences

    def observed(*args: Any, github: bool = False, **kwargs: Any) -> Any:
        readings.add(github)
        return extract(*args, github=github, **kwargs)

    candidate_spans: list[tuple[int, ...]] = []
    candidates = core.iter_markdown_span_targets

    def observe_candidates(
        span: list[tuple[int, str]], *args: Any, github: bool = False, **kwargs: Any
    ) -> Any:
        if github:
            candidate_spans.append(tuple(row for row, _ in span))
        return candidates(span, *args, github=github, **kwargs)

    monkeypatch.setattr(core, "markdown_span_link_occurrences", observed)
    monkeypatch.setattr(core, "iter_markdown_span_targets", observe_candidates)
    assert core.markdown_link_targets_from_text(text) == expected
    assert readings == {False}
    (changed_span,) = candidate_spans
    assert changed_span[-1] == 3


def test_inline_comparison_uses_each_reading_span_boundaries(monkeypatch: MonkeyPatch) -> None:
    text = "[First](\nfirst.md)\n[Second](\nsecond.md)\n[Again](second.md)\n\n[Last](last.md)"
    read_layout = core.markdown_live_link_spans

    def split_first_common_span(
        *args: Any, lazy_lines: set[int] | None = None, **kwargs: Any
    ) -> list[list[tuple[int, str]]]:
        spans = read_layout(*args, lazy_lines=lazy_lines, **kwargs)
        if lazy_lines is None:
            return [[row] for span in spans for row in span]
        return spans

    monkeypatch.setattr(core, "markdown_live_link_spans", split_first_common_span)
    expected = ((1, "first.md"), (3, "second.md"), (5, "second.md"), (7, "last.md"))
    assert scan_reading(text, github=False) == expected[2:]
    assert scan_reading(text, github=True) == expected
    assert core.markdown_link_targets_from_text(text) == expected


@pytest.mark.parametrize("include_inline", [False, True], ids=["definitions-only", "with-inline"])
def test_definition_layout_uses_its_own_physical_span(
    monkeypatch: MonkeyPatch, include_inline: bool
) -> None:
    text = "[First]: first.md\n[Later]:\nlater.md"
    expected: tuple[tuple[int, str], ...] = ((1, "first.md"), (2, "later.md"))
    if include_inline:
        text += "\n\n[Other](other.md)"
        expected += ((5, "other.md"),)
    get_spans = core.markdown_live_link_spans

    def split_common_definition(
        *args: Any, lazy_lines: set[int] | None = None, **kwargs: Any
    ) -> list[list[tuple[int, str]]]:
        spans = get_spans(*args, lazy_lines=lazy_lines, **kwargs)
        if lazy_lines is not None:
            return spans
        return [
            part
            for span in spans
            for part in ([span[:2], span[2:]] if span[0][0] == 1 and len(span) > 2 else [span])
        ]

    monkeypatch.setattr(core, "markdown_live_link_spans", split_common_definition)
    common = scan_reading(text, github=False)
    assert common == (expected[0], *expected[2:])
    assert scan_reading(text, github=True) == expected
    assert core.markdown_link_targets_from_text(text) == expected


@pytest.mark.parametrize("common_accepts", [True, False], ids=["common-accepts", "common-refuses"])
def test_definition_comparison_visits_shared_final_span(
    monkeypatch: MonkeyPatch, common_accepts: bool
) -> None:
    work = core.MarkdownComponentWork()
    component = core.markdown_link_component
    alternate_openings: list[int] = []

    def observe_component(
        text: str, opening: int, *args: Any, github: bool = False, **kwargs: Any
    ) -> Any:
        if github:
            alternate_openings.append(opening)
        if opening == 0 and github == common_accepts:
            return None
        return component(text, opening, *args, github=github, **kwargs)

    monkeypatch.setattr(core, "markdown_link_component", observe_component)
    observed = core.markdown_span_link_occurrences(
        [(4, "[Guide]: guide.md"), (5, "[Usage](usage.md)")],
        {"guide"},
        {4},
        work=work,
        compare_readings=True,
    )
    expected = [(4, 0, True, "guide.md")] if common_accepts else []
    assert observed == [*expected, (5, 0, False, "usage.md")]
    assert work.definition_differs
    assert alternate_openings == [0]


def test_embedded_definition_checks_use_each_reading_index(monkeypatch: MonkeyPatch) -> None:
    ends = core.markdown_reference_definition_ends

    def observed_index(*args: Any, github: bool = False, **kwargs: Any) -> Any:
        return ends(*args, github=True, **kwargs) if github else {}

    monkeypatch.setattr(core, "markdown_reference_definition_ends", observed_index)
    text = "description: |\n  [Guide]: guide.md\n"
    context = core.support.EMBEDDED_MARKDOWN_FENCE_CONTEXT
    assert core.markdown_link_targets_from_text(text, fence_context=context) == ((2, "guide.md"),)


def test_quote_and_list_use_each_reading_layout() -> None:
    text = "> [Names]: names.md\n[Usage](usage.md)\n-\nFollow-up.\n\n[Other](other.md)"
    expected = ((1, "names.md"), (2, "usage.md"), (6, "other.md"))
    partitions = []
    for github in (False, True):
        spans = core.markdown_link_spans(text, core.MARKDOWN_FENCE_CONTEXT, github=github)
        partitions.append([[line for line, _ in span] for span in spans])
        assert scan_reading(text, github=github) == expected
    assert partitions == [[[1, 2, 3, 4], [6]], [[1, 2], [4], [6]]]
    assert core.markdown_link_targets_from_text(text) == expected


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ('    [A]: a.md "open\n[B]: b(foo\n    "\n\n[B]', 2),
        ('\t[A]: a.md "open\n[B]: b(foo\n    "\n\n[B]', 2),
        ('>     [A]: a.md "open\n> [B]: b(foo\n>     "\n>\n> [B]', 2),
        ('- section\n\n      [A]: a.md "open\n  [B]: b(foo\n      "\n\n  [B]', 4),
        ("    `code\n[B]: b(foo\n    `\n\n[B]", 2),
    ],
    ids=["four-spaces", "tab", "quote", "list", "code-span-lookalike"],
)
def test_indented_code_cannot_hide_a_later_github_definition(text: str, line: int) -> None:
    expected = ((line, "b(foo"),)
    assert scan_reading(text, github=False) == ()
    assert scan_reading(text, github=True) == expected
    # The definition must activate the additional reading without an unrelated link.
    assert core.markdown_link_targets_from_text(text) == expected


def test_comparison_can_see_a_definition_ending_before_nested_indented_code() -> None:
    text = "\n".join([r'- - [B]: b.md "caption\"', '    >     "x', "", "[B]"])
    expected = ((1, "b.md"),)
    assert scan_reading(text, github=False) == ()
    assert scan_reading(text, github=True) == expected
    assert core.markdown_link_targets_from_text(text) == expected


def test_three_space_definition_can_still_consume_its_multiline_title() -> None:
    text = '   [A]: a.md "open\n[B]: b(foo\n    "\n\n[B]'
    expected = ((1, "a.md"),)
    assert scan_reading(text, github=False) == expected
    assert scan_reading(text, github=True) == expected
    assert core.markdown_link_targets_from_text(text) == expected


def test_literal_safe_comparison_keeps_existing_commonmark_reading() -> None:
    text = "    `code\n[B]: b.md\n    `\n    [X](x.md)"
    assert scan_reading(text, github=False) == ((4, "x.md"),)
    assert scan_reading(text, github=True) == ((2, "b.md"),)
    assert core.markdown_link_targets_from_text(text) == ((2, "b.md"), (4, "x.md"))


def test_ordinary_definition_after_indented_code_needs_no_additional_reading(
    monkeypatch: MonkeyPatch,
) -> None:
    text = "    code example\n[Guide]: guide.md\n\nSee [Guide]."
    read_spans = core.markdown_link_spans
    readings: list[bool] = []

    def observed_spans(*args: Any, github: bool = False, **kwargs: Any) -> Any:
        readings.append(github)
        return read_spans(*args, github=github, **kwargs)

    monkeypatch.setattr(core, "markdown_link_spans", observed_spans)
    assert core.markdown_link_targets_from_text(text) == ((2, "guide.md"),)
    assert readings == [False]


def test_different_definition_preserves_the_following_one() -> None:
    source = [
        (3, '[A]: one.md "caption\\"'),
        (4, "[B]: two.md"),
    ]
    work = core.MarkdownComponentWork()
    assert core.markdown_reference_definition_ends([source], work=work) == {4: 4}
    assert work.definition_differences == {3}
    assert core.markdown_reference_definition_ends([source], github=True, work=work) == {3: 3, 4: 4}


@pytest.mark.parametrize(
    ("text", "expected_ends", "expected_targets"),
    [
        ("[A]: one.md\n[B]: two.md", {1: 1, 2: 2}, ((1, "one.md"), (2, "two.md"))),
        (
            "[A]: path(one).md\n[B]: two.md",
            {1: 1, 2: 2},
            ((1, "path(one).md"), (2, "two.md")),
        ),
        (
            '> [A]: one.md\n>    "caption"\n> [B]: two.md',
            {1: 2, 3: 3},
            ((1, "one.md"), (3, "two.md")),
        ),
    ],
    ids=["ordinary", "balanced", "container"],
)
def test_unchanged_definition_maps_both_readings(
    text: str, expected_ends: dict[int, int], expected_targets: tuple[tuple[int, str], ...]
) -> None:
    work = core.MarkdownComponentWork()
    for github in (False, True):
        spans = core.markdown_link_spans(text, core.MARKDOWN_FENCE_CONTEXT, github=github)
        assert (
            core.markdown_reference_definition_ends(spans, github=github, work=work)
            == expected_ends
        )
        assert scan_reading(text, github=github) == expected_targets
    assert work.definition_differences == set()


@pytest.mark.parametrize(
    ("text", "expected_readings", "expected"),
    [
        ("[A](one.md)\n\n[B]: two.md", [False], ((1, "one.md"), (3, "two.md"))),
        (
            'Paragraph text\n[Example]: one.md "Caption\\"\n\n[Visible](two.md)',
            [False],
            ((4, "two.md"),),
        ),
        (r'[A](one.md "Caption\")', [False, True], ((1, "one.md"),)),
        ('[A]: one.md "caption\\"\n[B]: two.md', [False, True], ((1, "one.md"), (2, "two.md"))),
    ],
)
def test_reads_alternate_only_for_an_observed_difference(
    monkeypatch: MonkeyPatch,
    text: str,
    expected_readings: list[bool],
    expected: tuple[tuple[int, str], ...],
) -> None:
    readings: list[bool] = []
    scan = core.markdown_link_candidates

    def observed(
        text: str,
        starts: list[int],
        whitespace: list[int] | None,
        reference_labels: set[str] | None = None,
        *args: Any,
        github: bool = False,
        **kwargs: Any,
    ) -> Any:
        if reference_labels is not None and (not readings or readings[-1] != github):
            readings.append(github)
        return scan(text, starts, whitespace, reference_labels, *args, github=github, **kwargs)

    monkeypatch.setattr(core, "markdown_link_candidates", observed)
    assert core.markdown_link_targets_from_text(text) == expected
    assert readings == expected_readings


def test_reuses_material_refusals_at_both_scales(monkeypatch: MonkeyPatch) -> None:
    evaluate = core.markdown_component_tail
    scan_component = core.markdown_link_component
    candidates = core.iter_markdown_span_targets
    cached_tail = core.MarkdownSpanWork.tail
    work_counts: Counter[tuple[int, str, bool, bool, int]] = Counter()
    refusals: set[tuple[int, str, bool, bool, int]] = set()
    reuse: dict[tuple[int, str, bool, bool, int], set[int]] = {}
    active_opening: list[int] = []
    active_line: list[int] = []
    candidate_readings: set[bool] = set()

    def observed_evaluation(text: str, end: int, *, reference: bool, github: bool) -> int | None:
        key = (active_line[-1], text, reference, github, end)
        work_counts[key] += 1
        result = evaluate(text, end, reference=reference, github=github)
        if result is None:
            refusals.add(key)
        return result

    def observed_component(text: str, opening: int, *args: Any, **kwargs: Any) -> Any:
        active_opening.append(opening)
        try:
            return scan_component(text, opening, *args, **kwargs)
        finally:
            active_opening.pop()

    def observed_tail(work: Any, end: int, *, reference: bool, github: bool) -> int | None:
        key = (reference, github, end)
        cached_refusal = key in work.tails and work.tails[key] is None
        active_line.append(work.first_line)
        try:
            result = cached_tail(work, end, reference=reference, github=github)
        finally:
            active_line.pop()
        if cached_refusal:
            reuse.setdefault((work.first_line, work.text, *key), set()).add(active_opening[-1])
        return result

    def uncached_tail(work: Any, end: int, *, reference: bool, github: bool) -> int | None:
        active_line.append(work.first_line)
        try:
            return observed_evaluation(work.text, end, reference=reference, github=github)
        finally:
            active_line.pop()

    monkeypatch.setattr(core, "markdown_component_tail", observed_evaluation)
    monkeypatch.setattr(core, "markdown_link_component", observed_component)

    def observe_candidates(*args: Any, github: bool = False, **kwargs: Any) -> Any:
        candidate_readings.add(github)
        return candidates(*args, github=github, **kwargs)

    monkeypatch.setattr(core, "iter_markdown_span_targets", observe_candidates)

    def scan(text: str, tail: Callable[..., int | None]) -> int:
        work_counts.clear()
        refusals.clear()
        reuse.clear()
        candidate_readings.clear()
        monkeypatch.setattr(core.MarkdownSpanWork, "tail", tail)
        assert core.markdown_link_targets_from_text(text) == ((1, "one.md"),)
        return work_counts.total()

    def assert_budget(totals: list[int]) -> None:
        assert totals[0] == totals[1] <= 12, "equal and bounded material tail evaluations"

    normal_totals = []
    uncached_totals = []
    for count in 500, 1000:
        witness = "[Entry](" * count + "name.md ordinary text"
        ordinary = "[Read](one.md)\n\n" + witness
        assert scan(ordinary, observed_tail) <= 12
        assert candidate_readings == {False}
        alternate = r'[Read](one.md "Caption\")'
        assert scan(alternate, observed_tail) <= 12
        assert candidate_readings == {False, True}
        text = alternate + "\n\n" + witness
        normal = scan(text, observed_tail)
        witnessed = {
            key for key, positions in reuse.items() if key in refusals and len(positions) > 1
        }
        assert witnessed
        uncached = scan(text, uncached_tail)
        assert any(key in refusals and work_counts[key] > 1 for key in witnessed)
        assert uncached > normal
        normal_totals.append(normal)
        uncached_totals.append(uncached)
    assert_budget(normal_totals)
    with pytest.raises(AssertionError, match="equal and bounded material tail evaluations"):
        assert_budget(uncached_totals)


@pytest.mark.parametrize("count", [500, 1000])
def test_repeated_definitions_have_independent_line_ends_and_single_cache_entries(
    monkeypatch: MonkeyPatch, count: int
) -> None:
    row = "[same]: example.md"
    text = (row + "\n") * count
    source = text[:-1]
    expected_ends = {(len(row) + 1) * number + len(row) for number in range(count)}
    expected = tuple((line, "example.md") for line in range(1, count + 1))
    expected_lines = {line: line for line in range(1, count + 1)}
    check_ending = core.markdown_definition_ending
    scan_tail = core.MarkdownSpanWork.tail
    scan_definitions = core.markdown_reference_definition_ends
    scan_spacing = core.github_markdown_link_space
    common_spacing = core.markdown_link_space
    material: Counter[tuple[str, bool, int]] = Counter()
    lookahead: Counter[tuple[str, bool, int]] = Counter()
    insertions: Counter[tuple[bool, int]] = Counter()
    revisits: Counter[tuple[bool, int]] = Counter()
    scopes: dict[tuple[int, str], ObservedEntries] = {}
    phase = "extraction"

    class ObservedEntries(dict[tuple[bool, bool, int], int | None]):
        def __setitem__(self, key: tuple[bool, bool, int], result: int | None) -> None:
            reference, github, end = key
            assert reference
            insertions[github, end] += 1
            super().__setitem__(key, result)

    def observed_definitions(*args: Any, **kwargs: Any) -> dict[int, int]:
        nonlocal phase
        phase = "definition indexing"
        try:
            line_ends = scan_definitions(*args, **kwargs)
            assert line_ends == expected_lines
            return line_ends
        finally:
            phase = "extraction"

    def observed_ending(span: str, end: int, *, github: bool) -> bool:
        assert span == source and end in expected_ends
        material[phase, github, end] += 1
        return check_ending(span, end, github=github)

    def observed_spacing(span: str, start: int, *, reference: bool) -> int:
        if reference and start in expected_ends:
            lookahead[phase, True, start] += 1
        return scan_spacing(span, start, reference=reference)

    def observed_common_spacing(span: str, start: int) -> int:
        if start in expected_ends:
            lookahead[phase, False, start] += 1
        return common_spacing(span, start)

    def observed_tail(work: Any, end: int, *, reference: bool, github: bool) -> int | None:
        assert reference
        if not isinstance(work.tails, ObservedEntries):
            assert not work.tails
            work.tails = ObservedEntries()
        scopes[work.first_line, work.text] = work.tails
        key = (reference, github, end)
        existed = key in work.tails
        result = scan_tail(work, end, reference=reference, github=github)
        assert result == end and key in work.tails
        if existed:
            revisits[github, end] += 1
        return result

    monkeypatch.setattr(core, "markdown_reference_definition_ends", observed_definitions)
    monkeypatch.setattr(core, "markdown_definition_ending", observed_ending)
    monkeypatch.setattr(core, "github_markdown_link_space", observed_spacing)
    monkeypatch.setattr(core, "markdown_link_space", observed_common_spacing)
    monkeypatch.setattr(core.MarkdownSpanWork, "tail", observed_tail)
    assert core.markdown_link_targets_from_text(text) == expected
    assert scopes.keys() == {(1, source)}
    assert scopes[1, source] == {
        (True, github, end): end for github in (False, True) for end in expected_ends
    }
    assert material == {
        ("definition indexing", github, end): 1 for github in (False, True) for end in expected_ends
    }
    assert lookahead == {
        ("definition indexing", github, end): 1 for github in (False, True) for end in expected_ends
    }
    assert insertions == {
        (github, end): 1 for github in (False, True) for end in expected_ends
    }, "cache insertion events"
    assert all(revisits[False, end] >= 1 for end in expected_ends)


def test_inline_comparison_stops_at_first_difference(monkeypatch: MonkeyPatch) -> None:
    actual_reading = True
    tested_in_common: list[int] = []
    scan_spans = core.markdown_link_spans
    scan_component = core.markdown_link_component

    def observed_spans(*args: Any, github: bool = False, **kwargs: Any) -> Any:
        nonlocal actual_reading
        actual_reading = github
        return scan_spans(*args, github=github, **kwargs)

    def observed_component(
        text: str, opening: int, *args: Any, github: bool = False, **kwargs: Any
    ) -> Any:
        if not actual_reading and github:
            tested_in_common.append(opening)
        return scan_component(text, opening, *args, github=github, **kwargs)

    monkeypatch.setattr(core, "markdown_link_spans", observed_spans)
    monkeypatch.setattr(core, "markdown_link_component", observed_component)
    text = "[First](one.md) " + r'[Second](two.md "Caption\")' + " [Third](three.md)"
    assert core.markdown_link_targets_from_text(text) == (
        (1, "one.md"),
        (1, "two.md"),
        (1, "three.md"),
    )
    assert tested_in_common == [0, len("[First](one.md) ")]


@pytest.mark.parametrize(
    ("function", "before", "after", "text", "expected", "expected_readings"),
    [
        (
            "markdown_link_targets_from_text",
            "if not work.needs_alternate_reading:",
            "if False:",
            "[Guide](one.md)",
            ((1, "one.md"),),
            [False],
        ),
        (
            "markdown_link_targets_from_text",
            "common + read(github=True)",
            "common + read(github=False)",
            r'[Guide](one.md "Caption\")',
            ((1, "one.md"),),
            [False, True],
        ),
        (
            "markdown_component_tail",
            "github_markdown_link_title_end(text, after_space)",
            "(github_markdown_link_title_end if reference else markdown_link_title_end)(text, after_space)",
            r'[Guide](one.md "Caption\")',
            ((1, "one.md"),),
            [False, True],
        ),
        (
            "markdown_component_tail",
            "github_markdown_link_title_end(text, after_space)",
            "(markdown_link_title_end if reference else github_markdown_link_title_end)(text, after_space)",
            '[Intro]: kept.md "Caption\\"\n[Guide]: one.md',
            ((1, "kept.md"), (2, "one.md")),
            [False, True],
        ),
        (
            "github_markdown_link_destination",
            "    assert whitespace is not None",
            "    return markdown_link_destination(text, start, closes, [i for i, char in enumerate(text) if ord(char) <= 32 or ord(char) == 127] + [len(text)])",
            "[Guide](file\x7f.md)",
            ((1, "file\x7f.md"),),
            [False, True],
        ),
        (
            "markdown_link_candidates",
            "work.inline_differs = component != alternate",
            "work.inline_differs = False",
            r'[Guide](one.md "Caption\")',
            ((1, "one.md"),),
            [False, True],
        ),
        (
            "markdown_reference_definition_ends",
            "active_work.definition_differences.add(span[line_index][0])",
            "pass",
            '[Intro]: kept.md "Caption\\"\n[Guide]: one.md',
            ((1, "kept.md"), (2, "one.md")),
            [False, True],
        ),
        (
            "markdown_link_spans",
            "elif differing_starts or comparison_ends != definition_ends:",
            "elif differing_starts:",
            "    `example\n[Guide]: guide.md\n    `\n\nSee [Guide].",
            ((2, "guide.md"),),
            [False, True],
        ),
    ],
    ids=[
        "gate",
        "alternate-reading",
        "inline-title",
        "definition-title",
        "destination",
        "inline-disagreement",
        "definition-disagreement",
        "definition-eligibility",
    ],
)
def test_each_component_rule_has_an_independent_failure_control(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
    function: str,
    before: str,
    after: str,
    text: str,
    expected: tuple[tuple[int, str], ...],
    expected_readings: list[bool],
) -> None:
    controls_definition_index = function in {
        "markdown_reference_definition_ends",
        "markdown_link_spans",
    }

    def require_expected_readings_and_occurrences(module: Any) -> None:
        readings: list[bool] = []
        scan_spans = module.markdown_link_spans
        if controls_definition_index:
            # The final-span comparison can independently retain the same
            # occurrence. Observe the indexing path on its own.
            index_work = module.MarkdownComponentWork()
            scan_spans(text, module.MARKDOWN_FENCE_CONTEXT, work=index_work)
            assert index_work.definition_differs, "preliminary definition disagreement"

        def observed_spans(*args: Any, github: bool = False, **kwargs: Any) -> Any:
            readings.append(github)
            return scan_spans(*args, github=github, **kwargs)

        monkeypatch.setattr(module, "markdown_link_spans", observed_spans)
        assert module.markdown_link_targets_from_text(text) == expected, "accepted target inventory"
        assert readings == expected_readings, "selected extraction readings"

    original = inspect.getsource(getattr(core, function))
    require_expected_readings_and_occurrences(core)
    module_path = core.__file__
    assert module_path is not None
    source = Path(module_path).read_text(encoding="utf-8")
    assert original.count(before) == 1
    assert source.count(original) == 1
    path = tmp_path / "component_reading_control.py"
    path.write_text(source.replace(original, original.replace(before, after)), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("component_reading_control", path)
    assert spec is not None and spec.loader is not None
    control = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, control)
    spec.loader.exec_module(control)
    violated_check = "accepted target inventory"
    if controls_definition_index:
        violated_check = "preliminary definition disagreement"
    elif expected_readings == [False]:
        violated_check = "selected extraction readings"
    with pytest.raises(AssertionError, match=violated_check):
        require_expected_readings_and_occurrences(control)


def test_keeps_the_independent_order_of_unused_and_repeated_definitions() -> None:
    text = "[same]: one.md\n[same]: two.md\n[unused]: one.md\n\n[Read](one.md)"
    for github in (False, True):
        work = core.MarkdownComponentWork()
        labels: set[str] = set()
        definitions: set[int] = set()
        spans = core.markdown_link_spans(
            text, core.MARKDOWN_FENCE_CONTEXT, labels, definitions, github=github, work=work
        )
        actual = [
            (line, target)
            for span in spans
            for line, _, definition, target in core.markdown_span_link_occurrences(
                span, labels, definitions, github=github, work=work
            )
            if definition
        ]
        assert actual == [(1, "one.md"), (2, "two.md"), (3, "one.md")]


def test_file_readers_preserve_original_destination_characters(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / ".template-sync/scripts"))
    validator = importlib.import_module("validate_downstream_adoption")
    reporter = importlib.import_module("report_excluded_module_references")
    path = tmp_path / "guide.md"
    path.write_bytes(b"> [Example](<alpha\\\r\n\tbeta.md>)\r\n")
    wanted = ((1, "alpha\\\r\n\tbeta.md"),)
    assert core.markdown_link_targets_from_text(path.read_bytes().decode()) == wanted
    assert validator.markdown_link_targets_outside_fences(path) == wanted
    assert reporter.link_targets_outside_fences(path) == wanted

    scan = core.markdown_link_targets_from_text
    seen: list[tuple[tuple[int, str], ...]] = []

    def observe(text: str, **kwargs: Any) -> tuple[tuple[int, str], ...]:
        result = scan(text, **kwargs)
        seen.append(result)
        return result

    monkeypatch.setattr(core, "markdown_link_targets_from_text", observe)
    obligation = core.ProtectedGuideReferenceObligation(
        key="guide-reference",
        path="guide.md",
        reference_kind="markdown-relative-link",
        target_modules=("sample",),
        target_path="other.md",
        tokens=(),
    )
    assert core.protected_guide_reference_findings(repo_root=tmp_path, obligation=obligation) == ()
    assert seen == [wanted]


def test_github_titles_match_the_independent_longest_end() -> None:
    alphabet = ("a", "'", '"', "\\", "(", ")", "\n", "\0")
    escaped = rf"\\[{re.escape(string.punctuation)}]"
    patterns = {
        opening: re.compile(
            re.escape(opening) + rf"(?:{escaped}|[^{re.escape(excluded)}])*" + re.escape(closing)
        )
        for opening, closing, excluded in (('"', '"', '"\0'), ("'", "'", "'\0"), ("(", ")", "()\0"))
    }
    for opening, pattern in patterns.items():
        for length in range(5):
            for tokens in itertools.product(alphabet, repeat=length):
                source = opening + "".join(tokens)
                expected = max(
                    (end for end in range(2, len(source) + 1) if pattern.fullmatch(source, 0, end)),
                    default=-1,
                )
                assert core.github_markdown_link_title_end(source, 0) == expected, source


def test_duplicate_definition_completion_fails_the_insertion_expectation(
    monkeypatch: MonkeyPatch,
) -> None:
    original = core.MarkdownSpanWork.tail

    def twice(work: Any, end: int, *, reference: bool, github: bool) -> int | None:
        key = (reference, github, end)
        existed = key in work.tails
        result = original(work, end, reference=reference, github=github)
        if not existed:
            work.tails[key] = result
        return result

    monkeypatch.setattr(core.MarkdownSpanWork, "tail", twice)
    with pytest.raises(AssertionError, match="cache insertion events"):
        test_repeated_definitions_have_independent_line_ends_and_single_cache_entries(
            monkeypatch, 12
        )


def test_literal_embedded_definition_does_not_select_a_second_reading(
    monkeypatch: MonkeyPatch,
) -> None:
    actual = []
    scan = core.markdown_link_spans

    def observed(*args: Any, github: bool = False, **kwargs: Any) -> Any:
        actual.append(github)
        return scan(*args, github=github, **kwargs)

    monkeypatch.setattr(core, "markdown_link_spans", observed)
    embedded = 'description: |\n  `Sample document\n  [Example]: one.md "Caption\\"\n  closed`\n'
    context = core.support.EMBEDDED_MARKDOWN_FENCE_CONTEXT
    assert core.markdown_link_targets_from_text(embedded, fence_context=context) == ()
    assert actual == [False]
