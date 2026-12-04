"""Exact enabled test definitions and parameter IDs for issue #911."""

from itertools import product

TESTS = {
    "tests/instruction_rendered_reference_cli.py": {
        "test_reference_configured_child": [
            "working-standalone",
            "working-downstream",
            "working-upstream-template",
            "missing-cmark-standalone",
            "missing-cmark-downstream",
            "missing-cmark-upstream-template",
            "missing-html-standalone",
            "missing-html-downstream",
            "missing-html-upstream-template",
            "missing-both-standalone",
            "missing-both-downstream",
            "missing-both-upstream-template",
            "broken-cmark-import-standalone",
            "broken-cmark-import-downstream",
            "broken-cmark-import-upstream-template",
            "broken-html-import-standalone",
            "broken-html-import-downstream",
            "broken-html-import-upstream-template",
            "broken-native-load-standalone",
            "broken-native-load-downstream",
            "broken-native-load-upstream-template",
            "wrong-cmark-standalone",
            "wrong-cmark-downstream",
            "wrong-cmark-upstream-template",
            "wrong-html-standalone",
            "wrong-html-downstream",
            "wrong-html-upstream-template",
            "wrong-native-standalone",
            "wrong-native-downstream",
            "wrong-native-upstream-template",
            "missing-option-standalone",
            "missing-option-downstream",
            "missing-option-upstream-template",
            "missing-extension-standalone",
            "missing-extension-downstream",
            "missing-extension-upstream-template",
        ],
    },
    "tests/test_instruction_rendered_reference.py": {
        "test_authoring_destination_depth_matches_native_grammar": [
            "inline-32",
            "inline-33",
            "reference-32",
            "reference-33",
        ],
        "test_authoring_block_boundaries_match_native_grammar": [
            "bare-bullet",
            "invalid-delimiter",
            "framed-table",
            "quote-table",
            "list-table",
            "lazy-underline",
            "partial-quote",
            "explicit-quote",
            "adjacent-note",
            "thematic",
        ],
        "test_rendered_fallback_uses_projected_metadata_and_original_body": [
            "lf-dash",
            "lf-dot",
            "crlf-dash",
            "crlf-dot",
        ],
        "test_rendered_metadata_cannot_activate_body_scanner_state": [
            "lf-comment",
            "lf-fence",
            "lf-tick",
            "crlf-comment",
            "crlf-fence",
            "crlf-tick",
        ],
        "test_rendered_html_pinned_builder_accepts_exact_fragment_limit": [""],
        "test_reference_content_units": [
            "visible-label",
            "title",
            "image-alt",
            "reference-key",
            "quote",
            "separate-items",
            "separate-cells",
            "ordinary-structural",
            "formatted-heading",
        ],
        "test_reference_generated_coordinates": [
            "paragraph-plain-lf",
            "paragraph-plain-crlf",
            "paragraph-bom-lf",
            "paragraph-bom-crlf",
            "bullet-plain-lf",
            "bullet-plain-crlf",
            "bullet-bom-lf",
            "bullet-bom-crlf",
            "ordered-plain-lf",
            "ordered-plain-crlf",
            "ordered-bom-lf",
            "ordered-bom-crlf",
            "atx-plain-lf",
            "atx-plain-crlf",
            "atx-bom-lf",
            "atx-bom-crlf",
        ],
    },
}


CHILD_DEFINITIONS = frozenset(
    {
        "tests/instruction_rendered_reference_cli.py::test_reference_configured_child",
    }
)

# Keep the required axes here independently of the fixture generator.
GRAMMAR_PREFIXES = ("paragraph", "bullet", "ordered", "bom")
GRAMMAR_LABELS = (
    "plain",
    "escaped-bracket",
    "code",
    "code-lf",
    "nested-brackets",
    "image",
    "inline-html",
    "angle-autolink",
    "space-break",
    "escaped-break",
    "soft-break",
    "unicode",
)
GRAMMAR_TAILS = (
    "destination",
    "angle-destination",
    "title-lf",
    "title-brackets",
    "title-parens",
    "reference",
    "collapsed",
    "shortcut",
)
GRAMMAR_CONTINUATIONS = (
    "same-row",
    "next-row",
    "angle-autolink",
    "bare-autolink",
    "html-lf",
)

inline_cases: list[str] = []
html_cases: list[str] = []
for prefix, label, tail, continuation in product(
    GRAMMAR_PREFIXES, GRAMMAR_LABELS, GRAMMAR_TAILS, GRAMMAR_CONTINUATIONS
):
    case = f"{prefix}-{label}-{tail}-{continuation}"
    if label == "inline-html" or continuation == "html-lf":
        html_cases.append(case)
    else:
        inline_cases.append(case)

TESTS["tests/test_instruction_rendered_reference_grammar.py"] = {
    "test_reference_generated_inline_grammar": inline_cases,
    "test_reference_generated_authored_html": html_cases,
}

TESTS["tests/test_instruction_rendered_reference.py"].update(
    {
        "test_reference_heading_delimiters": [
            "literal-closing-markers",
            "exclude-closing-markers-from-rendered-phrase",
            "keep-unseparated-hash",
            "tab-separators",
            "excess-opening-depth",
            "double-quoted-heading-title",
            "single-quoted-heading-title",
            "parenthesized-heading-title",
            "heading-link-destination",
        ],
        "test_reference_source_eligibility": [
            "retained-table-heading-cell",
            "retained-table-body-cell",
            "table-overflow-cell",
            "separate-table-rows",
            "front-matter-only",
            "body-after-front-matter",
            "comment-only",
            "comment-gap",
            "fenced-example",
            "indented-example",
            "tab-indented-heading-example",
            "unsupported-inline-mark",
            "reference-definition-only",
            "nested-quote",
            "lazy-quote",
            "ordinary-less-than",
            "escaped-greater-than",
            "two-independent-entity-witnesses",
        ],
        "test_reference_literal_physical_rows": [
            "soft-break-plain-lf",
            "soft-break-plain-crlf",
            "soft-break-bom-lf",
            "soft-break-bom-crlf",
            "space-hard-break-plain-lf",
            "space-hard-break-plain-crlf",
            "space-hard-break-bom-lf",
            "space-hard-break-bom-crlf",
            "escape-hard-break-plain-lf",
            "escape-hard-break-plain-crlf",
            "escape-hard-break-bom-lf",
            "escape-hard-break-bom-crlf",
            "comment-before-break-plain-lf",
            "comment-before-break-plain-crlf",
            "comment-before-break-bom-lf",
            "comment-before-break-bom-crlf",
            "literal-double-space-plain-lf",
            "literal-double-space-plain-crlf",
            "literal-double-space-bom-lf",
            "literal-double-space-bom-crlf",
            "nbsp-is-distinct-plain-lf",
            "nbsp-is-distinct-plain-crlf",
            "nbsp-is-distinct-bom-lf",
            "nbsp-is-distinct-bom-crlf",
            "literal-nbsp-plain-lf",
            "literal-nbsp-plain-crlf",
            "literal-nbsp-bom-lf",
            "literal-nbsp-bom-crlf",
            "case-sensitive-plain-lf",
            "case-sensitive-plain-crlf",
            "case-sensitive-bom-lf",
            "case-sensitive-bom-crlf",
        ],
        "test_reference_rejects_inconsistent_source_rows": [
            "missing-row",
            "extra-row",
            "changed-row",
            "bad-span",
        ],
        "test_reference_excludes_inapplicable_file_before_loading": [""],
    }
)
TESTS["tests/test_instruction_rendered_reference_footnotes.py"] = {
    "test_reference_footnote_units": [
        "live-reference",
        "heading-reference",
        "table-reference",
        "unreferenced-definition",
        "omitted-definition",
        "quoted-reference",
        "lazy-quoted-reference",
        "image-reference",
        "hidden-reference",
        "comment-reference",
        "fenced-reference",
        "quoted-definition",
        "live-transitive-reference",
        "hidden-transitive-reference",
        "unrooted-reference-cycle",
        "rooted-reference-cycle",
        "same-note-distinct-blocks",
        "distinct-footnote-definitions",
        "definition-link-metadata",
    ],
    "test_reference_footnote_same_unit_evidence": [
        "same-cell",
        "separate-cells-in-one-definition",
        "separate-definitions",
    ],
}
