"""Exercise the live required-phrase loop across generated inline grammar."""

from __future__ import annotations

from importlib.util import find_spec
from itertools import product
from pathlib import Path
from typing import Any

from tests import test_instruction_rendered_reference as reference
from tests._instruction_rendered_reference_recording import OBSERVER, observe_reference
from tests._pytest_compat import pytest

core = reference.core

pytestmark = [pytest.mark.upstream_template_only, pytest.mark.slow]

PREFIXES = {
    "paragraph": "p ",
    "bullet": "- Before ",
    "ordered": "1. ",
    "bom": "\ufeff  p ",
}
LABELS = {
    "plain": "text",
    "escaped-bracket": r"\] trailing",
    "code": "`x]y`",
    "code-lf": "`x\ny`",
    "nested-brackets": "[unlinked]",
    "image": "![alt](img)",
    "inline-html": "a <i title='x]y'>y</i>",
    "angle-autolink": "<https://example.com/a[b]>",
    "space-break": "x  \ny",
    "escaped-break": "x\\\ny",
    "soft-break": "x\ny",
    "unicode": "é 🍉",
}
TAILS = {
    "destination": "(url)",
    "angle-destination": "(<target path>)",
    "title-lf": '(url "a\nb")',
    "title-brackets": "(url 'a ](x) title')",
    "title-parens": "(url (title))",
    "reference": "[ref]",
    "collapsed": "[]",
    "shortcut": "",
}
CONTINUATIONS = {
    "same-row": " ",
    "next-row": "\n  ",
    "angle-autolink": " <https://example.com/a[b]> ",
    "bare-autolink": "\nwww.example.com/a[ ",
    "html-lf": ' a <i\n data-x="[">a</i> ',
}


@pytest.fixture(scope="module", autouse=True)
def reference_packages_present() -> None:
    """Skip setup cheaply in ordinary pytest when an optional package is absent."""
    # Strict reference runs record the real caller lookup, including failures.
    # These top-level spec checks only avoid unnecessary fixture I/O in pytest.
    if OBSERVER.get() is not None:
        return
    for package in ("cmarkgfm", "html5lib"):
        if find_spec(package) is None:
            pytest.skip(f"{package} is unavailable on the import path")


def grammar_examples(*, authored_html: bool) -> list[Any]:
    """Supply explicit grammar IDs and one independently visible phrase per document."""
    examples = []
    for prefix, label, tail, continuation in product(PREFIXES, LABELS, TAILS, CONTINUATIONS):
        has_authored_html = label == "inline-html" or continuation == "html-lf"
        if has_authored_html != authored_html:
            continue
        # Keep the heading after the reference definitions so the BOM stays
        # on the first row, immediately before the source being tested.
        source = (
            f"{PREFIXES[prefix]}[{LABELS[label]}]{TAILS[tail]}"
            f"{CONTINUATIONS[continuation]}[{reference.PHRASE}](u)\n\n"
            "[ref]: url\n[text]: url\n\n## Stable\n"
        )
        authored_tags: list[str] = []
        if label == "inline-html":
            authored_tags.extend(("<i title='x]y'>", "</i>"))
        if continuation == "html-lf":
            authored_tags.extend(('<i\n data-x="[">', "</i>"))
        parameter = f"{prefix}-{label}-{tail}-{continuation}"
        examples.append(
            pytest.param(
                reference.Example(source, True, True, True, authored_tags=tuple(authored_tags)),
                id=parameter,
            )
        )
    return examples


@pytest.mark.parametrize("example", grammar_examples(authored_html=False))
def test_reference_generated_inline_grammar(
    example: reference.Example, core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Prove the final link is live through each combination of Markdown grammar."""
    reference.verify_example(example, core, monkeypatch, tmp_path)


@pytest.mark.parametrize("example", grammar_examples(authored_html=True))
def test_reference_generated_authored_html(
    example: reference.Example, core: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    """Prove rendered visibility and the independent file-authoring failures."""
    original_render = core.support.render_native_unit_text

    def render(tree: Any, indices: tuple[int, ...], **kwargs: Any) -> dict[int, str]:
        authored = kwargs["authored_html_units"]
        assert authored
        result: dict[int, str] = original_render(tree, indices, **kwargs)
        boundaries = kwargs["hidden_html_boundaries"]
        assert boundaries == dict.fromkeys(authored, (False, False))
        observe_reference("authored_html_visibility", tokens=len(boundaries))
        return result

    monkeypatch.setattr(core.support, "render_native_unit_text", render)
    reference.verify_example(example, core, monkeypatch, tmp_path)
