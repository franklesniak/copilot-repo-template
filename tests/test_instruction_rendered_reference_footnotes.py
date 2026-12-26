"""Check installed GFM footnote reachability and phrase evidence in the validator."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests import test_instruction_rendered_reference as reference
from tests._pytest_compat import pytest

core = reference.core

pytestmark = pytest.mark.upstream_template_only

HEADING = "## Stable\n\n"
DEFINITION = "[^note]: [garden notes](u)\n"


@pytest.mark.parametrize(
    "example",
    [
        pytest.param(
            reference.Example(HEADING + "Tour[^note]\n\n" + DEFINITION, True, True, True),
            id="live-reference",
        ),
        pytest.param(
            reference.Example(
                "## [Tour](u)[^note]\n\n" + DEFINITION,
                True,
                True,
                True,
                heading="## Tour",
                heading_present=False,
            ),
            id="heading-reference",
        ),
        pytest.param(
            reference.Example(
                HEADING + "| Tour[^note] | Other |\n| --- | --- |\n\n" + DEFINITION,
                True,
                True,
                True,
            ),
            id="table-reference",
        ),
        pytest.param(
            reference.Example(HEADING + DEFINITION, False, False, False),
            id="unreferenced-definition",
        ),
        pytest.param(
            reference.Example(HEADING + "Tour[^note]\n", False, False, False),
            id="omitted-definition",
        ),
        pytest.param(
            reference.Example(HEADING + "> Tour[^note]\n\n" + DEFINITION, False, False, False),
            id="quoted-reference",
        ),
        pytest.param(
            reference.Example(
                HEADING + "> Tour\nMore[^note]\n\n" + DEFINITION, False, False, False
            ),
            id="lazy-quoted-reference",
        ),
        pytest.param(
            reference.Example(
                HEADING + "Tour ![map[^note]](picture.png)\n\n" + DEFINITION,
                False,
                False,
                False,
            ),
            id="image-reference",
        ),
        pytest.param(
            reference.Example(
                HEADING + "Tour <span hidden>map[^note]</span>\n\n" + DEFINITION,
                False,
                False,
                True,
                authored_tags=("<span hidden>", "</span>"),
            ),
            id="hidden-reference",
        ),
        pytest.param(
            reference.Example(
                HEADING + "Tour <!-- map[^note] -->\n\n" + DEFINITION,
                False,
                False,
                False,
            ),
            id="comment-reference",
        ),
        pytest.param(
            reference.Example(
                HEADING + "~~~\nTour[^note]\n~~~\n\n" + DEFINITION, False, False, False
            ),
            id="fenced-reference",
        ),
        pytest.param(
            reference.Example(HEADING + "Tour[^note]\n\n> " + DEFINITION, False, False, False),
            id="quoted-definition",
        ),
        pytest.param(
            reference.Example(
                HEADING + "Tour[^map]\n\n[^map]: See[^note] here.\n" + DEFINITION,
                True,
                True,
                True,
            ),
            id="live-transitive-reference",
        ),
        pytest.param(
            reference.Example(
                HEADING + "Tour[^map]\n\n[^map]: See <span hidden>[^note]</span>.\n" + DEFINITION,
                False,
                False,
                True,
                authored_tags=("<span hidden>", "</span>"),
            ),
            id="hidden-transitive-reference",
        ),
        pytest.param(
            reference.Example(
                HEADING + "[^map]: See[^note].\n[^note]: [garden notes](u) see[^map].\n",
                False,
                False,
                False,
            ),
            id="unrooted-reference-cycle",
        ),
        pytest.param(
            reference.Example(
                HEADING
                + "Tour[^map]\n\n[^map]: See[^note].\n[^note]: [garden notes](u) see[^map].\n",
                True,
                True,
                True,
            ),
            id="rooted-reference-cycle",
        ),
        pytest.param(
            reference.Example(
                HEADING + "Tour[^note]\n\n[^note]: [garden](u)\n\n    [notes](u)\n",
                False,
                False,
                False,
            ),
            id="same-note-distinct-blocks",
        ),
        pytest.param(
            reference.Example(
                HEADING + "Tour[^seed] and[^map]\n\n[^seed]: [garden](u)\n[^map]: [notes](u)\n",
                False,
                False,
                False,
            ),
            id="distinct-footnote-definitions",
        ),
        pytest.param(
            reference.Example(
                HEADING + 'Tour[^note]\n\n[^note]: [garden&#32;notes](u "garden notes")\n',
                False,
                False,
                True,
            ),
            id="definition-link-metadata",
        ),
    ],
)
def test_reference_footnote_units(
    example: reference.Example, core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Require a live path to a definition and both evidence legs for the phrase."""
    reference.verify_example(example, core, monkeypatch, tmp_path)


@pytest.mark.parametrize(
    ("source", "phrase_present"),
    [
        pytest.param(
            (
                "Tour[^note]\n\n"
                "[^note]: | [garden &amp; notes](u) [garden &amp;amp; notes](u) | Other |\n"
                "    | --- | --- |\n"
            ),
            True,
            id="same-cell",
        ),
        pytest.param(
            (
                "Tour[^note]\n\n"
                "[^note]: | [garden &amp; notes](u) | [garden &amp;amp; notes](u) |\n"
                "    | --- | --- |\n"
            ),
            False,
            id="separate-cells-in-one-definition",
        ),
        pytest.param(
            (
                "Tour[^seed] and[^map]\n\n"
                "[^seed]: [garden &amp; notes](u)\n"
                "[^map]: [garden &amp;amp; notes](u)\n"
            ),
            False,
            id="separate-definitions",
        ),
    ],
)
def test_reference_footnote_same_unit_evidence(
    source: str, phrase_present: bool, core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Require both witnesses in the same unit even when all notes are reachable."""
    reference.verify_example(
        reference.Example(
            HEADING + source,
            phrase_present,
            True,
            True,
            phrase_text="garden &amp; notes",
        ),
        core,
        monkeypatch,
        tmp_path,
    )


def test_tab_after_multibyte_footnote_preserves_authored_html_position(core: Any) -> None:
    document = "Ref [^\u00e9].\n\n[^\u00e9]: -\tx <i>\n"
    findings = core.find_raw_html("CLAUDE.md", document)

    assert [(finding.line, finding.column, finding.kind) for finding in findings] == [
        (3, 11, "raw-html")
    ]


@pytest.mark.parametrize("label", ["\u00e9", "\u6f22", "\0", "\ufffd"])
def test_multibyte_footnote_distinguishes_literal_and_authored_html(core: Any, label: str) -> None:
    document = (
        f"Ref [^{label}].\n\n[^{label}]: > -\t```trace\n"
        "    >    <i>\n    >    ```\n    >    <b>\nTail\n"
    )
    findings = core.find_raw_html("CLAUDE.md", document)

    assert [(finding.line, finding.column, finding.preview) for finding in findings] == [
        (6, 10, "<b>")
    ]


@pytest.mark.parametrize("label", ["\0", "\ufffd"])
@pytest.mark.parametrize("padding, live", [("     ", True), (" -     ", False)])
def test_replacement_width_footnote_label_keeps_native_html_classification(
    core: Any, label: str, padding: str, live: bool
) -> None:
    document = f"Ref [^{label}].\n\n[^{label}]:{padding}<i>\nTAIL <b>\n"
    findings = core.find_raw_html("CLAUDE.md", document)

    expected = [(3, 11, "<i>"), (4, 6, "<b>")] if live else [(4, 6, "<b>")]
    assert [(finding.line, finding.column, finding.preview) for finding in findings] == expected
