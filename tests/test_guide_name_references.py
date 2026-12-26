"""Check source-text claims about code definitions in instruction files.

Support backticked names, comma/and/or lists, singular descriptors, in/of,
multiline claims, and paragraph-local "in the same file" in ordinary prose.
Retain existing block handling and complete leading-definition skipping.
Suppress simple full-reference identifiers at use sites within a guarded
subset; this does not guarantee rendered-Markdown coverage.
The pipe and URL guards apply to the entire remaining block, including text inside code spans.

Tables and interactions among links, reference identifiers, autolinks,
HTML, and unusual whitespace remain unsupported. They can cause false
failures, missed claims, or hidden paths replacing same-file targets.

Write claims in separate prose paragraphs with explicit paths.
Keep claim-like text and backticked paths out of reference identifiers.
"""

from __future__ import annotations

import ast
import errno
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from string import punctuation
from typing import IO, Any, NamedTuple

import pytest

# Keep candidate spans intact, including Unicode combining characters. Validate each name below.
_IDENTIFIER = r"(?:[A-Za-z_$]|[^\x00-\x7f\s])(?:[A-Za-z_0-9$]|[^\x00-\x7f\s])*"
_QUALIFIED_NAME = rf"{_IDENTIFIER}(?:\.{_IDENTIFIER})*"
_CALL_SUFFIX = r"(?:\(\))?"
_CODE_NAME = re.compile(rf"(?P<name>{_QUALIFIED_NAME}){_CALL_SUFFIX}")
_PROSE_SPACE = r"(?:\s|(?<!\\)\\\n)"
_NAME_SEPARATOR = re.compile(
    rf"(?:{_PROSE_SPACE}*,{_PROSE_SPACE}*(?:(?i:and|or){_PROSE_SPACE}+)?"
    rf"|{_PROSE_SPACE}+(?i:and|or){_PROSE_SPACE}+)"
)
_CONNECTOR = re.compile(
    rf"{_PROSE_SPACE}+(?:(?P<method_owner>(?i:method){_PROSE_SPACE}+(?i:of))"
    rf"|(?i:method){_PROSE_SPACE}+(?i:in)"
    rf"|(?:(?i:helper|function|class|constant){_PROSE_SPACE}+)?(?i:in|of)){_PROSE_SPACE}+"
)
_SAME_FILE = re.compile(rf"(?i:the){_PROSE_SPACE}+(?i:same){_PROSE_SPACE}+(?i:file)\b")
_CODE_SPAN = re.compile(r"(?P<delimiter>`+(?!`))(?P<span>.*?)(?<!`)(?P=delimiter)(?!`)", re.DOTALL)
_SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".cjs"}
_HTML_ATTRIBUTE = (
    r"""[A-Za-z_:][A-Za-z0-9_.:-]*(?:[ \t\n]*=[ \t\n]*(?:"[^"]*"|'[^']*'|[^ \t\n"'=<>`]+))?"""
)
_HTML_OPEN_TAG = rf"<[A-Za-z][A-Za-z0-9-]*(?:[ \t\n]+{_HTML_ATTRIBUTE})*[ \t\n]*/?>"
_LINK_SPACE = re.compile(r"[ \t]*(?:\n[ \t]*)?")
_LINK_ANGLE_DESTINATION = re.compile(r"<(?:\\[<>\\]|[^\\<>\n]|\\(?![<>\\]))*>")
_LINK_TITLE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\((?:\\.|[^()\\])*\)', re.DOTALL)
_REFERENCE = re.compile(
    r"(?<!\\)(?:\\\\)*\\(?P<escaped>[`<!\[\]])"
    rf"|(?P<html_tag>{_HTML_OPEN_TAG})"
    r"|(?P<html_comment><!--(?:-?>)?)"
    r"|(?P<link_open>!?\[)|(?P<link_close>\])"
    rf"|(?<!`){_CODE_SPAN.pattern}",
    re.DOTALL,
)
_REFERENCE_DEFINITION_LABEL = re.compile(
    r"[ \t]*\[(?P<label>(?:\\[\\\[\]]|[^\[\]\\]|\\(?![\\\[\]])){1,999})\]:"
)
_SIMPLE_REFERENCE = re.compile(r"!?\[([^\[\]]*)\]\[([^\[\]]*)\]")
_LINE_END = re.compile(r"[ \t]*(?:\n|$)")
_LIST_MARKER = r"(?:[-+*]|\d{1,9}[.)])(?:[ \t]+|$)"
_HTML_LITERAL_TAGS = r"(?:pre|script|style|textarea)"
_HTML_LITERAL_END = re.compile(rf"</{_HTML_LITERAL_TAGS}>", re.ASCII | re.IGNORECASE)
_HTML_COMMENT_END = re.compile(r"-->")
_HTML_PROCESSING_END = re.compile(r"\?>")
_HTML_DECLARATION_END = re.compile(r">")
_HTML_CDATA_END = re.compile(r"\]\]>")
_HTML_BLANK_END = re.compile(r"^[ \t]*$")
_HTML_BLOCK_TAGS = (
    r"address|article|aside|base|basefont|blockquote|body|caption|center|col|"
    r"colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|"
    r"frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|"
    r"noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|"
    r"tfoot|th|thead|title|tr|track|ul"
)
_HTML_BLOCK_TAG = rf"</?(?ai:{_HTML_BLOCK_TAGS})(?=[ \t>]|/>|$)"
_HTML_INTERRUPT = (
    rf"<!--|<(?ai:{_HTML_LITERAL_TAGS})(?=[ \t>]|$)|<\?|<![A-Za-z]|<!\[CDATA\[|{_HTML_BLOCK_TAG}"
)
_HTML_STANDALONE = (
    rf"(?:(?!<(?ai:{_HTML_LITERAL_TAGS})(?=[ \t/>])){_HTML_OPEN_TAG}|"
    r"</[A-Za-z][A-Za-z0-9-]*[ \t]*>)[ \t]*$"
)
_BLOCK_START = re.compile(
    r"(?P<thematic_break> *(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}))$"
    r"|(?P<literal_indent>[ \t]*)(?:(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)$"
    rf"|(?P<html_opener>{_HTML_INTERRUPT})|(?P<html_standalone>{_HTML_STANDALONE}))"
    rf"|(?P<list_indent>[ \t]*)(?P<list_marker>{_LIST_MARKER})"
    r"|[ \t]*#{1,6}(?:[ \t]+|$)(?P<heading_text>[^\n]*)$"
)
_BLOCK_PREFIX = re.compile(r"[ \t>]+")
_SETEXT_UNDERLINE = re.compile(r" *(?:=+|-+)[ \t]*$")
_QUOTE_MARKER = re.compile(r"( *)> ?")
_QUOTE_PREFIX = re.compile(r"(?: {0,3}> ?)+")
# Unicode ID_Start/ID_Continue and ECMAScript's additional identifier characters.
# https://tc39.es/ecma262/multipage/ecmascript-language-lexical-grammar.html#sec-names-and-keywords
# https://www.unicode.org/Public/17.0.0/ucd/PropList.txt
_IDENTIFIER_START_CATEGORIES = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl"}
_IDENTIFIER_CONTINUE_CATEGORIES = {"Mn", "Mc", "Nd", "Pc"}
_IDENTIFIER_EXTRA_START = "$_\u1885\u1886\u2118\u212e\u309b\u309c"
_IDENTIFIER_EXTRA_CONTINUE = "\u00b7\u0387\u1369\u136a\u136b\u136c\u136d\u136e\u136f\u1370\u1371\u19da\u200c\u200d\u30fb\uff65"
_GENERIC_PATH = re.compile(r"<[A-Za-z_][\w.-]*(?: +[\w.-]+)*>")


class CodeReference(NamedTuple):
    """A symbol occurrence at its physical instruction line."""

    name: str
    path: str
    line: int


def is_concrete_source_path(path: str) -> bool:
    """Include concrete code paths and skip template path placeholders."""
    return (
        "/" in path
        and PurePosixPath(path).suffix in _SOURCE_SUFFIXES
        and not _GENERIC_PATH.search(path)
        and "*" not in path
        and "?" not in path
    )


def begin_list_item(indents: list[int], padding: str, marker: str, column_offset: int) -> bool:
    """Record the content column and identify code after excess marker padding."""
    prefix = " " * column_offset + padding
    marker_indent = len(prefix.expandtabs(4)) - column_offset
    while indents[-1] > marker_indent:
        indents.pop()
    marker_end = marker_indent + len(marker.rstrip(" \t"))
    content_indent = len((prefix + marker).expandtabs(4)) - column_offset
    indented_code = content_indent - marker_end > 4
    indents.append(marker_end + 1 if indented_code else content_indent)
    return indented_code


def leading_quote_markers(line: str, quote_lists: list[list[int]]) -> list[re.Match[str]]:
    """Read quote markers at ordinary or active list-relative indentation."""
    markers: list[re.Match[str]] = []
    offset = 0
    while (marker := _QUOTE_MARKER.match(line, offset)) is not None:
        depth = len(markers)
        indent = len(marker[1])
        list_indents = quote_lists[depth] if depth < len(quote_lists) else [0]
        if indent > 3 and not any(n <= indent <= n + 3 for n in list_indents):
            break
        markers.append(marker)
        offset = marker.end()
    return markers


def html_block_end(opening: re.Match[str]) -> re.Pattern[str]:
    """Get the end condition for the HTML block that opened on this line."""
    opener = opening["html_opener"]
    if opener is None:
        return _HTML_BLANK_END
    if opener == "<!--":
        return _HTML_COMMENT_END
    if opener == "<?":
        return _HTML_PROCESSING_END
    if opener == "<![CDATA[":
        return _HTML_CDATA_END
    if opener.startswith("<!"):
        return _HTML_DECLARATION_END
    if re.fullmatch(rf"<{_HTML_LITERAL_TAGS}", opener, re.ASCII | re.IGNORECASE):
        return _HTML_LITERAL_END
    return _HTML_BLANK_END


class ProseBlock(NamedTuple):
    """Instruction prose and whether it can start with a reference definition."""

    line: int
    text: str
    accepts_definitions: bool = True


def prose_paragraphs(content: str) -> Iterator[ProseBlock]:
    """Yield prose and its starting line outside literal blocks."""
    paragraph: list[str] = []
    start_line = 1
    quote_depth = 0
    opened_literal: str | re.Pattern[str] | None = None
    literal_indent = 0
    quote_lists = [[0]]
    quote_floors: list[int] = []
    lines = content.split("\n")
    for line_number, raw_line in enumerate(lines, 1):
        prefix = _BLOCK_PREFIX.match(raw_line)
        if prefix is not None and "\t" in prefix[0]:
            # A quote consumes one column of padding even if a tab supplied more.
            raw_line = prefix[0].expandtabs(4) + raw_line[prefix.end() :]
        quote_markers = leading_quote_markers(raw_line, quote_lists)
        for index, (quote_marker, floor) in enumerate(
            zip(quote_markers, quote_floors, strict=False)
        ):
            if len(quote_marker[1]) < floor:
                # A dedented quote marker starts a new container outside that list item.
                if paragraph:
                    yield ProseBlock(start_line, "\n".join(paragraph))
                    paragraph.clear()
                del quote_lists[index + 1 :]
                del quote_floors[index:]
                quote_depth = index
                opened_literal = None
                quote_markers = leading_quote_markers(raw_line, quote_lists)
                break
        depth = len(quote_markers)
        column_offset = quote_markers[-1].end() if quote_markers else 0
        line = raw_line[column_offset:]
        list_indents = quote_lists[-1]
        boundary = _BLOCK_START.match(line)
        fence = boundary["fence"] if boundary else None
        if opened_literal is not None and depth >= quote_depth:
            prefix_end = quote_markers[quote_depth - 1].end() if quote_depth else 0
            literal_line = raw_line[prefix_end:].expandtabs(4)
            indentation = len(literal_line) - len(literal_line.lstrip(" "))
            if not literal_line.strip(" \t") or indentation >= literal_indent:
                if isinstance(opened_literal, re.Pattern):
                    if opened_literal.search(literal_line):
                        opened_literal = None
                    continue
                # Extra quote markers within a fence are part of its literal content.
                if (
                    depth == quote_depth
                    and boundary is not None
                    and fence is not None
                    and indentation <= literal_indent + 3
                    and fence.startswith(opened_literal)
                    and not boundary["info"].strip(" \t")
                ):
                    opened_literal = None
                continue
            while list_indents[-1] > indentation:
                list_indents.pop()
        opened_literal = None

        if paragraph and depth == quote_depth and _SETEXT_UNDERLINE.fullmatch(line):
            indent = len(line) - len(line.lstrip(" "))
            if list_indents[-1] <= indent <= list_indents[-1] + 3:
                yield ProseBlock(start_line, "\n".join(paragraph))
                paragraph.clear()
                continue

        if paragraph and depth <= quote_depth and boundary is not None:
            indent = len(line) - len(line.lstrip(" "))
            can_interrupt = any(n <= indent <= n + 3 for n in quote_lists[depth])
            marker = boundary["list_marker"]
            if (
                depth == quote_depth
                and marker
                and marker[0].isdigit()
                and indent >= quote_lists[depth][-1]
            ):
                can_interrupt = can_interrupt and int(marker.rstrip(" .)\t")) == 1
            if (
                not can_interrupt
                or boundary["html_standalone"] is not None
                or (fence is not None and fence.startswith("`") and "`" in boundary["info"])
            ):
                boundary = None
        if depth < quote_depth and paragraph and line.strip(" \t") and boundary is None:
            depth = quote_depth  # A lazy continuation can omit a quote marker.
        if depth != quote_depth:
            if paragraph:
                yield ProseBlock(start_line, "\n".join(paragraph))
                paragraph.clear()
            if depth > quote_depth:
                indent = len(quote_markers[quote_depth][1])
                while list_indents[-1] > indent:
                    list_indents.pop()
                quote_floors.append(list_indents[-1])
                quote_floors.extend([0] * (depth - quote_depth - 1))
                quote_lists.extend([0] for _ in range(depth - quote_depth))
            else:
                del quote_lists[depth + 1 :]
                del quote_floors[depth:]
            quote_depth = depth
            list_indents = quote_lists[-1]

        ends_paragraph = boundary is not None and (
            boundary["heading_text"] is not None or boundary["thematic_break"] is not None
        )
        if (not paragraph or ends_paragraph) and line.strip(" \t"):
            indent = len(line) - len(line.lstrip(" "))
            while list_indents[-1] > indent:
                list_indents.pop()
            # Indented code can start after a block boundary, but cannot interrupt prose.
            if not paragraph and indent >= list_indents[-1] + 4:
                continue

        while boundary is not None and boundary["list_marker"] is not None:
            marker = boundary["list_marker"]
            padding = boundary["list_indent"]
            item = line[boundary.end() :]
            if not item and paragraph and len(padding) >= list_indents[-1]:
                # An empty item cannot interrupt a paragraph in its current container.
                boundary = None
                break
            if paragraph:
                yield ProseBlock(start_line, "\n".join(paragraph))
                paragraph.clear()
            if not item:
                begin_list_item(list_indents, padding, marker.rstrip(" \t") + " ", column_offset)
                next_line = lines[line_number].expandtabs(4) if line_number < len(lines) else ""
                if quote_depth:
                    next_quotes = leading_quote_markers(next_line, quote_lists)
                    if len(next_quotes) >= quote_depth:
                        next_line = next_line[next_quotes[quote_depth - 1].end() :]
                if not next_line.strip(" \t"):
                    list_indents.pop()
                line = ""
                boundary = None
                break
            if begin_list_item(list_indents, padding, marker, column_offset):
                line = ""
                boundary = None
                break
            item_column = column_offset + list_indents[-1]
            prefix = _BLOCK_PREFIX.match(item)
            if prefix is not None and "\t" in prefix[0]:
                columns = (" " * item_column + prefix[0]).expandtabs(4)
                item = columns[item_column:] + item[prefix.end() :]
            item_quote = _QUOTE_PREFIX.match(item)
            if item_quote is None:
                # Keep list-relative columns when classifying the item's first block.
                line = " " * list_indents[-1] + item
            else:
                nested_depth = item_quote[0].count(">")
                quote_floors.append(list_indents[-1])
                quote_floors.extend([0] * (nested_depth - 1))
                quote_lists.extend([0] for _ in range(nested_depth))
                quote_depth += nested_depth
                list_indents = quote_lists[-1]
                column_offset = item_column + item_quote.end()
                line = item[item_quote.end() :]
                if len(line) - len(line.lstrip(" ")) >= 4:
                    line = ""
                    boundary = None
                    break
            boundary = _BLOCK_START.match(line)

        if boundary is not None and (literal := boundary["literal_indent"]) is not None:
            indent = len(literal.expandtabs(4))
            enclosing_indent = next(
                (n for n in reversed(list_indents) if n <= indent <= n + 3), None
            )
            fence = boundary["fence"]
            if (
                enclosing_indent is None
                or (fence is not None and fence.startswith("`") and "`" in boundary["info"])
                or (paragraph and boundary["html_standalone"] is not None)
            ):
                boundary = None
            else:
                while list_indents[-1] > enclosing_indent:
                    list_indents.pop()
                literal_indent = enclosing_indent
                if fence is not None:
                    opened_literal = fence
                else:
                    end = html_block_end(boundary)
                    if not end.search(line):
                        opened_literal = end

        if boundary is not None or not line.strip(" \t"):
            if paragraph:
                yield ProseBlock(start_line, "\n".join(paragraph))
                paragraph.clear()
            if (
                boundary is None
                or opened_literal is not None
                or boundary["literal_indent"] is not None
            ):
                continue
            heading = boundary["heading_text"]
            if heading is not None:
                yield ProseBlock(line_number, heading, accepts_definitions=False)
                continue
            if boundary["thematic_break"] is not None:
                continue
        if not paragraph:
            start_line = line_number
        paragraph.append(line)
    if paragraph:
        yield ProseBlock(start_line, "\n".join(paragraph))


def is_code_identifier(name: str) -> bool:
    """Accept a displayed identifier from either supported source language."""
    if name.isidentifier():
        return True
    # U+2E2F has category Lm but is excluded from both Unicode identifier properties.
    if "\u2e2f" in name:
        return False
    first, rest = name[0], name[1:]
    if (
        first not in _IDENTIFIER_EXTRA_START
        and unicodedata.category(first) not in _IDENTIFIER_START_CATEGORIES
    ):
        return False
    return all(
        char in _IDENTIFIER_EXTRA_START
        or char in _IDENTIFIER_EXTRA_CONTINUE
        or unicodedata.category(char) in _IDENTIFIER_START_CATEGORIES
        or unicodedata.category(char) in _IDENTIFIER_CONTINUE_CATEGORIES
        for char in rest
    )


def link_destination_end(text: str, position: int) -> int | None:
    """Read the destination syntax shared by inline links and reference definitions."""
    if text.startswith("<", position):
        destination = _LINK_ANGLE_DESTINATION.match(text, position)
        if destination is None:
            return None
        position = destination.end()
    else:
        depth = 0
        while position < len(text):
            character = text[position]
            if ord(character) <= 32 or character == "\x7f" or (character == ")" and depth == 0):
                break
            if character == "\\" and position + 1 < len(text) and text[position + 1] in punctuation:
                position += 2
                continue
            if character == "(":
                depth += 1
                if depth > 32:
                    return None
            elif character == ")":
                depth -= 1
            position += 1
        if depth:
            return None
    return position


def inline_link_end(text: str, opening: int) -> int | None:
    """Read a complete link destination and optional title after the label."""
    if not text.startswith("(", opening):
        return None
    initial_space = _LINK_SPACE.match(text, opening + 1)
    assert initial_space is not None
    position = initial_space.end()
    destination = link_destination_end(text, position)
    if destination is None:
        return None
    position = destination
    after_destination = _LINK_SPACE.match(text, position)
    assert after_destination is not None
    end = after_destination.end()
    if text.startswith(")", end):
        return end + 1
    if end == position:
        return None
    title = _LINK_TITLE.match(text, end)
    if title is None:
        return None
    trailing_space = _LINK_SPACE.match(text, title.end())
    assert trailing_space is not None
    end = trailing_space.end()
    return end + 1 if text.startswith(")", end) else None


def reference_definition_end(text: str, start: int) -> int | None:
    """Find a complete reference definition at the start of a prose block."""
    label = _REFERENCE_DEFINITION_LABEL.match(text, start)
    if label is None:
        return None
    raw_label = label["label"]
    if len(raw_label) > 999 or not raw_label.strip(" \t\n"):
        return None
    if re.fullmatch(r"\^[^ \t\n]+", raw_label):
        return None  # A GFM footnote definition has a visible body.
    space = _LINK_SPACE.match(text, label.end())
    assert space is not None
    destination = link_destination_end(text, space.end())
    if destination is None or destination == space.end():
        return None
    separator = _LINK_SPACE.match(text, destination)
    assert separator is not None
    if separator.end() != destination:
        title = _LINK_TITLE.match(text, separator.end())
        if title is not None and (end := _LINE_END.match(text, title.end())) is not None:
            return end.end()
    end = _LINE_END.match(text, destination)
    return end.end() if end is not None else None


def simple_reference_key(label: str) -> str | None:
    """Normalize only nonempty, unescaped ASCII reference labels up to 999 characters."""
    if (
        re.fullmatch(r"[ -~\t\n]{1,999}", label) is None
        or any(character in label for character in "[]\\<>")
        or not label.strip(" \t\n")
    ):
        return None
    return re.sub(r"[ \t\n]+", " ", label.strip(" \t\n")).lower()


def simple_reference_keys(blocks: list[ProseBlock]) -> set[str]:
    """Collect eligible keys from complete leading definitions throughout the document."""
    keys: set[str] = set()
    for _, paragraph, accepts_definitions in blocks:
        offset = 0
        while (
            accepts_definitions and (end := reference_definition_end(paragraph, offset)) is not None
        ):
            label = _REFERENCE_DEFINITION_LABEL.match(paragraph, offset)
            assert label is not None
            key = simple_reference_key(label["label"])
            destination = paragraph[label.end() : end].strip(" \t\n")
            if key is not None and re.fullmatch(r"[A-Za-z0-9/_#.%?=&:+~-]+", destination):
                keys.add(key)
            offset = end
    return keys


def simple_reference_suffixes(text: str, offset: int, keys: set[str]) -> dict[int, int]:
    """Return identifier intervals within the guarded source-text subset."""
    # Complex references deliberately fall back to checking, even at the cost of false failures.
    if any(character in text[offset:] for character in "\\<>|"):
        return {}
    if re.search(r"(?i:https?://|www\.)", text[offset:]) is not None:
        return {}
    suffixes: dict[int, int] = {}
    while offset < len(text):
        if text[offset] == "`":
            span = _CODE_SPAN.match(text, offset)
            if span is None:
                return {}
            offset = span.end()
        elif text[offset] == "[" or text.startswith("![", offset):
            if offset and text[offset - 1] not in " \t\n":
                return {}
            reference = _SIMPLE_REFERENCE.match(text, offset)
            if (
                reference is None
                or any(
                    not " " <= character <= "~" or character == "`" for character in reference[1]
                )
                or simple_reference_key(reference[2]) not in keys
            ):
                return {}
            suffixes[reference.start(2) - 1] = reference.end()
            offset = reference.end()
        elif text[offset] == "]":
            return {}
        else:
            offset += 1
    return suffixes


def code_span_value(span: re.Match[str]) -> tuple[str, int]:
    """Return normalized Markdown code and the source offset of its first character."""
    value = span["span"].replace("\n", " ")
    start = span.start("span")
    if value.startswith(" ") and value.endswith(" ") and value.strip(" "):
        return value[1:-1], start + 1
    return value, start


class CodeClaim(NamedTuple):
    """One syntactic claim and the location where prose scanning should resume."""

    names: list[tuple[str, int]]
    path: str | None
    end: int


def code_claim(paragraph: str, first: re.Match[str], previous_path: str | None) -> CodeClaim | None:
    """Read a claim from whole code spans without inspecting the prose inside a span."""
    value, start = code_span_value(first)
    if (name := _CODE_NAME.fullmatch(value)) is None:
        return None
    names = [(name["name"], start)]
    end = first.end()
    while (separator := _NAME_SEPARATOR.match(paragraph, end)) is not None:
        following = _CODE_SPAN.match(paragraph, separator.end())
        if following is None:
            break
        value, start = code_span_value(following)
        if (name := _CODE_NAME.fullmatch(value)) is None:
            break
        names.append((name["name"], start))
        end = following.end()

    if (connector := _CONNECTOR.match(paragraph, end)) is None:
        return None
    if (same_file := _SAME_FILE.match(paragraph, connector.end())) is not None:
        return CodeClaim(names, previous_path, same_file.end())
    target = _CODE_SPAN.match(paragraph, connector.end())
    if target is None:
        return None
    path, _ = code_span_value(target)
    if "`" in path:
        return None
    if "/" in path:
        return CodeClaim(names, path, target.end())
    if any(character.isspace() for character in path):
        return None

    # A class name after "method of" or before a second connector can start its own claim.
    if (
        connector["method_owner"] is not None and PurePosixPath(path).suffix not in _SOURCE_SUFFIXES
    ) or _CONNECTOR.match(paragraph, target.end()) is not None:
        return None
    return CodeClaim(names, None, target.end())


def references_in_instructions(content: str) -> Iterator[CodeReference]:
    """Read code references in source order with paragraph-local path reuse."""
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    blocks = list(prose_paragraphs(content))
    keys = simple_reference_keys(blocks)
    for line, paragraph, accepts_definitions in blocks:
        previous_path = None
        offset = 0
        if accepts_definitions:
            while (end := reference_definition_end(paragraph, offset)) is not None:
                offset = end
        suffixes = simple_reference_suffixes(paragraph, offset, keys)
        last_comment_close = paragraph.rfind("-->")
        link_labels: list[tuple[int, bool]] = []
        last_link_end = 0
        while reference := _REFERENCE.search(paragraph, offset):
            offset = reference.end()
            if reference["html_tag"] is not None:
                continue
            if (label := reference["link_open"]) is not None:
                link_labels.append((reference.start(), label.startswith("!")))
                continue
            if reference["link_close"] is not None:
                if link_labels:
                    label_start, image = link_labels.pop()
                    if image or label_start >= last_link_end:
                        end = suffixes.get(offset)
                        if end is None:
                            end = inline_link_end(paragraph, offset)
                        if end is not None:
                            offset = end
                            if not image:
                                last_link_end = end
                continue
            if (opener := reference["html_comment"]) is not None:
                # Resume lexing after a real comment, including any backticks it contains.
                if opener == "<!--" and offset <= last_comment_close:
                    offset = paragraph.index("-->", offset) + len("-->")
                continue
            if reference["escaped"] == "`":
                # An escaped tick may precede a separate, unescaped delimiter run.
                following = _CODE_SPAN.match(paragraph, offset)
                if following is None:
                    continue
                reference = following
                offset = following.end()
            elif reference["span"] is None:
                continue
            claim = code_claim(paragraph, reference, previous_path)
            if claim is None:
                value, _ = code_span_value(reference)
                if (
                    "`" not in value
                    and not any(character.isspace() for character in value)
                    and is_concrete_source_path(value)
                ):
                    previous_path = value
                continue
            offset = claim.end
            if claim.path is None or not is_concrete_source_path(claim.path):
                continue
            previous_path = claim.path
            for displayed, name_offset in claim.names:
                if all(is_code_identifier(part) for part in displayed.split(".")):
                    yield CodeReference(
                        displayed, claim.path, line + paragraph.count("\n", 0, name_offset)
                    )


def assigned_names(target: ast.expr) -> Iterator[str]:
    """Yield names bound by an assignment target, including unpacking."""
    match target:
        case ast.Name(id=name):
            yield name
        case ast.Tuple(elts=items) | ast.List(elts=items):
            for item in items:
                yield from assigned_names(item)
        case ast.Starred(value=value):
            yield from assigned_names(value)


def scope_nodes(body: list[ast.stmt]) -> Iterator[ast.stmt | ast.NamedExpr]:
    """Find local bindings without descending into nested function or class bodies."""
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.stmt, ast.NamedExpr)):
            yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pending.extend(node.decorator_list)
        if isinstance(node, ast.ClassDef):
            pending.extend(node.bases)
            pending.extend(node.keywords)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            pending.extend(node.args.defaults)
            pending.extend(default for default in node.args.kw_defaults if default is not None)
        else:
            pending.extend(ast.iter_child_nodes(node))


def python_bindings(statement: ast.stmt | ast.NamedExpr) -> Iterator[str]:
    """Yield function and variable names bound by one statement."""
    match statement:
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
            yield name
        case ast.Assign(targets=targets):
            for target in targets:
                yield from assigned_names(target)
        case (
            ast.AnnAssign(target=target)
            | ast.TypeAlias(name=target)
            | ast.For(target=target)
            | ast.NamedExpr(target=target)
        ):
            yield from assigned_names(target)
        case ast.With(items=items):
            for item in items:
                if item.optional_vars is not None:
                    yield from assigned_names(item.optional_vars)
        case ast.Match(cases=cases):
            for match_case in cases:
                for pattern in ast.walk(match_case.pattern):
                    match pattern:
                        case ast.MatchAs(name=capture_name) | ast.MatchStar(name=capture_name):
                            if capture_name is not None:
                                yield capture_name
                        case ast.MatchMapping(rest=capture_name):
                            if capture_name is not None:
                                yield capture_name


def python_namespace_bindings(body: list[ast.stmt], prefix: str = "") -> Iterator[str]:
    """Yield static bindings from a module or class without entering function bodies."""
    statements = tuple(scope_nodes(body))
    global_names = {
        name for item in statements if isinstance(item, ast.Global) for name in item.names
    }
    for statement in statements:
        if isinstance(statement, ast.ClassDef):
            name = statement.name
            qualified_class = name if name in global_names else prefix + name
            yield qualified_class
            yield from python_namespace_bindings(statement.body, qualified_class + ".")
        else:
            for binding in python_bindings(statement):
                yield binding if binding in global_names else prefix + binding


def python_definitions(source: str | bytes) -> set[str]:
    """Read Python definitions without resolving imports or running the module."""
    tree = ast.parse(source)
    # The parser leaves contextual syntax checks to the compiler.
    compile(tree, "<instruction reference>", "exec", dont_inherit=True)
    return set(python_namespace_bindings(tree.body))


_FIXED_INSTRUCTIONS = (
    ".github/copilot-instructions.md",
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".hermes.md",
)
_INSTRUCTION_DIRECTORIES = ((".github/instructions", ".md"), (".cursor/rules", ".mdc"))


class ScanResult(NamedTuple):
    """Keep checked reference locations and all actionable diagnostics."""

    references: list[tuple[str, CodeReference]]
    errors: list[str]


class RepositoryBoundaryError(ValueError):
    """A reference cannot safely be read from the repository."""


def checked_path(root: Path, name: str) -> Path:
    """Resolve a portable path before reading its content."""
    relative = PurePosixPath(name)
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or ":" in name
        or "\\" in name
        or "\0" in name
    ):
        raise RepositoryBoundaryError("path is outside the repository boundary")
    resolved = root.joinpath(*relative.parts).resolve()
    if not resolved.is_relative_to(root):
        raise RepositoryBoundaryError("path is outside the repository boundary")
    return resolved


def read_reason(error: OSError) -> str:
    """Report the operating-system cause without exposing an absolute path."""
    cause = error.strerror or (
        os.strerror(error.errno) if error.errno is not None else "filesystem operation failed"
    )
    return f"read failure: {type(error).__name__}: {cause}"


def read_regular_file(path: Path) -> bytes:
    """Treat directories and special files as read failures."""
    mode = path.stat().st_mode
    if stat.S_ISDIR(mode):
        raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR))
    if not stat.S_ISREG(mode):
        raise OSError(errno.EINVAL, "expected a regular file")
    return path.read_bytes()


def instruction_names(root: Path, errors: list[str]) -> list[str]:
    """Enumerate the declared instruction locations and report unreadable directories."""
    names: list[str] = list(_FIXED_INSTRUCTIONS)
    for directory, suffix in _INSTRUCTION_DIRECTORIES:
        try:
            resolved = checked_path(root, directory)
            (root / directory).lstat()
        except FileNotFoundError:
            continue
        except RepositoryBoundaryError as error:
            errors.append(f"{directory}:1: {error}")
            continue
        except OSError as error:
            errors.append(f"{directory}:1: {read_reason(error)}")
            continue
        try:
            names.extend(
                f"{directory}/{path.name}" for path in resolved.iterdir() if path.suffix == suffix
            )
        except OSError as error:
            errors.append(f"{directory}:1: {read_reason(error)}")
    return sorted(names)


# Allow Windows process latency while retaining a finite bound for stalled probes.
_JAVASCRIPT_TIMEOUT_SECONDS = 30 if os.name == "nt" else 10

# The probe is fixed. The file being checked is UTF-8 input to the parser on
# stdin, and the node: prefix limits both requires to Node's bundled modules.
_JAVASCRIPT_PROBE = """\
const fs = require("node:fs");

function fail(status, message = "") {
    process.stderr.write(message);
    process.exitCode = status;
}

function isImport(expression) {
    while (["AwaitExpression", "ChainExpression", "MemberExpression"].includes(expression?.type)) {
        expression = expression.argument ?? expression.expression ?? expression.object;
    }
    if (expression?.type === "ImportExpression") {
        return true;
    }
    const callee = expression?.type === "CallExpression" ? expression.callee : undefined;
    return (callee?.type === "Identifier" && callee.name === "require") ||
        (callee?.type === "MemberExpression" && !callee.computed &&
            callee.object.type === "Identifier" && callee.object.name === "module" &&
            callee.property.name === "require");
}

function addBindings(target, names) {
    switch (target?.type) {
        case "Identifier":
            names.add(target.name);
            break;
        case "ArrayPattern":
            for (const element of target.elements) addBindings(element, names);
            break;
        case "ObjectPattern":
            for (const property of target.properties) addBindings(property, names);
            break;
        case "Property":
            addBindings(target.value, names);
            break;
        case "AssignmentPattern":
            addBindings(target.left, names);
            break;
        case "RestElement":
            addBindings(target.argument, names);
            break;
    }
}

function addClassMembers(name, definition, names) {
    for (const member of definition.body.body) {
        const supported = member.type === "MethodDefinition" || (member.type === "PropertyDefinition" && member.static);
        if (!supported) continue;
        const key = member.key;
        if (!member.computed && key.type === "Identifier") {
            names.add(`${name}.${key.name}`);
        } else if (key.type === "Literal" && typeof key.value === "string" &&
            /^[$_\\p{ID_Start}][$\\u200c\\u200d\\p{ID_Continue}]*$/u.test(key.value)) {
            names.add(`${name}.${key.value}`);
        }
    }
}

function* ownScopeDeclarations(statements) {
    const pending = statements.map(statement => [statement, true]);
    function addNested(...statements) {
        for (const statement of statements) {
            if (statement) pending.push([statement, false]);
        }
    }

    while (pending.length) {
        const [statement, direct] = pending.pop();
        const node = direct && statement.type.startsWith("Export") ? statement.declaration : statement;
        if (!node) continue;
        if (direct || (node.type === "VariableDeclaration" && node.kind === "var")) yield node;

        // Statement containers share the module's var scope. Never descend into
        // expressions, function bodies, or class bodies (including static blocks).
        switch (node.type) {
            case "BlockStatement":
                for (const child of node.body) addNested(child);
                break;
            case "IfStatement":
                addNested(node.consequent, node.alternate);
                break;
            case "ForStatement":
                addNested(node.init, node.body);
                break;
            case "ForInStatement":
            case "ForOfStatement":
                addNested(node.left, node.body);
                break;
            case "LabeledStatement":
            case "WhileStatement":
            case "DoWhileStatement":
            case "WithStatement":
                addNested(node.body);
                break;
            case "SwitchStatement":
                for (const branch of node.cases) {
                    for (const child of branch.consequent) addNested(child);
                }
                break;
            case "TryStatement":
                addNested(node.block, node.handler?.body, node.finalizer);
                break;
        }
    }
}

function declaredNames(statements) {
    const names = new Set();
    for (const declaration of ownScopeDeclarations(statements)) {
        if (declaration.type === "FunctionDeclaration" || declaration.type === "ClassDeclaration") {
            if (declaration.id) {
                names.add(declaration.id.name);
                if (declaration.type === "ClassDeclaration") addClassMembers(declaration.id.name, declaration, names);
            }
        } else if (declaration.type === "VariableDeclaration") {
            for (const variable of declaration.declarations) {
                if (isImport(variable.init)) continue;
                addBindings(variable.id, names);
                if (variable.id.type === "Identifier" && variable.init?.type === "ClassExpression") {
                    addClassMembers(variable.id.name, variable.init, names);
                }
            }
        }
    }
    return names;
}

function main() {
    let parse;
    try {
        // Node ships Acorn for internal use. An unavailable built-in must not
        // cause a search of project dependencies for another implementation.
        ({ parse } = require("node:internal/deps/acorn/acorn/dist/acorn"));
        if (typeof parse !== "function") throw new TypeError("Node's bundled parser has no parse function");
    } catch {
        fail(3);
        return;
    }

    let bytes;
    try {
        bytes = fs.readFileSync(0);
    } catch {
        fail(5);
        return;
    }
    let source;
    try {
        source = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    } catch {
        fail(4);
        return;
    }

    // A .js file may use CommonJS or ESM. Explicit extensions fix the mode.
    const suffix = process.argv[1];
    const modes = suffix === ".js" ? ["script", "module"] : [suffix === ".mjs" ? "module" : "script"];
    let location;
    let failureOffset = -1;
    for (const sourceType of modes) {
        try {
            const ast = parse(source, {
                ecmaVersion: "latest",
                sourceType,
                allowHashBang: true,
                // Node wraps CommonJS; older bundled Acorn versions only name
                // the script and module modes, so model that wrapper here.
                allowReturnOutsideFunction: sourceType === "script",
            });
            process.stdout.write([...declaredNames(ast.body)].join("\\n"));
            return;
        } catch (error) {
            if (!(error instanceof SyntaxError)) throw error;
            if (error.pos > failureOffset) {
                location = error.loc;
                failureOffset = error.pos;
            }
        }
    }
    fail(2, `${location.line}:${location.column + 1}`);
}

main();
"""


def _find_node_executable() -> str | None:
    """Resolve Node through absolute PATH directories without a current-directory lookup."""
    executable = "node.exe" if os.name == "nt" else "node"
    for directory in os.get_exec_path():
        if os.path.isabs(directory):
            node = shutil.which(os.path.join(directory, executable))
            if node is not None:
                return node
    return None


class _JavaScriptCaptureError(RuntimeError):
    """A bounded parser exchange cannot supply a complete result."""

    def __init__(self, message: str, stdout: bytes, stderr: bytes) -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


class _JavaScriptCollectionTimeout(subprocess.TimeoutExpired):
    """The direct parser stopped but a bounded stream wait was incomplete."""


def _run_javascript_probe(
    command: list[str],
    *,
    source: bytes,
    env: dict[str, str],
    timeout: float,
    limit: int = 1024 * 1024,
    collection_timeout: float = 2,
) -> subprocess.CompletedProcess[bytes]:
    """Capture parser bytes with bounded prefixes and finite owned waits.

    The execution clock starts after process creation and before stdin delivery.
    Raise TimeoutExpired for that deadline, a distinct collection timeout for
    incomplete streams, or a capture error for overflow/handled I/O failures.
    Unexpected errors propagate after cleanup, grouped with simultaneous failures.
    Known-only combinations retain their evidence in a capture error's group cause.
    Callers own descendants separately; the fixed Node probe does not create them.
    """
    if not 0 < timeout <= 60 or not 0 < limit <= 1024 * 1024 or not 0 < collection_timeout <= 2:
        raise ValueError("JavaScript capture requires finite positive bounds.")
    buffers = (bytearray(), bytearray())
    stop = threading.Event()
    exceeded = threading.Event()
    lock = threading.Lock()
    errors: list[tuple[str, Exception]] = []

    def record_error(stage: str, error: Exception) -> None:
        with lock:
            errors.append((stage, error))
        stop.set()

    def drain(stream: IO[bytes], destination: bytearray, stage: str) -> None:
        try:
            while chunk := stream.read(8192):
                with lock:
                    remaining = limit - len(destination)
                    destination.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    exceeded.set()
                    stop.set()
        except Exception as error:  # noqa: BLE001 - Propagate after bounded cleanup.
            record_error(stage, error)
        finally:
            try:
                stream.close()
            except OSError as error:
                record_error(stage + " close", error)

    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        bufsize=0,
    )
    deadline = time.monotonic() + timeout
    owners: dict[str, threading.Thread] = {}
    started: list[threading.Thread] = []
    cleanup_errors: list[Exception] = []
    parent_error: Exception | None = None
    timed_out = False

    def feed() -> None:
        assert process.stdin is not None
        try:
            view = memoryview(source)
            while view:
                written = process.stdin.write(view[:8192].tobytes())
                if not written:
                    raise OSError("JavaScript parser stdin did not accept source bytes.")
                view = view[written:]
        except BrokenPipeError:
            pass  # Preserve subprocess.run's early-child-stdin-close behavior.
        except OSError as error:
            if os.name != "nt" or error.errno != errno.EINVAL:
                record_error("stdin", error)
        except Exception as error:  # noqa: BLE001 - Propagate after bounded cleanup.
            record_error("stdin", error)
        finally:
            try:
                process.stdin.close()
            except OSError as error:
                record_error("stdin close", error)

    try:
        assert (
            process.stdin is not None and process.stdout is not None and process.stderr is not None
        )
        for name, stream, buffer in zip(
            ("stdout", "stderr"), (process.stdout, process.stderr), buffers, strict=True
        ):
            owners[name] = threading.Thread(
                target=drain,
                args=(stream, buffer, name),
                daemon=True,
                name=f"javascript-{process.pid}-{name}",
            )
        owners["stdin"] = threading.Thread(
            target=feed, daemon=True, name=f"javascript-{process.pid}-stdin"
        )
        for worker in owners.values():
            worker.start()
            started.append(worker)
        while process.poll() is None and not stop.is_set():
            remaining_time = deadline - time.monotonic()
            if remaining_time <= 0:
                timed_out = True
                break
            stop.wait(min(0.05, remaining_time))
    except Exception as error:  # noqa: BLE001 - Preserve with bounded cleanup evidence.
        parent_error = error
    finally:
        try:
            if process.poll() is None:
                try:
                    process.kill()
                except OSError as error:
                    cleanup_errors.append(error)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired as error:
                cleanup_errors.append(error)
            except OSError as error:
                cleanup_errors.append(error)
        finally:
            collection_deadline = time.monotonic() + collection_timeout
            for worker in started:
                worker.join(timeout=max(0, collection_deadline - time.monotonic()))
            for name in ("stdout", "stderr", "stdin"):
                stream = getattr(process, name)
                if stream is not None and owners.get(name) not in started:
                    try:
                        stream.close()
                    except OSError as error:
                        record_error(name + " close", error)
    pending = any(worker.is_alive() for worker in started)
    with lock:
        output, diagnostic = (bytes(buffer) for buffer in buffers)
        observed_errors = tuple(errors)
    failures: list[Exception] = []
    labels: list[str] = []
    unexpected = parent_error is not None

    def capture_failure(message: str, cause: Exception | None = None) -> _JavaScriptCaptureError:
        failure = _JavaScriptCaptureError(message, output, diagnostic)
        failure.__cause__ = cause
        return failure

    if parent_error is not None:
        failures.append(parent_error)
        labels.append("capture setup failed")
    for stage, observed_error in observed_errors:
        if isinstance(observed_error, OSError):
            reason = observed_error.strerror or "I/O error"
            failures.append(
                capture_failure(
                    f"JavaScript parser {stage} failed ({type(observed_error).__name__}: {reason}).",
                    observed_error,
                )
            )
        else:
            failures.append(observed_error)
            unexpected = True
        labels.append(stage + " failed")
    for cleanup_error in cleanup_errors:
        failures.append(
            capture_failure(
                "JavaScript parser direct-child cleanup failed; completion is unproved.",
                cleanup_error,
            )
        )
        labels.append("direct-child cleanup failed")
    if pending:
        if cleanup_errors:
            failures.append(
                capture_failure(
                    "JavaScript parser stream collection is incomplete; direct-child stop is unproved."
                )
            )
        else:
            collection_error = _JavaScriptCollectionTimeout(
                command, collection_timeout, output=output, stderr=diagnostic
            )
            collection_error.add_note(
                "The child stopped; the finite stream-exchange wait is incomplete."
            )
            failures.append(collection_error)
        labels.append("stream collection incomplete")
    if exceeded.is_set():
        failures.append(
            capture_failure(
                f"JavaScript parser output exceeded its {limit}-byte per-stream limit.",
            )
        )
        labels.append("output limit exceeded")
    if timed_out:
        failures.append(
            subprocess.TimeoutExpired(command, timeout, output=output, stderr=diagnostic)
        )
        labels.append(f"execution deadline expired after {timeout} seconds")
    if len(failures) == 1:
        raise failures[0]
    if failures:
        group = ExceptionGroup("JavaScript parser simultaneous failures", failures)
        if unexpected:
            raise group
        raise capture_failure("JavaScript parser failures: " + "; ".join(labels)) from group
    assert process.returncode is not None
    return subprocess.CompletedProcess(command, process.returncode, output, diagnostic)


def javascript_definitions(source: bytes, suffix: str) -> set[str]:
    """Read JavaScript bindings and named class members without running the file.

    Raise SyntaxError for unsupported input/runtime, parser rejection, or
    incomplete or over-limit subprocess evidence. Unexpected errors propagate.
    """
    if suffix not in {".js", ".mjs", ".cjs"}:
        raise SyntaxError("unsupported JavaScript source suffix")
    node = _find_node_executable()
    if node is None:
        raise SyntaxError("JavaScript syntax checking requires Node.js on PATH")

    # NODE_OPTIONS can inject a preload before the probe starts. Other NODE_*
    # settings can change module resolution or write coverage/cache files.
    environment = {
        name: value for name, value in os.environ.items() if not name.upper().startswith("NODE_")
    }
    try:
        result = _run_javascript_probe(
            [
                node,
                "--expose-internals",
                "--input-type=commonjs",
                "-e",
                _JAVASCRIPT_PROBE,
                "--",
                suffix,
            ],
            source=source,
            env=environment,
            timeout=_JAVASCRIPT_TIMEOUT_SECONDS,
        )
    except _JavaScriptCollectionTimeout as error:
        raise SyntaxError("JavaScript parser stream collection is incomplete") from error
    except _JavaScriptCaptureError as error:
        raise SyntaxError(str(error)) from error
    except subprocess.TimeoutExpired as error:
        raise SyntaxError(
            f"JavaScript syntax checking timed out after {_JAVASCRIPT_TIMEOUT_SECONDS} seconds"
        ) from error
    except OSError as error:
        raise SyntaxError(
            f"could not start the JavaScript parser ({error.strerror or type(error).__name__})"
        ) from error

    if result.returncode == 0:
        try:
            return set(result.stdout.decode("utf-8").splitlines())
        except UnicodeDecodeError as error:
            raise SyntaxError("JavaScript parser returned invalid UTF-8") from error
    if result.returncode == 2 and re.fullmatch(rb"[0-9]+:[0-9]+", result.stderr):
        location = result.stderr.decode("ascii")
        raise SyntaxError(f"invalid JavaScript syntax at source line and column {location}")
    if result.returncode == 3 and not result.stderr:
        raise SyntaxError(
            "the installed Node.js runtime does not expose its bundled JavaScript parser"
        )
    if result.returncode == 4 and not result.stderr:
        raise SyntaxError("JavaScript source is not valid UTF-8")
    if result.returncode == 5 and not result.stderr:
        raise SyntaxError("JavaScript parser could not read its standard input")
    raise SyntaxError(f"JavaScript parser failed (Node.js exit status {result.returncode})")


def target_definitions(root: Path, name: str) -> set[str] | str:
    """Return the definitions or a failure shared by references to this file."""
    try:
        content = read_regular_file(checked_path(root, name))
    except FileNotFoundError:
        return "missing file"
    except RepositoryBoundaryError as error:
        return str(error)
    except OSError as error:
        return read_reason(error)

    suffix = PurePosixPath(name).suffix
    try:
        if suffix == ".py":
            return python_definitions(content)
        return javascript_definitions(content, suffix)
    except SyntaxError as error:
        return f"parse failure: {error.msg}"
    except UnicodeDecodeError as error:
        return f"parse failure: {error.reason}"


def scan_instructions(repository: Path) -> ScanResult:
    """Check present instruction files without executing the files they reference."""
    root = repository.resolve(strict=True)
    references: list[tuple[str, CodeReference]] = []
    errors: list[str] = []
    targets: dict[str, set[str] | str] = {}
    for filename in instruction_names(root, errors):
        try:
            path = checked_path(root, filename)
            (root / filename).lstat()
        except FileNotFoundError:
            continue
        except RepositoryBoundaryError as error:
            errors.append(f"{filename}:1: {error}")
            continue
        except OSError as error:
            errors.append(f"{filename}:1: {read_reason(error)}")
            continue
        try:
            content = read_regular_file(path).decode("utf-8-sig")
        except OSError as error:
            errors.append(f"{filename}:1: {read_reason(error)}")
            continue
        except UnicodeDecodeError as error:
            errors.append(f"{filename}:1: read failure: {type(error).__name__}: {error.reason}")
            continue
        for reference in references_in_instructions(content):
            references.append((filename, reference))
            if reference.path not in targets:
                targets[reference.path] = target_definitions(root, reference.path)
            found = targets[reference.path]
            name = reference.name
            if PurePosixPath(reference.path).suffix == ".py":
                name = unicodedata.normalize("NFKC", name)
            if isinstance(found, str):
                reason = found
            elif name not in found:
                reason = "missing definition"
            else:
                continue
            errors.append(
                f"{filename}:{reference.line}: `{reference.name}` in `{reference.path}`: {reason}"
            )
    return ScanResult(references, errors)


def test_reference_names_share_only_an_applicable_path_in_the_same_paragraph() -> None:
    """Recognize joined and wrapped code spans and retain physical line numbers."""
    text = (
        "Use `load`, `Model`, and\n"
        "`Model.read()` helper in `tools/definitions.py`.\n"
        "Also see `generic` in `src/<package>/module.py` and `missing` in the same file.\n\n"
        "A new paragraph leaves `other` in the same file unresolved.\n"
        "Check `VALUE` or `ALTERNATE` constant of `tools/constants.mjs`.\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/definitions.py", 1),
        CodeReference("Model", "tools/definitions.py", 1),
        CodeReference("Model.read", "tools/definitions.py", 2),
        CodeReference("missing", "tools/definitions.py", 3),
        CodeReference("VALUE", "tools/constants.mjs", 6),
        CodeReference("ALTERNATE", "tools/constants.mjs", 6),
    ]


def test_python_definitions_exclude_imported_and_nested_names() -> None:
    """Attribute Python functions, methods, and assignments to their defining scope."""
    source = """
from previous import Moved

def process():
    def hidden():
        pass

async def load():
    pass

class Job:
    async def read(self):
        pass

VALUE = 1
if Config.enabled:
    switch = True
note: str
first, *rest = [1, 2]
object.attribute = 2
"""

    assert python_definitions(source) == {
        "process",
        "load",
        "Job",
        "Job.read",
        "VALUE",
        "switch",
        "note",
        "first",
        "rest",
    }


@pytest.mark.parametrize("in_class", [False, True], ids=["module", "class"])
@pytest.mark.parametrize(
    ("pattern", "names"),
    [
        ("CAPTURE", {"CAPTURE"}),
        ('{"items": [FIRST, *TAIL], **REST}', {"FIRST", "TAIL", "REST"}),
        ("[ITEM] as WHOLE", {"ITEM", "WHOLE"}),
        ("[CHOICE] | (CHOICE,)", {"CHOICE"}),
        ("Record(FIRST, value=SECOND)", {"FIRST", "SECOND"}),
    ],
    ids=["capture", "nested-star-and-rest", "as", "or", "class-pattern"],
)
def test_python_pattern_captures_bind_in_namespace(
    pattern: str, names: set[str], in_class: bool
) -> None:
    """Collect only capture fields, with the enclosing class qualification."""
    source = f"match subject:\n    case {pattern}:\n        pass\n"
    expected = names
    if in_class:
        source = "class Settings:\n" + "".join(f"    {line}\n" for line in source.splitlines())
        expected = {"Settings", *(f"Settings.{name}" for name in names)}
    assert python_definitions(source) == expected


def test_python_pattern_captures_preserve_scope_exclusions() -> None:
    """Ignore wildcards, references, imports and captures in function bodies."""
    source = """
from external import Record, constants
match subject:
    case constants.VALUE:
        pass
    case Record():
        pass
    case [_, *_]:
        pass
    case _:
        pass
def configure():
    global FUNCTION_GLOBAL
    match subject:
        case LOCAL as FUNCTION_GLOBAL:
            pass
class Settings:
    def method(self):
        match subject:
            case METHOD_LOCAL:
                pass
"""
    assert python_definitions(source) == {"configure", "Settings", "Settings.method"}


def test_scan_python_pattern_captures_and_rename(tmp_path: Path) -> None:
    """Keep class globals unqualified and diagnose a renamed capture precisely."""
    tools = tmp_path / "tools"
    tools.mkdir()
    target = tools / "settings.py"
    source = """
def unrelated(): pass
class Settings:
    global SHARED
    match subject:
        case {"timeout": TIMEOUT, "shared": SHARED}:
            pass
"""
    target.write_text(source, encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "Use `Settings.TIMEOUT`, `SHARED`, and `unrelated` in `tools/settings.py`.\n"
        "Use `TIMEOUT` and `Settings.SHARED` in the same file.\n",
        encoding="utf-8",
    )
    scope_errors = [
        f"AGENTS.md:2: `{name}` in `tools/settings.py`: missing definition"
        for name in ("TIMEOUT", "Settings.SHARED")
    ]
    assert scan_instructions(tmp_path).errors == scope_errors

    target.write_text(source.replace("TIMEOUT", "RENAMED"), encoding="utf-8")
    assert scan_instructions(tmp_path).errors == [
        "AGENTS.md:1: `Settings.TIMEOUT` in `tools/settings.py`: missing definition",
        *scope_errors,
    ]


def test_scan_recognizes_loop_and_context_manager_bindings(tmp_path: Path) -> None:
    """Check destructured targets in module and class scopes without running source."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "targets.py").write_text(
        "for KEY, *OPTIONS in rows:\n"
        "    pass\n"
        "with manager() as RECORD, other() as (FIRST, SECOND), cleanup():\n"
        "    pass\n"
        "class Settings:\n"
        "    for ENTRY in rows:\n"
        "        pass\n"
        "    with manager() as FLAGS:\n"
        "        pass\n"
        "    def example(self):\n"
        "        for Local in rows:\n"
        "            pass\n"
        "        with manager() as LocalContext:\n"
        "            pass\n"
        "values = [INNER for INNER in rows]\n",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text(
        "Use `KEY`, `OPTIONS`, `RECORD`, `FIRST`, `SECOND`, "
        "`Settings.ENTRY` and `Settings.FLAGS` in `tools/targets.py`.\n"
        "Use `INNER`, `Local` and `LocalContext` in the same file.\n",
        encoding="utf-8",
    )

    result = scan_instructions(tmp_path)
    assert len(result.references) == 10
    assert result.errors == [
        "AGENTS.md:2: `INNER` in `tools/targets.py`: missing definition",
        "AGENTS.md:2: `Local` in `tools/targets.py`: missing definition",
        "AGENTS.md:2: `LocalContext` in `tools/targets.py`: missing definition",
    ]


def test_scan_recognizes_module_and_class_type_aliases(tmp_path: Path) -> None:
    """Read type statements without collecting imported or function-local names."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "types.py").write_text(
        "from other import Imported\n"
        "type Record = dict[str, str]\n"
        "class Models:\n"
        "    type Item[T] = list[T]\n"
        "    def example(self):\n"
        "        type Local = int\n",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text(
        "Use `Record` and `Models.Item` in `tools/types.py`.\n"
        "Use `Local` and `Imported` in the same file.\n",
        encoding="utf-8",
    )

    result = scan_instructions(tmp_path)
    assert [ref for _path, ref in result.references] == [
        CodeReference("Record", "tools/types.py", 1),
        CodeReference("Models.Item", "tools/types.py", 1),
        CodeReference("Local", "tools/types.py", 2),
        CodeReference("Imported", "tools/types.py", 2),
    ]
    assert result.errors == [
        "AGENTS.md:2: `Local` in `tools/types.py`: missing definition",
        "AGENTS.md:2: `Imported` in `tools/types.py`: missing definition",
    ]


def test_adopted_instruction_references() -> None:
    """Require accurate code references in the instruction files actually installed."""
    result = scan_instructions(Path(__file__).resolve().parents[1])
    print(f"Checked {len(result.references)} concrete instruction code references.")
    for filename, reference in result.references:
        print(f"{filename}:{reference.line}: `{reference.name}` in `{reference.path}`")
    assert not result.errors, "\n" + "\n".join(result.errors)


def test_move_and_rename_are_detected_without_hiding_a_valid_reference(tmp_path: Path) -> None:
    """Report the old class import and the renamed function alongside the surviving definitions."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "old.py").write_text(
        "from new import Job\n\ndef fresh():\n    pass\n", encoding="utf-8"
    )
    (tools / "new.py").write_text(
        "raise RuntimeError('never load this file')\n\nclass Job:\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "AGENTS.md").write_text(
        "See `Job` in `tools/new.py`.\n"
        "Use `Job` and `fresh` in `tools/old.py`.\n"
        "Call `retired()` in the same file.\n\n"
        "The new paragraph cannot resolve `other` in the same file.\n",
        encoding="utf-8",
    )

    result = scan_instructions(tmp_path)

    assert len(result.references) == 4
    assert result.errors == [
        "AGENTS.md:2: `Job` in `tools/old.py`: missing definition",
        "AGENTS.md:3: `retired` in `tools/old.py`: missing definition",
    ]


def test_paths_are_classified_before_reading_concrete_targets(tmp_path: Path) -> None:
    """Skip placeholders and unrelated formats; report missing paths or repository escapes."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "outside.py").write_text("class Secret: pass\n", encoding="utf-8")
    (repo / "CLAUDE.md").write_text(
        "Use `X` in `script.py`, `Y` in `foo/data.json`, and `Z` in `foo/entry.c`.\n"
        "Use `X` in `src/<package>/example.py`, `G` in `tools/test_*.py`, "
        "`W` in `tools/test_?.mjs`, or `Example` in `src/<package name>/example.py`.\n"
        "Use `Absent` in `tools/example.py`.\n"
        "Use `Secret` in `../outside.py`.\n",
        encoding="utf-8",
    )

    assert scan_instructions(repo).errors == [
        "CLAUDE.md:3: `Absent` in `tools/example.py`: missing file",
        "CLAUDE.md:4: `Secret` in `../outside.py`: path is outside the repository boundary",
    ]


def test_read_and_parse_failures_are_distinguished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A present unreadable guide and code file fail separately with the operating-system cause."""
    tools = tmp_path / "tools"
    tools.mkdir()
    unreadable = tools / "unreadable.py"
    unreadable.write_text("VALUE = 1\n", encoding="utf-8")
    (tools / "broken.py").write_text("def broken(\n", encoding="utf-8")
    guide = tmp_path / "GEMINI.md"
    guide.write_text("A present, unreadable instruction.\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "See `VALUE` in `tools/unreadable.py`.\nSee `broken()` in `tools/broken.py`.\n",
        encoding="utf-8",
    )
    original_read = Path.read_bytes

    def read_or_refuse(path: Path) -> bytes:
        if path == guide.resolve() or path == unreadable.resolve():
            raise PermissionError(errno.EACCES, "permission denied by fixture", str(path))
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", read_or_refuse)

    errors = scan_instructions(tmp_path).errors

    assert errors == [
        "AGENTS.md:1: `VALUE` in `tools/unreadable.py`: read failure: PermissionError: permission denied by fixture",
        "AGENTS.md:2: `broken` in `tools/broken.py`: parse failure: '(' was never closed",
        "GEMINI.md:1: read failure: PermissionError: permission denied by fixture",
    ]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_physical_lines_and_paragraphs_are_portable(newline: str) -> None:
    """Do not reuse a preceding path after an empty physical line."""
    source = newline.join(
        [
            "Use `alpha`, `beta` and",
            "`gamma` function of `tools/entry.py`.",
            "Also use `delta` helper in the same file.",
            "",
            "Skip `unqualified` in the same file.",
        ]
    )

    assert list(references_in_instructions(source)) == [
        CodeReference("alpha", "tools/entry.py", 1),
        CodeReference("beta", "tools/entry.py", 1),
        CodeReference("gamma", "tools/entry.py", 2),
        CodeReference("delta", "tools/entry.py", 3),
    ]


def test_supported_descriptors_and_instruction_locations(tmp_path: Path) -> None:
    """Discover present Markdown and Cursor instructions and allow absent agent files."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "entry.py").write_text(
        "def build(): pass\nclass Example:\n    def run(self): pass\nvalue: int = 0\n",
        encoding="utf-8",
    )
    for filename, reference in (
        (".github/copilot-instructions.md", "Use `Example` class in `tools/entry.py`."),
        (".github/instructions/test.md", "Use `Example.run()` method of `tools/entry.py`."),
        (".cursor/rules/test.mdc", "Use `value` constant in `tools/entry.py`."),
        (".hermes.md", "Use `build` helper of `tools/entry.py`."),
    ):
        guide = tmp_path / filename
        guide.parent.mkdir(parents=True, exist_ok=True)
        guide.write_text(reference, encoding="utf-8")

    result = scan_instructions(tmp_path)

    assert not result.errors
    assert [row[0] for row in result.references] == [
        ".cursor/rules/test.mdc",
        ".github/copilot-instructions.md",
        ".github/instructions/test.md",
        ".hermes.md",
    ]
    assert not (tmp_path / "CLAUDE.md").exists()


def test_symlink_cannot_point_to_an_external_definition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuse an in-tree name resolved to an external path without reading it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    tools = repo / "tools"
    tools.mkdir()
    apparent = tools / "alias.py"
    outside = tmp_path / "outside.py"
    outside.write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("Read `VALUE` in `tools/alias.py`.\n", encoding="utf-8")
    original_resolve = Path.resolve
    original_read = Path.read_bytes

    def resolve_path(path: Path, strict: bool = False) -> Path:
        if path == apparent:
            return outside
        return original_resolve(path, strict=strict)

    def guarded_read(path: Path) -> bytes:
        assert path != outside
        return original_read(path)

    monkeypatch.setattr(Path, "resolve", resolve_path)
    monkeypatch.setattr(Path, "read_bytes", guarded_read)

    assert scan_instructions(repo).errors == [
        "AGENTS.md:1: `VALUE` in `tools/alias.py`: path is outside the repository boundary"
    ]


@pytest.fixture
def javascript_runtime() -> None:
    """Require provisioned Node in CI while allowing local Python-only runs."""
    if _find_node_executable() is not None:
        return
    if (
        os.environ.get("GITHUB_ACTIONS") == "true"
        or os.environ.get("TF_BUILD", "").lower() == "true"
    ):
        pytest.fail("CI must provide Node.js on PATH for the JavaScript syntax controls")
    pytest.skip("JavaScript syntax controls require Node.js on PATH")


@pytest.mark.usefixtures("javascript_runtime")
@pytest.mark.parametrize("suffix", [".js", ".mjs"])
def test_javascript_definitions_identify_only_local_declarations(
    suffix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Handle exports, binding patterns, classes, and ignored syntax using the real parser."""
    monkeypatch.setenv("NODE_OPTIONS", "--require=./unavailable-guide-test-preload.cjs")
    source = b"""
import Alias, { Exported as Imported } from "./absent-module.mjs";
export { Imported };
export { External } from "./other-absent-module.mjs";
throw new Error("Reading a definition must never execute the file");
export async function* load() {}
export default class Job {
    async read() { function HiddenMethod() {} }
    static get status() {}
    #private() {}
    [computeName()]() {}
}
const first = 1, {missing: replacement, ...rest} = {}, [item, , ...items] = [];
let label;
var attempted = function HiddenFunction() {};
const processor = class HiddenClass { run() {} };
if (false) { class HiddenBlock {} }
// const MentionedInComment = true;
/* class BlockComment {} */
const contents = "function MentionedInString() {}";
const template = `class MentionedInTemplate {} ${function TemplateExpression() {}}`;
const pattern = /function MentionedInRegex/;
const alsoImported = await import("./another-absent-module.mjs");
"""

    assert javascript_definitions(source, suffix) == {
        "load",
        "Job",
        "Job.read",
        "Job.status",
        "first",
        "replacement",
        "rest",
        "item",
        "items",
        "label",
        "attempted",
        "processor",
        "processor.run",
        "contents",
        "template",
        "pattern",
    }


@pytest.mark.skipif(os.name != "nt", reason="Windows process-latency headroom")
@pytest.mark.usefixtures("javascript_runtime")
def test_javascript_parser_allows_bounded_windows_process_latency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Allow a valid real parser to complete beyond the former ten-second limit."""
    anchor = "bytes = fs.readFileSync(0);"
    assert _JAVASCRIPT_PROBE.count(anchor) == 1
    delay = "Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10_100);"
    probe = _JAVASCRIPT_PROBE.replace(anchor, f"{anchor}\n{delay}")
    monkeypatch.setitem(globals(), "_JAVASCRIPT_PROBE", probe)
    assert javascript_definitions(b"export const ready = 1;\n", ".mjs") == {"ready"}
    assert 10 < _JAVASCRIPT_TIMEOUT_SECONDS < float("inf")


@pytest.mark.usefixtures("javascript_runtime")
def test_javascript_parser_enforces_a_real_child_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject a real delayed process and retain the timeout cause."""
    delay = "Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 2_000);\n"
    monkeypatch.setitem(globals(), "_JAVASCRIPT_PROBE", delay + _JAVASCRIPT_PROBE)
    assert javascript_definitions(b"export const ready = 1;\n", ".mjs") == {"ready"}
    monkeypatch.setitem(globals(), "_JAVASCRIPT_TIMEOUT_SECONDS", 0.2)
    with pytest.raises(
        SyntaxError, match=r"^JavaScript syntax checking timed out after 0\.2 seconds$"
    ) as failure:
        javascript_definitions(b"export const ready = 1;\n", ".mjs")
    assert isinstance(failure.value.__cause__, subprocess.TimeoutExpired)
    assert failure.value.__cause__.timeout == 0.2


@pytest.mark.usefixtures("javascript_runtime")
@pytest.mark.parametrize("suffix", [".cjs", ".js"])
def test_javascript_definitions_support_commonjs_declarations(suffix: str) -> None:
    """Keep local CommonJS declarations and exclude imported bindings and export properties."""
    source = b"""
#!/usr/bin/env node
const imported = require("./absent.cjs");
const { Original: alias } = require("./absent.cjs");
const selected = module.require("./absent.cjs")?.selected;
function ready() {}
module.exports = { ready, alias };
exports.exposed = ready;
return;
""".lstrip()

    assert javascript_definitions(source, suffix) == {"ready"}


@pytest.mark.usefixtures("javascript_runtime")
@pytest.mark.parametrize("suffix", [".mjs", ".cjs", ".js"])
def test_javascript_var_bindings_in_module_control_flow(tmp_path: Path, suffix: str) -> None:
    """Check var claims without accepting narrower scopes or imported names."""
    tools = tmp_path / "tools"
    tools.mkdir()
    source = """
if (true) { var conditional = 1; let blockOnly; } else { var alternate; }
for (var index = 0; index < 1; index++) { var nestedLoop; }
for (var key in {}) { var forInBody; }
for (var { item: renamed } of []) { const forOfOnly = true; }
while (false) { var whileBody; }
do { var doBody; } while (false);
label: { var labelled; }
switch (0) { case 0: var selected; }
try { var attempted; } catch (caught) { var recovered; } finally { var finalized; }
if (false) { var imported = require('./other.cjs'); }
function local() { var functionOnly; }
const callback = () => { var arrowOnly; };
class Scope { static { var staticOnly; } }
"""
    source += "export { conditional };\n" if suffix == ".mjs" else "with ({}) { var withBody; }\n"
    target = f"tools/example{suffix}"
    (tmp_path / target).write_text(source, encoding="utf-8")
    valid = (
        "`conditional`, `alternate`, `index`, `nestedLoop`, `key`, `forInBody`, `renamed`, "
        "`whileBody`, `doBody`, `labelled`, `selected`, `attempted`, `recovered`, and `finalized`"
    )
    if suffix != ".mjs":
        valid += ", `withBody`"
    missing = (
        "blockOnly",
        "forOfOnly",
        "caught",
        "imported",
        "functionOnly",
        "arrowOnly",
        "staticOnly",
    )
    instructions = [f"Use {valid} in `{target}`."]
    instructions.extend(f"Use `{name}` in the same file." for name in missing)
    (tmp_path / "AGENTS.md").write_text("\n".join(instructions), encoding="utf-8")

    assert scan_instructions(tmp_path).errors == [
        f"AGENTS.md:{line}: `{name}` in `{target}`: missing definition"
        for line, name in enumerate(missing, start=2)
    ]


@pytest.mark.usefixtures("javascript_runtime")
@pytest.mark.parametrize(
    ("source", "suffix", "message"),
    [
        (
            b"const valid = 1;\nconst broken = ;",
            ".mjs",
            r"^invalid JavaScript syntax at source line and column 2:16$",
        ),
        (
            b"export const valid = 1;",
            ".cjs",
            r"^invalid JavaScript syntax at source line and column 1:1$",
        ),
        (
            b'import "./absent.mjs";',
            ".cjs",
            r"^invalid JavaScript syntax at source line and column 1:1$",
        ),
        (b"return;", ".mjs", r"^invalid JavaScript syntax at source line and column 1:1$"),
        (b"\xff", ".mjs", r"^JavaScript source is not valid UTF-8$"),
    ],
)
def test_javascript_definitions_report_parse_failures(
    source: bytes, suffix: str, message: str
) -> None:
    """Distinguish unreadable syntax from valid input with no matching declaration."""
    with pytest.raises(SyntaxError, match=message):
        javascript_definitions(source, suffix)


def test_javascript_definitions_fail_when_node_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Treat a missing parser as a failure even when the input appears well-formed."""
    monkeypatch.setattr(shutil, "which", lambda _command: None)

    with pytest.raises(
        SyntaxError, match=r"^JavaScript syntax checking requires Node\.js on PATH$"
    ):
        javascript_definitions(b"const present = 1;", ".js")


@pytest.mark.usefixtures("javascript_runtime")
def test_javascript_reference_failures_keep_the_instruction_line(tmp_path: Path) -> None:
    """Check all JavaScript suffixes through the same instruction scanner."""
    source = tmp_path / "tools"
    source.mkdir()
    (source / "local.js").write_bytes(b"function run() {}\n")
    (source / "module.mjs").write_bytes(
        b'import Imported from "./absent.mjs"; export class Job {}\n'
    )
    (source / "broken.cjs").write_bytes(b"const broken = ;\n")
    (tmp_path / "AGENTS.md").write_text(
        "Run `run()` function in `tools/local.js`.\n"
        "Use `Job` or `Imported` in `tools/module.mjs`.\n"
        "Read `broken` constant in `tools/broken.cjs`.\n",
        encoding="utf-8",
    )

    assert scan_instructions(tmp_path).errors == [
        "AGENTS.md:2: `Imported` in `tools/module.mjs`: missing definition",
        "AGENTS.md:3: `broken` in `tools/broken.cjs`: parse failure: invalid JavaScript syntax at source line and column 1:16",
    ]


@pytest.mark.parametrize(
    ("target", "body", "names", "missing"),
    [
        (
            "status.py",
            "class Status:\n    global global_value\n    OK = 1\n    py: int = 5\n    global_value = 7\n",
            "`Status.OK`, `Status.py`, `global_value`, and `Status.global_value`",
            "Status.global_value",
        ),
        (
            "status.mjs",
            "class Status { static OK = 1; missing = 2; }",
            "`Status.OK` or `Status.missing`",
            "Status.missing",
        ),
    ],
)
def test_class_binding_references_keep_true_and_stale_claims(
    tmp_path: Path, request: pytest.FixtureRequest, target: str, body: str, names: str, missing: str
) -> None:
    """Class-bound names count, and a valid name does not hide a stale one."""
    if target.endswith(".mjs"):
        request.getfixturevalue("javascript_runtime")
    source = tmp_path / "tools"
    source.mkdir()
    (source / target).write_text(body, encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(f"See {names} in `tools/{target}`.\n", encoding="utf-8")

    assert scan_instructions(tmp_path).errors == [
        f"AGENTS.md:1: `{missing}` in `tools/{target}`: missing definition"
    ]


def test_nested_python_classes_keep_qualified_names(tmp_path: Path) -> None:
    """Report a stale nested-class claim alongside valid class and member claims."""
    source = tmp_path / "tools"
    source.mkdir()
    (source / "config.py").write_text(
        "class Config:\n"
        "    class Meta:\n"
        "        strict: bool = True\n"
        "        def check(self):\n"
        "            class Hidden: pass\n"
        "    global GlobalConfig\n"
        "    class GlobalConfig:\n"
        "        valid = True\n",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text(
        "See `Config.Meta` class in `tools/config.py`.\n"
        "Use `Config.Meta.check()`, `Config.Meta.strict`, `Config.Meta.check.Hidden`, and `GlobalConfig.valid` in the same file.\n"
        "See `Config.GlobalConfig` class in `tools/config.py`.\n",
        encoding="utf-8",
    )

    assert scan_instructions(tmp_path).errors == [
        "AGENTS.md:2: `Config.Meta.check.Hidden` in `tools/config.py`: missing definition",
        "AGENTS.md:3: `Config.GlobalConfig` in `tools/config.py`: missing definition",
    ]


def test_same_file_uses_the_latest_concrete_path_even_without_an_earlier_symbol() -> None:
    """A path mention can initialize or replace the current paragraph's file."""
    text = (
        "Open `tools/b.py`. Call `run()` in the same file.\n\n"
        "See `load` in `tools/a.py`. Open `tools/b.py` and call `run()` in the same file.\n\n"
        "The later paragraph leaves `run()` in the same file unresolved.\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("run", "tools/b.py", 1),
        CodeReference("load", "tools/a.py", 3),
        CodeReference("run", "tools/b.py", 3),
    ]


def test_backticked_commands_do_not_set_the_previous_path() -> None:
    """Keep a preceding file through commands and leave an unknown file unresolved."""
    text = (
        "See `load` in `tools/a.py`. Run `pytest tests/test_a.py`. Check `save` in the same file.\n\n"
        "Run `node tools/check.mjs`. Call `run()` in the same file.\n\n"
        "Read `load` in `tools/my files/a.py`. Check `save` in the same file.\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 1),
        CodeReference("save", "tools/a.py", 1),
        CodeReference("load", "tools/my files/a.py", 5),
        CodeReference("save", "tools/my files/a.py", 5),
    ]


def test_a_method_phrase_does_not_hide_a_stale_class_claim(tmp_path: Path) -> None:
    """Treat the class as the name in the claim when a method also appears."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "old.py").write_text("from current import Job\nclass Worker: pass\n", encoding="utf-8")
    (tools / "current.py").write_text("class Job: pass\nclass Worker: pass\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "Use the `run` method of `Job` in `tools/old.py`.\n"
        "Use the `run` method of `Job` in `tools/current.py`.\n"
        "Use the `run` method of `Job` and `Worker` in `tools/old.py`.\n"
        "Use the `run` method of `Job`, `Worker` in `tools/old.py`.\n"
        "Use the `run` method of `Job` or `Worker` in `tools/current.py`.\n",
        encoding="utf-8",
    )

    assert scan_instructions(tmp_path).errors == [
        "AGENTS.md:1: `Job` in `tools/old.py`: missing definition",
        "AGENTS.md:3: `Job` in `tools/old.py`: missing definition",
        "AGENTS.md:4: `Job` in `tools/old.py`: missing definition",
    ]


def test_longer_code_spans_leave_later_single_backtick_claims_visible() -> None:
    """Skip quoted syntax while keeping the real assertion on the same line."""
    text = (
        "Use ``x`` then `load` in `tools/a.py`.\n"
        "Example `` `fake` in `tools/example.py` `` then `save` in `tools/a.py`.\n"
        "Example ``` ``quoted``\n"
        "`fake` in `tools/example.py` ``` then `read` in `tools/b.py`.\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 1),
        CodeReference("save", "tools/a.py", 2),
        CodeReference("read", "tools/b.py", 4),
    ]


def test_whole_code_spans_set_the_claim_path_and_keep_its_physical_line(tmp_path: Path) -> None:
    """Delimiter width and Markdown padding leave the authored claim unchanged."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "a.py").write_text("def load(): pass\ndef save(): pass\n", encoding="utf-8")
    (tools / "b.py").write_text("def moved(): pass\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "See `load` in `tools/a.py`.\n"
        "Check ``moved()`` and\n"
        "` retired ` in\n"
        "`` tools/b.py ``.\n"
        "Call ``save`` in the same file.\n\n"
        "Call ``elsewhere`` in the same file.\n",
        encoding="utf-8",
    )
    result = scan_instructions(tmp_path)
    assert result.references == [
        ("AGENTS.md", CodeReference("load", "tools/a.py", 1)),
        ("AGENTS.md", CodeReference("moved", "tools/b.py", 2)),
        ("AGENTS.md", CodeReference("retired", "tools/b.py", 3)),
        ("AGENTS.md", CodeReference("save", "tools/b.py", 5)),
    ]
    assert result.errors == [
        "AGENTS.md:3: `retired` in `tools/b.py`: missing definition",
        "AGENTS.md:5: `save` in `tools/b.py`: missing definition",
    ]


def test_inline_samples_and_bare_paths_preserve_their_own_scope() -> None:
    """A sample stays opaque while a whole path can initialize the paragraph."""
    text = (
        "Open `` tools/a.py ``. Example ``See `retired` in `tools/b.py`!``.\n"
        "Call `save` in the same file.\n\n"
        "Open ``node tools/b.py``. Call `retired` in the same file.\n"
    )
    assert list(references_in_instructions(text)) == [CodeReference("save", "tools/a.py", 2)]


def test_code_span_padding_removes_one_ascii_space_at_each_edge() -> None:
    """Code span padding preserves meaningful remaining spaces and physical lines."""
    text = (
        "Call ``\n"
        "read\n"
        "`` in `` tools/local\n"
        "file.py ``.\n"
        "Call ``  ignored  `` in `tools/a.py`.\n"
        "Call ``\tignored\t`` in `tools/a.py`.\n"
    )
    assert list(references_in_instructions(text)) == [
        CodeReference("read", "tools/local file.py", 2)
    ]


def test_escaped_tick_can_precede_a_wider_code_span() -> None:
    """An escaped tick is literal and leaves the following delimiter available."""
    text = (
        r"See \```retired`` in ``tools/a.py``. See ``good`` in ``tools/b.py``."
        "\nCall `save` in the same file."
    )
    assert list(references_in_instructions(text)) == [
        CodeReference("retired", "tools/a.py", 1),
        CodeReference("good", "tools/b.py", 1),
        CodeReference("save", "tools/b.py", 2),
    ]


def test_wrapped_inline_code_leaves_later_claims_visible() -> None:
    """A command can wrap onto the line that contains the real assertion."""
    text = "Run `uv run\npytest` before changing `load` in `tools/a.py`.\n"

    assert list(references_in_instructions(text)) == [CodeReference("load", "tools/a.py", 2)]


def test_fenced_examples_do_not_hide_surrounding_claims() -> None:
    """Blank lines in examples leave prose and paragraph-local context intact."""
    text = (
        "See `load` in `tools/a.py`.\n"
        "```markdown\n\n"
        "See `example` in `tools/ignored.py`.\n"
        "````\n"
        "Check `save` in the same file. See `read` in `tools/b.py`.\n"
        "~~~text\n"
        "See `fake` in `tools/ignored.py`.\n\n"
        "~~~\n"
        "See `write` in `tools/c.py`.\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 1),
        CodeReference("read", "tools/b.py", 6),
        CodeReference("write", "tools/c.py", 11),
    ]


@pytest.mark.parametrize("fence", ("```", "~~~"), ids=("backticks", "tildes"))
@pytest.mark.parametrize(
    ("suffix", "expected"),
    (
        pytest.param(" \t", CodeReference("first", "tools/a.py", 3), id="spaces-and-tab"),
        pytest.param("\u00a0", CodeReference("second", "tools/b.py", 5), id="nonbreaking-space"),
        pytest.param("\f", CodeReference("second", "tools/b.py", 5), id="form-feed"),
    ),
)
def test_closing_fence_accepts_only_spaces_and_tabs(
    fence: str, suffix: str, expected: CodeReference
) -> None:
    """Keep both physical references on the correct side of the fence."""
    text = (
        f"{fence}text\n"
        f"{fence}{suffix}\n"
        "See `first` in `tools/a.py`.\n"
        f"{fence}\n"
        "See `second` in `tools/b.py`.\n"
    )

    assert list(references_in_instructions(text)) == [expected]


@pytest.mark.parametrize(
    ("gap", "is_blank"),
    ((" \t", True), ("\u00a0", False), ("\f", False)),
    ids=("spaces-and-tab", "nonbreaking-space", "form-feed"),
)
@pytest.mark.parametrize(
    ("source", "prior", "following"),
    (
        pytest.param(
            "- ~~~text\n  code\n{gap}\n  See `stale` in `tools/a.py`.\n",
            (),
            CodeReference("stale", "tools/a.py", 4),
            id="list-fence",
        ),
        pytest.param(
            "Intro.\n{gap}\n    See `stale` in `tools/a.py`.\n",
            (),
            CodeReference("stale", "tools/a.py", 3),
            id="indented-paragraph-continuation",
        ),
        pytest.param(
            "See `load` in `tools/a.py`.\n{gap}\nCheck `retired` in the same file.\n",
            (CodeReference("load", "tools/a.py", 1),),
            CodeReference("retired", "tools/a.py", 3),
            id="paragraph-path",
        ),
        pytest.param(
            "> See `load` in `tools/a.py`.\n{gap}\nCheck `retired` in the same file.\n",
            (CodeReference("load", "tools/a.py", 1),),
            CodeReference("retired", "tools/a.py", 3),
            id="lazy-quote-path",
        ),
    ),
)
def test_only_spaces_and_tabs_count_as_blank_markdown_lines(
    gap: str,
    is_blank: bool,
    source: str,
    prior: tuple[CodeReference, ...],
    following: CodeReference,
) -> None:
    """Keep reference context across nonblank lines that resemble blank separators."""
    expected = prior if is_blank else (*prior, following)
    assert tuple(references_in_instructions(source.format(gap=gap))) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        pytest.param(
            "Use `src/old.py`.\n"
            "<!--\nUse `hidden` in `src/ghost.py`.\n```html\n"
            "--> Use `literal` in `src/ghost.py`.\n"
            "Use `unresolved` in the same file.\n"
            "Use `visible` in `src/good.py`.\n",
            (CodeReference("visible", "src/good.py", 7),),
            id="block-with-hidden-fence-and-closing-line-tail",
        ),
        pytest.param(
            "Use `src/good.py`. Note <!--\nUse `hidden` in `src/ghost.py`.\n"
            "--> and `visible` in the same file.\n",
            (CodeReference("visible", "src/good.py", 3),),
            id="multiline-inline-comment",
        ),
        pytest.param(
            "```html\n<!--\n```\n``<!--`` and `first` in `src/good.py`.\n"
            "\nUse `second` in `src/good.py`.\n",
            (CodeReference("first", "src/good.py", 4), CodeReference("second", "src/good.py", 6)),
            id="literal-comment-openers",
        ),
        pytest.param(
            "> <!--\n> Use `hidden` in `src/ghost.py`.\nUse `visible` in `src/good.py`.\n",
            (CodeReference("visible", "src/good.py", 3),),
            id="quote-container-end",
        ),
        pytest.param(
            "- <!--\n  Use `hidden` in `src/ghost.py`.\n- Use `visible` in `src/good.py`.\n",
            (CodeReference("visible", "src/good.py", 3),),
            id="list-container-end",
        ),
        pytest.param(
            "Prose <!--\nUse `visible` in `src/good.py`.\n\n--> separate paragraph.\n",
            (CodeReference("visible", "src/good.py", 2),),
            id="incomplete-inline-comment",
        ),
        pytest.param(
            "Prose \\<!-- Use `visible` in `src/good.py`. -->\n",
            (CodeReference("visible", "src/good.py", 1),),
            id="escaped-inline-opener",
        ),
        pytest.param(
            "Use `bridged` <!-- partial --> in `src/good.py`. "
            "Now use `visible` in `src/good.py`.\n",
            (CodeReference("visible", "src/good.py", 1),),
            id="inline-token-cannot-join-a-claim",
        ),
        pytest.param(
            "<!--\nUse `hidden` in `src/ghost.py`.\n",
            (),
            id="document-end",
        ),
        pytest.param(
            "    <!--\n    Use `hidden` in `src/ghost.py`.\n\nUse `visible` in `src/good.py`.\n",
            (CodeReference("visible", "src/good.py", 4),),
            id="indented-code",
        ),
        pytest.param(
            "Use `src/old.py`.\n<!-- hidden -->\nUse `lost` in the same file.\n",
            (),
            id="single-line-block-breaks-context",
        ),
        pytest.param(
            "Before <!--> and <!---> use `visible` in `src/good.py`.\n",
            (CodeReference("visible", "src/good.py", 1),),
            id="empty-inline-comments",
        ),
    ),
)
def test_comments_do_not_supply_instruction_references(
    text: str, expected: tuple[CodeReference, ...]
) -> None:
    """Skip comments while preserving Markdown precedence and source locations."""
    assert tuple(references_in_instructions(text)) == expected


@pytest.mark.parametrize(
    "prefix",
    (
        '[guide](./path.md "<!--")',
        "[guide](./path(a(b)).md '<!--')",
        '<span title="<!--">label</span>',
    ),
    ids=("double-quoted-link-title", "nested-destination", "html-attribute"),
)
def test_comment_like_attribute_text_cannot_hide_prose(prefix: str) -> None:
    """Recognize hidden markup fields before looking for a real comment."""
    text = (
        f"Before {prefix} use `first` in `src/good.py`. "
        "<!-- Use `hidden` in `src/ghost.py`. --> Use `second` in the same file."
    )
    assert tuple(references_in_instructions(text)) == (
        CodeReference("first", "src/good.py", 1),
        CodeReference("second", "src/good.py", 1),
    )


def test_link_title_scanning_keeps_link_labels_visible() -> None:
    """Check the visible label and skip a closed comment after the link."""
    text = (
        '[Use `first` in `src/good.py`.](./guide.md "<!--") '
        "Use `second` in the same file. <!-- hidden -->"
    )
    assert tuple(references_in_instructions(text)) == (
        CodeReference("first", "src/good.py", 1),
        CodeReference("second", "src/good.py", 1),
    )


@pytest.mark.parametrize("tag", ("pre", "SCRIPT", "style", "textarea"))
def test_raw_html_literal_blocks_hide_examples(tag: str) -> None:
    """Ignore source in a raw HTML literal block, including blank lines."""
    text = (
        f'<{tag} class="example">\n'
        "Use `hidden` in `src/ghost.py`.\n\n"
        "Use `another` in `src/ghost.py`.\n"
        f"</{tag.swapcase()}> Use `literal` in `src/ghost.py`.\n"
        "Use `visible` in `src/good.py`.\n"
    )

    assert tuple(references_in_instructions(text)) == (CodeReference("visible", "src/good.py", 6),)


@pytest.mark.parametrize(
    ("text", "visible_line"),
    (
        pytest.param(
            '<pre data-example="raw">Use `hidden` in `src/ghost.py`.</style>\n'
            "Use `visible` in `src/good.py`.\n",
            2,
            id="same-line-cross-tag-closer",
        ),
        pytest.param(
            "> <pre>\n> Use `hidden` in `src/ghost.py`.\nUse `visible` in `src/good.py`.\n",
            3,
            id="quote-container-end",
        ),
        pytest.param(
            "- <style>\n  Use `hidden` in `src/ghost.py`.\n- Use `visible` in `src/good.py`.\n",
            3,
            id="list-container-end",
        ),
        pytest.param(
            "<preview>Use `visible` in `src/good.py`.</preview>\n",
            1,
            id="unrelated-tag-prefix",
        ),
        pytest.param(
            "```html\n<pre>\n```\nUse `visible` in `src/good.py`.\n",
            4,
            id="literal-marker-inside-markdown-fence",
        ),
    ),
)
def test_raw_html_literal_block_boundaries(text: str, visible_line: int) -> None:
    """Resume Markdown after an explicit block end or a container boundary."""
    assert tuple(references_in_instructions(text)) == (
        CodeReference("visible", "src/good.py", visible_line),
    )


@pytest.mark.parametrize(
    ("source", "reference_line"),
    (
        pytest.param(
            "<table><tr><td>\n"
            "<pre>\n"
            "\n"
            "Use `real` in `tools/real.py`.\n"
            "</pre>\n"
            "</td></tr></table>\n",
            4,
            id="block-tag",
        ),
        pytest.param(
            "<widget>\n<pre>\n\nUse `real` in `tools/real.py`.\n</pre>\n</widget>\n",
            4,
            id="standalone-tag",
        ),
        pytest.param(
            "<?tool\n<pre>\n?>\n\nUse `real` in `tools/real.py`.\n",
            5,
            id="processing-instruction",
        ),
        pytest.param(
            "<!DOCTYPE\n<pre>\n\nUse `real` in `tools/real.py`.\n",
            4,
            id="declaration",
        ),
        pytest.param(
            "<![CDATA[\n<pre>\n]]>\n\nUse `real` in `tools/real.py`.\n",
            5,
            id="cdata",
        ),
        pytest.param(
            "> <table>\n> <pre>\n>\n> Use `real` in `tools/real.py`.\n> </pre>\n",
            4,
            id="quoted-block-tag",
        ),
        pytest.param(
            "- <table>\n  <pre>\n\n  Use `real` in `tools/real.py`.\n  </pre>\n",
            4,
            id="list-block-tag",
        ),
        pytest.param(
            "> - <table>\n>   <pre>\nUse `real` in `tools/real.py`.\n</pre>\n",
            3,
            id="quoted-list-exit",
        ),
        pytest.param(
            "Ordinary paragraph.\n"
            "<widget>\n"
            "<pre>\n"
            "\n"
            "Use `fake` in `tools/example.py`.\n"
            "</pre>\n"
            "Use `real` in `tools/real.py`.\n",
            7,
            id="standalone-tag-with-active-paragraph",
        ),
    ),
)
def test_outer_html_block_owns_nested_literal_tags(source: str, reference_line: int) -> None:
    """Keep nested tag text within its owning block and resume real prose."""
    assert tuple(references_in_instructions(source)) == (
        CodeReference("real", "tools/real.py", reference_line),
    )


def test_quoted_paragraphs_and_nested_fences_keep_reference_context() -> None:
    """Quote-only lines and nested quote boundaries reset the previous path."""
    text = (
        "> See `load` in `tools/a.py`.\n"
        "> Check `save` in the\n"
        "> same file.\n"
        ">\n"
        "> Check `unrelated` in the same file.\n"
        "> > See `read` in `tools/b.py`.\n"
        "> > ~~~text\n"
        "> > See `example` in `tools/ignored.py`.\n"
        "> > ~~~\n"
        "> Check `outer` in the same file.\n"
        "> See `execute`\n"
        "> in `tools/c.py`.\n"
        "\n"
        "~~~text\n"
        "> See `also_ignored` in `tools/ignored.py`.\n"
        "~~~\n"
        "> ```text\n"
        "> See `unclosed_example` in `tools/ignored.py`.\n"
        "See `outside` in `tools/d.py`.\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 1),
        CodeReference("save", "tools/a.py", 2),
        CodeReference("read", "tools/b.py", 6),
        CodeReference("execute", "tools/c.py", 11),
        CodeReference("outside", "tools/d.py", 19),
    ]


@pytest.mark.parametrize("separator", ["---", "***", "___"])
def test_outer_thematic_break_clears_nested_quote_context(separator: str) -> None:
    """A break in the outer quote starts a paragraph without the inner quote's path."""
    text = (
        "> > See `first` in `tools/example.py`.\n"
        f"> {separator}\n"
        "> Check `unrelated` in the same file.\n"
    )

    assert list(references_in_instructions(text)) == [CodeReference("first", "tools/example.py", 1)]


def test_leaving_a_quoted_list_ends_its_unclosed_fence() -> None:
    """Prose in the containing quote is visible after the list's fenced block ends."""
    text = (
        "> - ~~~text\n"
        ">   See `example` in `tools/ignored.py`.\n"
        "> See `stale` in `tools/example.py`.\n"
    )

    assert list(references_in_instructions(text)) == [CodeReference("stale", "tools/example.py", 3)]


@pytest.mark.parametrize(
    ("indent", "expected"),
    [
        (">\t ", []),
        (">\t  ", [CodeReference("stale", "tools/example.py", 3)]),
        (" >\t   ", [CodeReference("stale", "tools/example.py", 3)]),
    ],
)
def test_quoted_tab_padding_does_not_consume_literal_indentation(
    indent: str, expected: list[CodeReference]
) -> None:
    """Only quotes with at most three content indentation columns open a fence."""
    text = f"{indent}~~~text\n{indent}earlier content\n> See `stale` in `tools/example.py`.\n"

    assert list(references_in_instructions(text)) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "- > See `load` in `tools/a.py`.\n  > Check `retired` in the same file.\n",
            [CodeReference("load", "tools/a.py", 1), CodeReference("retired", "tools/a.py", 2)],
        ),
        (
            "- Step\n  > Note\n\n    ~~~text\n    See `example` in `tools/ignored.py`.\n    ~~~\n",
            [],
        ),
        (
            (
                "1. Item.\n"
                "\n"
                "Prose.\n"
                "\n"
                "   ~~~text\n"
                "See `example` in `tools/ignored.py`.\n"
                "   ~~~\n"
                "See `stale` in `tools/a.py`.\n"
            ),
            [CodeReference("stale", "tools/a.py", 8)],
        ),
        (
            "- > ~~~\n> See `stale` in `tools/a.py`.\n",
            [CodeReference("stale", "tools/a.py", 2)],
        ),
        (
            "- > See `load` in `tools/a.py`.\n > Check `retired` in the same file.\n",
            [CodeReference("load", "tools/a.py", 1)],
        ),
        (
            (
                "10. > ~~~text\n"
                "    > See `example` in `tools/ignored.py`.\n"
                "    > ~~~\n"
                "    > See `stale` in `tools/a.py`.\n"
            ),
            [CodeReference("stale", "tools/a.py", 4)],
        ),
        (
            (
                "1. Item.\n"
                "## Next\n"
                "\n"
                "   ~~~text\n"
                "See `example` in `tools/ignored.py`.\n"
                "   ~~~\n"
                "See `stale` in `tools/a.py`.\n"
            ),
            [CodeReference("stale", "tools/a.py", 7)],
        ),
        (
            "- > 10. > Note\n>     > ~~~\n>> See `stale` in `tools/a.py`.\n",
            [CodeReference("stale", "tools/a.py", 3)],
        ),
        (
            (
                "1. a\n"
                "    - > See `load` in `tools/a.py`.\n"
                "    > Check `retired` in the same file.\n"
            ),
            [CodeReference("load", "tools/a.py", 2)],
        ),
        (
            (
                "1. a\n"
                "    - > See `load` in `tools/a.py`.\n"
                "      > Check `retired` in the same file.\n"
            ),
            [CodeReference("load", "tools/a.py", 2), CodeReference("retired", "tools/a.py", 3)],
        ),
    ],
    ids=[
        "list-opens-quote",
        "list-resumes-after-quote",
        "dedented-prose-ends-list",
        "dedented-quote-ends-list-fence",
        "dedented-quote-does-not-inherit-list-path",
        "ordered-list-quote-continuation",
        "heading-ends-list-scope",
        "dedenting-discards-deeper-list-padding",
        "dedent-to-enclosing-list-quote",
        "continue-deep-list-quote",
    ],
)
def test_quote_and_list_containers_preserve_their_own_indentation(
    text: str, expected: list[CodeReference]
) -> None:
    """Distinguish list-owned content from quote content and subsequent prose."""
    assert list(references_in_instructions(text)) == expected


def test_python_unicode_references_compare_as_source_identifiers(tmp_path: Path) -> None:
    """Use Python's normalized definitions while reporting the original spelling."""
    target = tmp_path / "tools/example.py"
    target.parent.mkdir()
    target.write_text(
        "def \u03c0(): pass\nclass \u0394:\n    def caf\u00e9(self): pass\na\u0301 = 1\n",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text(
        "Use `\u03c0()`, `\u0394.cafe\u0301`, and `a\u0301` in `tools/example.py`.\n"
        "Use `\u03c1` in the same file, then `\u0394.re\u0301tired()` in the same file.\n",
        encoding="utf-8",
    )

    report = scan_instructions(tmp_path)
    assert [ref.name for _, ref in report.references] == [
        "\u03c0",
        "\u0394.cafe\u0301",
        "a\u0301",
        "\u03c1",
        "\u0394.re\u0301tired",
    ]
    assert report.errors == [
        "AGENTS.md:2: `\u03c1` in `tools/example.py`: missing definition",
        "AGENTS.md:2: `\u0394.re\u0301tired` in `tools/example.py`: missing definition",
    ]


@pytest.mark.usefixtures("javascript_runtime")
def test_javascript_unicode_references_keep_distinct_spellings(tmp_path: Path) -> None:
    """JavaScript references preserve spelling rather than applying Python normalization."""
    target = tmp_path / "tools/example.mjs"
    target.parent.mkdir()
    target.write_text("const caf\u00e9 = 1, $ready = true, a\u037a = 2;\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "Use `caf\u00e9`, `$ready`, and `a\u037a` in `tools/example.mjs`. "
        "Use `cafe\u0301` and `b\u037a` in the same file.\n",
        encoding="utf-8",
    )

    report = scan_instructions(tmp_path)
    assert [ref.name for _, ref in report.references] == [
        "caf\u00e9",
        "$ready",
        "a\u037a",
        "cafe\u0301",
        "b\u037a",
    ]
    assert report.errors == [
        "AGENTS.md:1: `cafe\u0301` in `tools/example.mjs`: missing definition",
        "AGENTS.md:1: `b\u037a` in `tools/example.mjs`: missing definition",
    ]


def test_skipped_basenames_do_not_join_the_next_names() -> None:
    """Skip an explicit basename without dropping dotted symbol assertions."""
    text = (
        "See `main` in `setup.py` and `load` in `tools/a.py`.\n"
        "Use `run` method of `Job.prepare` in `tools/a.py`.\n"
        "Also see `build` in `Makefile.py` or `Job.run` in `tools/b.py`.\n"
        "Also see `marker` in `README` and `worker` in `tools/c.py`.\n"
        "See `run` method in `README` and `build` method in `tools/b.py`.\n"
        "See `run` method of `setup.py` and `read` in `tools/c.py`.\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 1),
        CodeReference("Job.prepare", "tools/a.py", 2),
        CodeReference("Job.run", "tools/b.py", 3),
        CodeReference("worker", "tools/c.py", 4),
        CodeReference("build", "tools/b.py", 5),
        CodeReference("read", "tools/c.py", 6),
    ]


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("1. ```sh\n   pytest\n   ```\n\nSee `load` in `tools/a.py`.\n", 5),
        (
            "- First:\n    ```sh\n    a\n\n    b\n    ```\n  See `load` in `tools/a.py`.\n    ```sh\n    c\n    ```\n",
            7,
        ),
        (
            "1. Check:\n    - Use Node.\n    ```sh\n    a\n\n    b\n    ```\n    See `load` in `tools/a.py`.\n    ```sh\n    c\n    ```\n",
            8,
        ),
    ],
    ids=["on-list-marker", "on-continuation-line", "after-nested-item"],
)
def test_list_fences_leave_prose_claims_visible(text: str, line: int) -> None:
    """Recognize fences opened on list items or on their continuation lines."""
    assert list(references_in_instructions(text)) == [CodeReference("load", "tools/a.py", line)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "See `load` in `tools/a.py`.\n- ```quoted``` then `save` in the same file.",
            [CodeReference("load", "tools/a.py", 1)],
        ),
        ("- - ~~~text\n    See `example` in `tools/ignored.py`.\n    ~~~", []),
        (
            "- ## See `read` in `tools/b.py`\n  Call `save` in the same file.",
            [CodeReference("read", "tools/b.py", 1)],
        ),
        (
            "- # ```\n      See `check` in `tools/ignored.py`.\n      ```\nSee `load` in `tools/a.py`.",
            [CodeReference("load", "tools/a.py", 4)],
        ),
        (
            "- -    ```\n      See `check` in `tools/ignored.py`.\n      ```\nSee `load` in `tools/a.py`.",
            [CodeReference("load", "tools/a.py", 4)],
        ),
        ("-     - ~~~\n        ~~~\n      See `check` in `tools/ignored.py`.", []),
        (
            "> See `load` in `tools/a.py`.\n    ```\nSee `check` in `tools/ignored.py`.\n    ```",
            [CodeReference("load", "tools/a.py", 1)],
        ),
        (
            "> - ~~~\n    > See `check` in `tools/a.py`.\n> - ~~~",
            [],
        ),
        (
            "> - ~~~\n    >   example\n>   See `load` in `tools/a.py`.",
            [CodeReference("load", "tools/a.py", 3)],
        ),
        (
            "- > See `load` in `tools/a.py`.\n      ~~~\n      See `check` in `tools/a.py`.\n      ~~~",
            [CodeReference("load", "tools/a.py", 1), CodeReference("check", "tools/a.py", 3)],
        ),
        (
            "- > See `load` in `tools/a.py`.\n      ```\nSee `check` in `tools/ignored.py`.\n      ```",
            [CodeReference("load", "tools/a.py", 1)],
        ),
    ],
    ids=[
        "inline-code-after-marker",
        "fence-in-nested-item",
        "heading-in-item",
        "indented-code-after-heading",
        "indented-code-after-nested-fence",
        "indented-code-after-excess-item-padding",
        "indented-inline-code-in-lazy-quote",
        "indented-code-between-quoted-list-fences",
        "quoted-claim-after-indented-code",
        "lazy-quoted-list-prose",
        "lazy-quoted-list-inline-code",
    ],
)
def test_list_items_classify_their_first_block(text: str, expected: list[CodeReference]) -> None:
    """List-item boundaries keep preceding paths out of a new block."""
    assert list(references_in_instructions(text)) == expected


@pytest.mark.parametrize("indent", ["    ", "\t"], ids=["spaces", "tab"])
def test_indented_code_blocks_do_not_create_references(indent: str) -> None:
    """Ignore indented examples at a block boundary and preserve the next prose line."""
    text = (
        "Example:\n\n"
        f"{indent}Use `fake` in `tools/ignored.py`.\n"
        f"{indent}> Use `fake` in `tools/ignored.py`.\n"
        "See `check` in `tools/a.py`.\n"
    )
    assert list(references_in_instructions(text)) == [CodeReference("check", "tools/a.py", 5)]


def test_indented_continuation_is_prose() -> None:
    """Keep an indented line that directly continues an active paragraph."""
    text = "See `read` in `tools/a.py`.\n    Call `check` in the same file.\n"
    assert list(references_in_instructions(text)) == [
        CodeReference("read", "tools/a.py", 1),
        CodeReference("check", "tools/a.py", 2),
    ]


@pytest.mark.parametrize("marker", ["-", "#"], ids=["bullet", "heading"])
def test_over_indented_marker_cannot_interrupt_root_prose(marker: str) -> None:
    """Keep same-file claims in prose without inventing a container for later code."""
    text = (
        f"See `load` in `tools/a.py`.\n    {marker} Check `retired` in the same file.\n\n"
        "      Use `fake` in `tools/ignored.py`.\n"
    )
    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 1),
        CodeReference("retired", "tools/a.py", 2),
    ]


@pytest.mark.parametrize(
    ("opening", "continuation", "expected_names"),
    [
        ("", "2. ", ["load", "retired"]),
        ("- ", "  2. ", ["load", "retired"]),
        ("1. ", "2. ", ["load"]),
        ("", "1. ", ["load"]),
        ("> 1. ", "2. ", ["load"]),
        ("> ", "2. ", ["load"]),
        ("1. > ", "   2. ", ["load"]),
        ("> ", "> 2. ", ["load", "retired"]),
    ],
    ids=[
        "root-paragraph",
        "list-item-paragraph",
        "next-ordered-item",
        "start-at-one",
        "leave-quoted-list",
        "leave-quoted-paragraph",
        "leave-embedded-quote",
        "same-quote-paragraph",
    ],
)
def test_ordered_marker_requires_one_to_start_inside_prose(
    opening: str, continuation: str, expected_names: list[str]
) -> None:
    """Keep the path inside prose and reset it at genuine new ordered items."""
    text = f"{opening}See `load` in `tools/a.py`.\n{continuation}Check `retired` in the same file."
    assert list(references_in_instructions(text)) == [
        CodeReference(name, "tools/a.py", line) for line, name in enumerate(expected_names, 1)
    ]


def test_nested_paragraph_after_quoted_list_stays_in_the_new_ordered_item() -> None:
    """Closing a quote can start an ordered list at a number above one."""
    text = "> 1. Note.\n10. Step.\n\n    See `gone` in `tools/a.py`.\n"
    assert list(references_in_instructions(text)) == [CodeReference("gone", "tools/a.py", 4)]


@pytest.mark.parametrize(
    "underline", ["===", "-", "--"], ids=["equals", "one-hyphen", "two-hyphens"]
)
def test_setext_heading_has_its_own_reference_context(underline: str) -> None:
    """The following paragraph cannot inherit a file from a setext heading."""
    text = f"See `load` in `tools/a.py`.\n{underline}\nCheck `retired` in the same file.\n"
    assert list(references_in_instructions(text)) == [CodeReference("load", "tools/a.py", 1)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "- >     See `fake` in `tools/ignored.py`.\n\nSee `load` in `tools/a.py`.",
            [CodeReference("load", "tools/a.py", 3)],
        ),
        ("- >   See\t`load` in `tools/a.py`.", [CodeReference("load", "tools/a.py", 1)]),
        ("- >\tSee `load` in `tools/a.py`.", [CodeReference("load", "tools/a.py", 1)]),
        ("- > \tSee `ignored` in `tools/code.py`.", []),
        ("> - > \tSee `load` in `tools/a.py`.", [CodeReference("load", "tools/a.py", 1)]),
        ("- > >\tSee `load` in `tools/a.py`.", [CodeReference("load", "tools/a.py", 1)]),
        ("> - > > \tSee `ignored` in `tools/code.py`.", []),
    ],
    ids=[
        "indent-starts-code",
        "inline-tab-keeps-prose",
        "tab-after-quote",
        "space-then-tab",
        "tab-in-quoted-list",
        "tab-after-nested-quote",
        "space-tab-after-deep-quote",
    ],
)
def test_quoted_list_marker_classifies_its_first_line(
    text: str, expected: list[CodeReference]
) -> None:
    """Only leading indentation controls the first line of a quoted list item."""
    assert list(references_in_instructions(text)) == expected


@pytest.mark.parametrize(
    ("opening", "thematic", "following", "inside_item"),
    [
        ("10. ", "    ***", "    ", True),
        ("- - ", "    ___", "    ", True),
        ("> 10. ", ">     ***", ">     ", True),
        ("10. > ", "    ***", "    ", True),
        ("", "    ***", "", False),
        ("10. ", "        ***", "    ", False),
        ("> ", "    ***", "", False),
    ],
    ids=[
        "wide-ordered-item",
        "nested-item",
        "quoted-ordered-item",
        "leave-embedded-quote",
        "overindented-root",
        "overindented-list",
        "overindented-quote-exit",
    ],
)
def test_thematic_break_uses_list_relative_indent(
    opening: str, thematic: str, following: str, inside_item: bool
) -> None:
    """A thematic break ends reference context when its container allows it."""
    text = (
        f"{opening}See `load` in `tools/a.py`.\n{thematic}\n"
        f"{following}Check `retired` in the same file.\n"
    )
    expected = [CodeReference("load", "tools/a.py", 1)]
    if not inside_item:
        expected.append(CodeReference("retired", "tools/a.py", 3))
    assert list(references_in_instructions(text)) == expected


def test_list_thematic_break_separates_code_span_parsing() -> None:
    """An unmatched delimiter before the break cannot hide a later claim."""
    text = "10. Avoid the ` character.\n    ***\n    See `stale` in `tools/a.py`.\n"
    assert list(references_in_instructions(text)) == [CodeReference("stale", "tools/a.py", 3)]


@pytest.mark.parametrize(
    ("opening", "marker"),
    [
        ("> Keep these references current.", "-"),
        ("> - Keep the loader.", "-"),
        ("> Keep these references current.", "#"),
    ],
    ids=["bullet", "bullet-in-quoted-list", "heading"],
)
def test_indented_marker_can_continue_quoted_prose(opening: str, marker: str) -> None:
    """An over-indented marker cannot interrupt a quote's active paragraph."""
    text = f"{opening}\n    {marker} See `retired` in `tools/a.py`.\n"
    assert list(references_in_instructions(text)) == [CodeReference("retired", "tools/a.py", 2)]


def test_indented_bare_marker_preserves_path_in_quoted_prose() -> None:
    """Keep a quote's path through an over-indented bare marker."""
    text = "> See `load` in `tools/a.py`.\n    -\n> Check `retired` in the same file.\n"
    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 1),
        CodeReference("retired", "tools/a.py", 3),
    ]


@pytest.mark.parametrize("marker", ["-", "1.   "], ids=["bullet", "ordered-with-padding"])
def test_list_without_text_on_marker_has_indented_prose(marker: str) -> None:
    """An item can start immediately after its marker and contain several paragraphs."""
    text = f"{marker}\n    Check the loader.\n\n    See `retired` in `tools/a.py`.\n"
    assert list(references_in_instructions(text)) == [CodeReference("retired", "tools/a.py", 4)]


def test_empty_list_item_cannot_interrupt_prose_or_own_later_code() -> None:
    """Keep the path across a paragraph marker and leave code after an empty item unread."""
    text = (
        "See `load` in `tools/a.py`.\n1.\n    Call `check` in the same file.\n\n"
        "-\n\n    See `ignored` in `tools/code.py`.\n"
    )
    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 1),
        CodeReference("check", "tools/a.py", 3),
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "-\n    >\n    See `check` in `tools/a.py`.",
            [CodeReference("check", "tools/a.py", 3)],
        ),
        (
            "-\n    >\n    > See `check` in `tools/a.py`.",
            [CodeReference("check", "tools/a.py", 3)],
        ),
        ("> -\n>\n>     See `ignored` in `tools/code.py`.", []),
    ],
    ids=["after-nested-quote", "inside-nested-quote", "blank-in-enclosing-quote"],
)
def test_empty_list_item_distinguishes_a_quote_marker_from_a_blank_line(
    text: str, expected: list[CodeReference]
) -> None:
    """A nested quote starts content, while a blank in the enclosing quote ends the item."""
    assert list(references_in_instructions(text)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            (
                '[setup]: https://example.invalid "Use `stale` in `tools/previous.py`."\n'
                "Use `unanchored` in the same file.\n"
                "Use `visible` in `tools/example.py`.\n"
            ),
            [CodeReference("visible", "tools/example.py", 3)],
        ),
        (
            (
                "[Use `visible` in `tools/example.py`][example].\n\n"
                "[example]:\n"
                '  <https://example.invalid> "Use `stale` in `tools/previous.py`."\n'
            ),
            [CodeReference("visible", "tools/example.py", 1)],
        ),
        (
            (
                "> [example]: https://example.invalid\n"
                '>   "Use `stale` in `tools/previous.py`."\n'
                ">\n"
                "> Use `visible` in `tools/example.py`.\n"
            ),
            [CodeReference("visible", "tools/example.py", 4)],
        ),
        (
            (
                '- [example]: https://example.invalid "Use `stale` in `tools/previous.py`."\n'
                "\n"
                "  Use `visible` in `tools/example.py`.\n"
            ),
            [CodeReference("visible", "tools/example.py", 3)],
        ),
        (
            (
                "Use `first` in `tools/example.py`.\n"
                '[not-a-definition]: https://example.invalid "Use `second` in the same file."\n'
            ),
            [
                CodeReference("first", "tools/example.py", 1),
                CodeReference("second", "tools/example.py", 2),
            ],
        ),
        (
            (
                '## [shown]: https://example.invalid "Use `heading_name` in `tools/example.py`."\n'
                '[hidden]: https://example.invalid "Use `stale` in `tools/previous.py`."\n'
                "Use `visible` in `tools/example.py`.\n"
            ),
            [
                CodeReference("heading_name", "tools/example.py", 1),
                CodeReference("visible", "tools/example.py", 3),
            ],
        ),
        (
            '[incomplete]: https://example.invalid "Use `visible` in `tools/example.py`.\n',
            [CodeReference("visible", "tools/example.py", 1)],
        ),
    ],
    ids=[
        "title-does-not-set-path",
        "visible-link-label",
        "quoted-definition",
        "definition-in-list",
        "definition-like-prose",
        "visible-atx-heading",
        "malformed-definition",
    ],
)
def test_reference_titles_are_not_instruction_claims(
    source: str, expected: list[CodeReference]
) -> None:
    """Ignore link definitions while retaining links and ordinary surrounding prose."""
    assert list(references_in_instructions(source)) == expected


@pytest.mark.parametrize(
    ("label", "destination", "defines_link"),
    [
        ("ref", "/example\x7f", False),
        ("\u00a0", "/example", True),
        (r"\]" * 500, "/example", False),
        (r"\]" * 499 + "a", "/example", True),
    ],
    ids=[
        "del-destination",
        "nbsp-label",
        "overlong-escaped-label",
        "max-length-escaped-label",
    ],
)
def test_reference_definition_lexical_boundaries(
    label: str, destination: str, defines_link: bool
) -> None:
    """Follow rendered link definitions without hiding malformed visible text."""
    source = f'[{label}]: {destination} "Use `visible` in `tools/example.py`."'
    expected = [] if defines_link else [CodeReference("visible", "tools/example.py", 1)]
    assert list(references_in_instructions(source)) == expected


@pytest.mark.parametrize("before", [False, True], ids=["definition-after", "definition-before"])
@pytest.mark.parametrize("image", ["", "!"], ids=["link", "image"])
def test_simple_reference_identifiers_are_hidden(tmp_path: Path, before: bool, image: str) -> None:
    """Suppress the original hidden claim regardless of definition order or image syntax."""
    claim = "Use `stale` in `tools/old.py`."
    definition = f"[{claim}]: /guide"
    reference = f"{image}[Guide][{claim}]"
    source = f"{definition}\n{reference}" if before else f"{reference}\n\n{definition}"
    (tmp_path / "AGENTS.md").write_text(source, encoding="utf-8")
    assert list(references_in_instructions(source)) == []
    result = scan_instructions(tmp_path)
    assert result.references == []
    assert result.errors == []


@pytest.mark.parametrize(
    ("prose", "lines"),
    [
        pytest.param("[Outer [Inner]][{claim}]", [1], id="challenge-shortcut"),
        pytest.param("[Outer [Inner][]][{claim}]", [1], id="challenge-collapsed"),
        pytest.param("[Outer [Inner](/inner)][{claim}]", [1], id="inner-inline"),
        pytest.param("[Outer [Inner][ref]][{claim}]", [1], id="inner-full"),
        pytest.param("[Outer ![Inner][ref]][{claim}]", [1], id="image-in-link"),
        pytest.param("![Outer [Inner][ref]][{claim}]", [1], id="link-in-image"),
        pytest.param("![Outer ![Inner][ref]][{claim}]", [1], id="image-in-image"),
        pytest.param("![{claim}][ref]", [1], id="visible-image-description"),
        pytest.param("[{claim}][ref]", [1], id="visible-link-text"),
        pytest.param("[{claim}]", [1], id="visible-shortcut"),
        pytest.param("[{claim}][]", [1], id="visible-collapsed"),
        pytest.param("[Guide][unknown {claim}]", [1], id="unresolved"),
        pytest.param("[Guide] [{claim}]", [1], id="separated-space"),
        pytest.param("[Guide]\t[{claim}]", [1], id="separated-tab"),
        pytest.param("[Guide]\n[{claim}]", [2], id="separated-newline"),
        pytest.param(r"\[Guide][{claim}]", [1], id="escaped-opener"),
        pytest.param("[Guid\u00e9][{claim}]", [1], id="unicode-text"),
        pytest.param("[Guide\ttext][{claim}]", [1], id="tab-in-text"),
        pytest.param("[Guide\ntext][{claim}]", [2], id="multiline-text"),
        pytest.param("[Guide][{claim}] `unmatched", [1], id="unmatched-backtick"),
        pytest.param("[Guide][{claim}] ]", [1], id="stray-close-rollback"),
        pytest.param("[Guide][{claim}] [unfinished", [1], id="stray-open-rollback"),
        pytest.param("[Guide][{claim}] [Inner]", [1], id="shortcut-rollback"),
        pytest.param("[Guide][{claim}] [Inner][]", [1], id="collapsed-rollback"),
        pytest.param("[Guide][{claim}] [Inner](/inner)", [1], id="inline-rollback"),
        pytest.param("[Guide][{claim}] [Inner][unknown]", [1], id="unresolved-rollback"),
        pytest.param("[Guide][{claim}] prose <!-- comment -->", [1], id="comment-rollback"),
        pytest.param("[Guide][{claim}] `<tag>`", [1], id="angle-in-code-rollback"),
        pytest.param(r"[Guide][{claim}] `\escape`", [1], id="escape-in-code-rollback"),
        pytest.param("``[Guide][{claim}]`` [Guide][{claim}]", [], id="apparent-link-in-code"),
        pytest.param("`[stray` [Guide][{claim}]", [], id="stray-bracket-in-code"),
        pytest.param("[][ {claim} ]", [], id="empty-text"),
        pytest.param("[Guide][{claim}] ![Image][{claim}] {claim}", [1], id="visible-sibling"),
        pytest.param("[Guide][{claim}]\n\n[Inner] {claim}", [3], id="paragraph-boundary"),
        pytest.param("[Guide][{claim}]\n# {claim}", [2], id="heading-boundary"),
        pytest.param("[Guide][{claim}]\n\n[^note]: {claim}", [3], id="footnote-body"),
        pytest.param('[{claim}](/guide "hidden")', [1], id="inline-title-fallback"),
    ],
)
def test_guarded_reference_fallback_preserves_source_claims(
    tmp_path: Path, prose: str, lines: list[int]
) -> None:
    """Keep exact references and diagnostics when a block falls outside the simple grammar."""
    claim = "Use `stale` in `tools/old.py`."
    source = prose.replace("{claim}", claim) + f"\n\n[Inner]: /inner\n[{claim}]: /guide"
    if "[ref]" in prose:
        source += "\n[ref]: /ref"
    expected = [CodeReference("stale", "tools/old.py", line) for line in lines]
    assert list(references_in_instructions(source)) == expected
    (tmp_path / "AGENTS.md").write_text(source, encoding="utf-8")
    result = scan_instructions(tmp_path)
    assert result.references == [("AGENTS.md", reference) for reference in expected]
    assert result.errors == [
        f"AGENTS.md:{line}: `stale` in `tools/old.py`: missing file" for line in lines
    ]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize(
    ("prose", "line"),
    [
        pytest.param("| A | B |\n| --- | --- |\n| [Guide | text][{claim}] |", 3, id="table-pipe"),
        pytest.param("See https://example.com/docs[Guide][{claim}]", 1, id="bare-url"),
    ],
)
def test_reference_guards_report_source_claims(
    tmp_path: Path, newline: str, prose: str, line: int
) -> None:
    """Report both guarded regressions at their physical source lines."""
    claim = "Use `stale` in `tools/old.py`."
    source = (prose.replace("{claim}", claim) + f"\n\n[{claim}]: /guide").replace("\n", newline)
    expected = [CodeReference("stale", "tools/old.py", line)]
    assert list(references_in_instructions(source)) == expected
    (tmp_path / "AGENTS.md").write_bytes(source.encode("utf-8"))
    result = scan_instructions(tmp_path)
    assert result.references == [("AGENTS.md", reference) for reference in expected]
    assert result.errors == [f"AGENTS.md:{line}: `stale` in `tools/old.py`: missing file"]


@pytest.mark.parametrize(
    ("prose", "lines"),
    [
        pytest.param("[Guide][{claim}]", [], id="start"),
        pytest.param("See [Guide][{claim}]", [], id="space"),
        pytest.param("See\t[Guide][{claim}]", [], id="tab"),
        pytest.param("See\n[Guide][{claim}]", [], id="newline"),
        pytest.param("See[Guide][{claim}]", [1], id="adjacent-letter"),
        pytest.param("([Guide][{claim}])", [1], id="adjacent-punctuation"),
        pytest.param("See\u00a0[Guide][{claim}]", [1], id="adjacent-nbsp"),
        pytest.param("See ![Guide][{claim}]", [], id="image-space"),
        pytest.param("See![Guide][{claim}]", [1], id="image-adjacent"),
        pytest.param("Pipe: | [Guide][{claim}]", [1], id="pipe-before"),
        pytest.param("[Guide][{claim}] Pipe: |", [1], id="pipe-after"),
        pytest.param("[Guide][{claim}] `|`", [1], id="pipe-in-code"),
        pytest.param("http://example.com [Guide][{claim}]", [1], id="http-before"),
        pytest.param("[Guide][{claim}] https://example.com", [1], id="https-after"),
        pytest.param("[Guide][{claim}] www.example.com", [1], id="www-after"),
        pytest.param("[Guide][{claim}] HTTPS://example.com", [1], id="uppercase-url"),
        pytest.param("[Guide][{claim}] `WwW.example.com`", [1], id="url-in-code"),
        pytest.param("[Guide][{claim}] https:/example.com", [], id="incomplete-scheme"),
        pytest.param("[Guide][{claim}] www-example.com", [], id="www-without-dot"),
    ],
)
def test_simple_reference_guard_controls(tmp_path: Path, prose: str, lines: list[int]) -> None:
    """Keep simple suppression and expose source claims when a guard rejects the block."""
    claim = "Use `stale` in `tools/old.py`."
    source = prose.replace("{claim}", claim) + f"\n\n[{claim}]: /guide"
    expected = [CodeReference("stale", "tools/old.py", line) for line in lines]
    assert list(references_in_instructions(source)) == expected
    (tmp_path / "AGENTS.md").write_text(source, encoding="utf-8")
    result = scan_instructions(tmp_path)
    assert result.references == [("AGENTS.md", reference) for reference in expected]
    assert result.errors == [
        f"AGENTS.md:{line}: `stale` in `tools/old.py`: missing file" for line in lines
    ]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
def test_table_cell_backtick_limitation(tmp_path: Path, newline: str) -> None:
    """Characterize the missed claim when a code span crosses table-cell boundaries."""
    source = (
        "| Character | Rule |\n| --- | --- |\n"
        "| ` | Escape it with `quote_tick` in `tools/old.py`. |"
    ).replace("\n", newline)
    assert list(references_in_instructions(source)) == []
    (tmp_path / "AGENTS.md").write_bytes(source.encode("utf-8"))
    result = scan_instructions(tmp_path)
    assert result.references == []
    assert result.errors == []


@pytest.mark.parametrize(
    ("prefix", "path", "errors"),
    [
        pytest.param(
            "",
            "tools/old.py",
            ["AGENTS.md:1: `stale` in `tools/old.py`: missing definition"],
            id="guarded-reuse",
        ),
        pytest.param("Pipe: | ", "tools/good.py", [], id="fallback-wrong-target"),
    ],
)
def test_reference_path_reuse_boundary(
    tmp_path: Path, prefix: str, path: str, errors: list[str]
) -> None:
    """Contrast ordinary path reuse with the documented pipe-fallback wrong-target limit."""
    source = (
        f"{prefix}See `tools/old.py`. [Guide][`tools/good.py`] Use `stale` in the same file.\n\n"
        "[`tools/good.py`]: /guide"
    )
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/old.py").write_text("present = 1\n", encoding="utf-8")
    (tmp_path / "tools/good.py").write_text("stale = 1\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(source, encoding="utf-8")
    expected = [CodeReference("stale", path, 1)]
    assert list(references_in_instructions(source)) == expected
    result = scan_instructions(tmp_path)
    assert result.references == [("AGENTS.md", reference) for reference in expected]
    assert result.errors == errors


@pytest.mark.parametrize(
    ("label", "definition_label", "destination", "hidden"),
    [
        pytest.param("{claim}", "{claim}", "/guide", True, id="plain"),
        pytest.param("{claim}", "USE `STALE` IN `TOOLS/OLD.PY`.", "/guide", True, id="ascii-case"),
        pytest.param(" \t{claim} \t", "{claim}", "/guide", True, id="edge-whitespace"),
        pytest.param("Use\t`stale`  in\t`tools/old.py`.", "{claim}", "/guide", True, id="tabs"),
        pytest.param(
            "Use\n`stale` in\n`tools/old.py`.", "{claim}", "/guide", True, id="multiline-use"
        ),
        pytest.param(
            "{claim}", "Use\n`stale` in\n`tools/old.py`.", "/guide", True, id="multiline-definition"
        ),
        pytest.param("{claim}", "{claim}", "\n /guide\t", True, id="destination-whitespace"),
        pytest.param(
            "{claim}", "{claim}", "https://a/b_~.-%20?x=1&y=2+#z", True, id="destination-characters"
        ),
        pytest.param("{claim}", "{claim}", '/guide "title"', False, id="titled-definition"),
        pytest.param("{claim}", "{claim}", "<guide>", False, id="angle-destination"),
        pytest.param("{claim}", "{claim}", "/guide(part)", False, id="complex-destination"),
        pytest.param("{claim}\u00e9", "{claim}\u00e9", "/guide", False, id="unicode-label"),
        pytest.param("{claim}\\!", "{claim}\\!", "/guide", False, id="escaped-label"),
        pytest.param("{claim}<tag>", "{claim}<tag>", "/guide", False, id="angle-label"),
    ],
)
def test_simple_reference_definition_subset(
    label: str, definition_label: str, destination: str, hidden: bool
) -> None:
    """Admit only the exact ASCII label and destination subset, with normalized lookup."""
    claim = "Use `stale` in `tools/old.py`."
    source = f"[Guide][{label}]\n\n[{definition_label}]: {destination}".replace("{claim}", claim)
    assert list(references_in_instructions(source)) == (
        [] if hidden else [CodeReference("stale", "tools/old.py", 1)]
    )


@pytest.mark.parametrize(
    ("label", "key"),
    [("", None), (" \t\n", None), ("a" * 999, "a" * 999), ("a" * 1000, None)]
    + [(f"a{character}b", None) for character in "[]\\<>\x00\x1f\x7f\u00a0"],
)
def test_simple_reference_label_boundaries(label: str, key: str | None) -> None:
    """Reject empty, oversized, non-ASCII, control and excluded label characters."""
    assert simple_reference_key(label) == key


@pytest.mark.parametrize("length", [999, 1000])
def test_simple_reference_length_limit(length: int) -> None:
    """Check both definition admission and suffix suppression at the raw length limit."""
    claim = "Use `stale` in `tools/old.py`."
    label = claim + "x" * (length - len(claim))
    source = f"[Guide][{label}]\n\n[{label}]: /guide"
    assert list(references_in_instructions(source)) == (
        [] if length == 999 else [CodeReference("stale", "tools/old.py", line) for line in (1, 3)]
    )


@pytest.mark.parametrize(
    "definition",
    [
        "```\n[{claim}]: /guide\n```",
        "<!--\n[{claim}]: /guide\n-->",
        "prose <!-- [{claim}]: /guide -->",
        "    [{claim}]: /guide",
        "# [{claim}]: /guide",
        "prose\n[{claim}]: /guide",
        "[{claim}]:",
        "[{claim}]: /guide extra",
        '[{claim}]: /guide "unfinished',
    ],
    ids=[
        "fence",
        "html-block",
        "inline-comment",
        "code-block",
        "heading",
        "prose",
        "empty",
        "extra",
        "malformed-title",
    ],
)
def test_ineligible_definition_locations_do_not_hide_references(definition: str) -> None:
    """Definition-like text outside complete leading definitions cannot authorize suppression."""
    source = f"[Guide][{{claim}}]\n\n{definition}".replace(
        "{claim}", "Use `stale` in `tools/old.py`."
    )
    assert next(references_in_instructions(source)) == CodeReference("stale", "tools/old.py", 1)


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize("before", [False, True], ids=["definition-after", "definition-before"])
def test_hidden_reference_paths_preserve_context_and_lines(newline: str, before: bool) -> None:
    """Preserve visible paragraph-local paths and physical lines in the guarded subset."""
    definition = "[Use `stale` in `tools/old.py`.]: /guide"
    prose = "`tools/right.py`\n[Guide][Use\n`stale` in `tools/old.py`.]\nUse `visible` in the same file."
    source = "\n\n".join([definition, prose] if before else [prose, definition])
    source += "\n\nUse `unanchored` in the same file."
    assert list(references_in_instructions(source.replace("\n", newline))) == [
        CodeReference("visible", "tools/right.py", 6 if before else 4)
    ]


def test_footnote_bodies_remain_instruction_prose() -> None:
    """Keep visible GFM footnote text out of the ordinary reference definition filter."""
    source = (
        "Check the migration note.[^migration]\n\n"
        '[^migration]: Reminder "Use `visible` in `tools/example.py`."\n\n'
        '[reference]: /example "Use `hidden` in `tools/previous.py`."\n'
        '[^migration notes]: /example "Use `hidden` in `tools/previous.py`."\n'
        '[^]: /example "Use `hidden` in `tools/previous.py`."\n'
    )
    assert list(references_in_instructions(source)) == [
        CodeReference("visible", "tools/example.py", 3)
    ]


def test_backslash_hard_breaks_keep_physical_claim_lines(tmp_path: Path) -> None:
    """Keep supported wraps working with an explicit Markdown line break."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "example.py").write_text("def visible(): ...\n", encoding="utf-8")
    hard_break = "\\\n"
    instruction = (
        f"Use `visible`,{hard_break}"
        f"and `stale` function in{hard_break}"
        "`tools/example.py`.\n"
        f"Use `missing` in the{hard_break}same file.\n"
        "\n"
        f"Use `unanchored` in the same{hard_break}file.\n"
    )
    (tmp_path / "AGENTS.md").write_text(instruction, encoding="utf-8")

    result = scan_instructions(tmp_path)
    assert result.errors == [
        "AGENTS.md:2: `stale` in `tools/example.py`: missing definition",
        "AGENTS.md:4: `missing` in `tools/example.py`: missing definition",
    ]
    assert result.references == [
        ("AGENTS.md", CodeReference("visible", "tools/example.py", 1)),
        ("AGENTS.md", CodeReference("stale", "tools/example.py", 2)),
        ("AGENTS.md", CodeReference("missing", "tools/example.py", 4)),
    ]


def test_assignment_expressions_bind_only_in_their_python_scope(tmp_path: Path) -> None:
    """Recognize named expressions that create module or class definitions."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "example.py").write_text(
        """
if (active := True):
    pass
values = [(last := n) for n in range(1)]
def configure(flag=(default := True)):
    return (local := flag)
cleaner = lambda: (lambda_only := False)
class Settings:
    if (READY := True):
        pass
    hidden = lambda: (class_lambda_only := False)
""",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text(
        "Use `active`, `last`, `default`, and `Settings.READY` in `tools/example.py`.\n"
        "Use `local`, `lambda_only`, `n`, and `Settings.class_lambda_only` in the same file.\n",
        encoding="utf-8",
    )
    result = scan_instructions(tmp_path)
    assert result.errors == [
        f"AGENTS.md:2: `{name}` in `tools/example.py`: missing definition"
        for name in ("local", "lambda_only", "n", "Settings.class_lambda_only")
    ]


@pytest.mark.usefixtures("javascript_runtime")
@pytest.mark.parametrize("suffix", [".js", ".mjs", ".cjs"])
def test_javascript_claims_for_static_string_member_names(tmp_path: Path, suffix: str) -> None:
    """Treat literal identifier keys as names and leave dynamic or narrower claims stale."""
    tools = tmp_path / "tools"
    tools.mkdir()
    filename = f"example{suffix}"
    (tools / filename).write_text(
        """class Job {
    "read"() {}
    ["save"]() {}
    static "READY" = 1;
    static ["DONE"] = 1;
    "field" = 1;
    ["settings.changed"]() {}
    [computed]() {}
    #hidden() {}
}
const worker = class { "run"() {} };
""",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text(
        f"Use `Job.read()`, `Job.save`, `Job.READY`, `Job.DONE`, and `worker.run` in `tools/{filename}`.\n"
        "Use `Job.field`, `Job.settings.changed`, `Job.computed`, and `Job.hidden` in the same file.\n",
        encoding="utf-8",
    )
    result = scan_instructions(tmp_path)
    assert result.errors == [
        f"AGENTS.md:2: `{name}` in `tools/{filename}`: missing definition"
        for name in ("Job.field", "Job.settings.changed", "Job.computed", "Job.hidden")
    ]


def test_literal_backticks_do_not_hide_claims() -> None:
    """Keep escaped backticks and prose block boundaries outside inline code."""
    text = (
        "- Avoid the ` character.\n"
        "- See `load` in `tools/a.py`.\n"
        "Keep the literal ` character.\n"
        "## See `read` in `tools/b.py`\n\n"
        r"Escape \` first, then see `save` in `tools/a.py`."
        "\n"
        r"An even run \\`file` in `tools/c.py` still opens a code span."
        "\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 2),
        CodeReference("read", "tools/b.py", 4),
        CodeReference("save", "tools/a.py", 6),
        CodeReference("file", "tools/c.py", 7),
    ]


def test_heading_text_has_its_own_paragraph_context() -> None:
    """Neither an unmatched delimiter nor a path in a heading governs later prose."""
    text = (
        "## The ` character\n"
        "See `load` in `tools/a.py`.\n"
        "## See `read` in `tools/b.py`\n"
        "Call `save` in the same file.\n"
    )

    assert list(references_in_instructions(text)) == [
        CodeReference("load", "tools/a.py", 2),
        CodeReference("read", "tools/b.py", 3),
    ]


@pytest.mark.parametrize("phrase", ["the\nsame file", "the same\nfile"])
def test_same_file_phrase_can_wrap(tmp_path: Path, phrase: str) -> None:
    """Wrapping a same-file reference still reports the stale name on its line."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "a.py").write_text("def load(): pass\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        f"See `load` in `tools/a.py`. Check `retired()` in {phrase}.\n", encoding="utf-8"
    )

    assert scan_instructions(tmp_path).errors == [
        "AGENTS.md:1: `retired` in `tools/a.py`: missing definition"
    ]


def test_python_nul_parse_failure_preserves_unrelated_reference_errors(tmp_path: Path) -> None:
    """Report NUL as a source parse failure on the supported Python runtimes."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "broken.py").write_bytes(b"def visible(): pass\n\x00")
    (tmp_path / "AGENTS.md").write_text(
        "See `visible` in `tools/broken.py`.\nSee `missing` in `tools/missing.py`.\n",
        encoding="utf-8",
    )

    assert scan_instructions(tmp_path).errors == [
        "AGENTS.md:1: `visible` in `tools/broken.py`: parse failure: source code string cannot contain null bytes",
        "AGENTS.md:2: `missing` in `tools/missing.py`: missing file",
    ]


@pytest.mark.parametrize(
    "source",
    [
        "class Config:\n    values = [(READY := item) for item in ()]\n",
        "value: (NAME := int)\n",
    ],
    ids=[
        "class-comprehension",
        "annotation",
    ],
)
def test_invalid_python_assignment_context_reports_native_parse_failure(
    tmp_path: Path, source: str
) -> None:
    """Reject contextual syntax errors instead of counting impossible bindings."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "broken.py").write_text(source, encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "Use `Config.READY` in `tools/broken.py`.\n", encoding="utf-8"
    )
    with pytest.raises(SyntaxError) as error:
        compile(source, "broken.py", "exec", dont_inherit=True)

    assert scan_instructions(tmp_path).errors == [
        f"AGENTS.md:1: `Config.READY` in `tools/broken.py`: parse failure: {error.value.msg}"
    ]


@pytest.mark.usefixtures("javascript_runtime")
def test_javascript_reports_the_furthest_failure_when_both_modes_reject() -> None:
    """Report the broken declaration rather than a legal CommonJS top-level return."""
    with pytest.raises(
        SyntaxError, match=r"^invalid JavaScript syntax at source line and column 2:16$"
    ):
        javascript_definitions(b"return;\nconst broken = ;", ".js")


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (3, "the installed Node.js runtime does not expose its bundled JavaScript parser"),
        (5, "JavaScript parser could not read its standard input"),
    ],
)
def test_javascript_parser_unavailable_failures_are_distinguished(
    monkeypatch: pytest.MonkeyPatch, status: int, message: str
) -> None:
    """Do not confuse an unavailable built-in or input failure with an empty definition set."""
    monkeypatch.setattr(shutil, "which", lambda _name: "/test/node")

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess("node", status, b"", b"")

    monkeypatch.setitem(globals(), "_run_javascript_probe", run)
    with pytest.raises(SyntaxError, match=rf"^{re.escape(message)}$"):
        javascript_definitions(b"let valid;", ".js")


@pytest.mark.parametrize("failure", ["timeout", "launch"])
def test_javascript_parser_process_failures_are_reported(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Summarize a child-process failure without exposing an absolute filename."""
    monkeypatch.setitem(globals(), "_JAVASCRIPT_TIMEOUT_SECONDS", 10)
    monkeypatch.setattr(shutil, "which", lambda _name: "/test/node")

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if failure == "timeout":
            raise subprocess.TimeoutExpired("node", 10)
        raise PermissionError(errno.EACCES, "permission denied by fixture", "/private/node")

    monkeypatch.setitem(globals(), "_run_javascript_probe", run)
    expected = (
        "timed out after 10 seconds" if failure == "timeout" else "permission denied by fixture"
    )
    with pytest.raises(SyntaxError, match=expected) as failure_result:
        javascript_definitions(b"let valid;", ".js")
    assert "/private/node" not in str(failure_result.value)


def test_javascript_parser_success_can_include_a_runtime_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserve parsed definitions if the runtime emits unrelated stderr output."""
    monkeypatch.setattr(shutil, "which", lambda _name: "/test/node")

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess("node", 0, b"valid\n", b"runtime warning\n")

    monkeypatch.setitem(globals(), "_run_javascript_probe", run)
    assert javascript_definitions(b"let valid;", ".js") == {"valid"}


@pytest.fixture
def owned_javascript_processes(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[list[Any], list[Any], list[Any]]]:
    """Track real children/workers and fail on incomplete owned teardown."""
    children: list[Any] = []
    workers: list[Any] = []
    writers: list[Any] = []
    original_process: type[subprocess.Popen[bytes]] = subprocess.Popen
    original_thread = threading.Thread

    def launch(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        child = original_process(*args, **kwargs)
        children.append(child)
        return child

    def worker(*args: Any, **kwargs: Any) -> threading.Thread:
        thread = original_thread(*args, **kwargs)
        workers.append(thread)
        return thread

    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(threading, "Thread", worker)
    try:
        yield children, workers, writers
    finally:
        for writer in writers:
            writer.close()
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
        deadline = time.monotonic() + 5
        for thread in workers:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        assert all(child.poll() is not None for child in children)
        assert all(not thread.is_alive() for thread in workers)


@pytest.mark.parametrize("channel", ["stdout", "stderr"])
def test_javascript_capture_bounds_each_stream(
    owned_javascript_processes: tuple[list[Any], list[Any], list[Any]], channel: str
) -> None:
    """Prove valid stdin/status/channels before each real overflow."""
    program = (
        "import os,sys; assert sys.stdin.buffer.read()==b'trusted source\\n'; "
        "mode=sys.argv[1]; "
        "os.write(2,b'err') if mode!='stderr' else os.write(1,b'out'); "
        "os.write(1,b'O'*33) if mode=='stdout' else "
        "os.write(2,b'E'*33) if mode=='stderr' else os.write(1,b'out'); "
        "raise SystemExit(7)"
    )
    command = [sys.executable, "-I", "-B", "-c", program]
    healthy = _run_javascript_probe(
        command + ["healthy"],
        source=b"trusted source\n",
        env=dict(os.environ),
        timeout=30,
        limit=32,
    )
    assert (healthy.returncode, healthy.stdout, healthy.stderr) == (7, b"out", b"err")
    with pytest.raises(_JavaScriptCaptureError, match="32-byte per-stream limit") as caught:
        _run_javascript_probe(
            command + [channel],
            source=b"trusted source\n",
            env=dict(os.environ),
            timeout=30,
            limit=32,
        )
    assert caught.value.stdout == (b"O" * 32 if channel == "stdout" else b"out")
    assert caught.value.stderr == (b"E" * 32 if channel == "stderr" else b"err")


def test_javascript_capture_times_out_with_large_unconsumed_stdin(
    owned_javascript_processes: tuple[list[Any], list[Any], list[Any]],
) -> None:
    """Prove complete large input before a real no-reader deadline."""
    program = (
        "import os,sys,time; "
        "os.write(1,str(len(sys.stdin.buffer.read())).encode()) "
        "if sys.argv[1]=='read' else time.sleep(30)"
    )
    command = [sys.executable, "-I", "-B", "-c", program]
    source = b"x" * (4 * 1024 * 1024)
    healthy = _run_javascript_probe(
        command + ["read"],
        source=source,
        env=dict(os.environ),
        timeout=30,
    )
    assert (healthy.returncode, healthy.stdout, healthy.stderr) == (0, b"4194304", b"")
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        _run_javascript_probe(
            command + ["ignore"],
            source=source,
            env=dict(os.environ),
            timeout=0.2,
        )
    assert type(caught.value) is subprocess.TimeoutExpired
    assert caught.value.timeout == 0.2


@pytest.mark.parametrize("channel", ["stdout", "stderr"])
def test_javascript_capture_retains_incomplete_prefixes(
    owned_javascript_processes: tuple[list[Any], list[Any], list[Any]],
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
) -> None:
    """Retain actual raw prefixes while an owned writer prevents EOF."""
    _children, _workers, writers = owned_javascript_processes
    original: type[subprocess.Popen[bytes]] = subprocess.Popen
    hold = False

    def launch(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        child = original(*args, **kwargs)
        for name, prefix in [("stdout", b"output-prefix\n"), ("stderr", b"error-prefix\n")]:
            native = getattr(child, name)
            reader_fd, writer_fd = os.pipe()
            reader = os.fdopen(reader_fd, "rb", buffering=kwargs.get("bufsize", -1))
            writer = os.fdopen(writer_fd, "wb", buffering=0)
            writers.append(writer)
            assert type(reader) is type(native)
            native.close()
            setattr(child, name, reader)
            writer.write(prefix)
            if not hold or channel != name:
                writer.close()
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    command = [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.buffer.read()"]
    healthy = _run_javascript_probe(
        command,
        source=b"valid input\n",
        env=dict(os.environ),
        timeout=30,
    )
    assert (healthy.returncode, healthy.stdout, healthy.stderr) == (
        0,
        b"output-prefix\n",
        b"error-prefix\n",
    )
    hold = True
    try:
        with pytest.raises(_JavaScriptCollectionTimeout) as caught:
            _run_javascript_probe(
                command,
                source=b"valid input\n",
                env=dict(os.environ),
                timeout=30,
            )
        assert caught.value.timeout == 2
        assert caught.value.output == b"output-prefix\n"
        assert caught.value.stderr == b"error-prefix\n"
    finally:
        for writer in writers:
            writer.close()


@pytest.mark.parametrize("fault", ["unexpected", "expected", "deadline"])
def test_javascript_capture_preserves_simultaneous_failures(
    owned_javascript_processes: tuple[list[Any], list[Any], list[Any]],
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    """Keep an actual error/deadline and independently incomplete collection."""
    _children, _workers, writers = owned_javascript_processes
    original: type[subprocess.Popen[bytes]] = subprocess.Popen
    active = "healthy"
    cause = (
        RuntimeError("controlled stdout failure")
        if fault == "unexpected"
        else OSError(errno.EIO, "controlled stdout failure")
    )

    class Reader:
        """Inject a reached failure only after a real pipe supplies its prefix."""

        def __init__(self, stream: IO[bytes]) -> None:
            self.stream = stream
            self.observed = False

        def read(self, size: int) -> bytes:
            if self.observed and active in {"unexpected", "expected"}:
                raise cause
            chunk = self.stream.read(size)
            self.observed = bool(chunk)
            return chunk

        def close(self) -> None:
            self.stream.close()

    def launch(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        child = original(*args, **kwargs)
        for name, prefix in [("stdout", b"output-prefix\n"), ("stderr", b"error-prefix\n")]:
            native = getattr(child, name)
            reader_fd, writer_fd = os.pipe()
            reader = os.fdopen(reader_fd, "rb", buffering=kwargs.get("bufsize", -1))
            writer = os.fdopen(writer_fd, "wb", buffering=0)
            writers.append(writer)
            native.close()
            setattr(child, name, Reader(reader) if name == "stdout" else reader)
            writer.write(prefix)
            if active == "healthy" or name == "stdout":
                writer.close()
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    program = (
        "import sys,time; time.sleep(30) if sys.argv[1]=='deadline' else sys.stdin.buffer.read()"
    )
    command = [sys.executable, "-I", "-B", "-c", program]
    healthy = _run_javascript_probe(
        command + ["healthy"],
        source=b"valid input\n",
        env=dict(os.environ),
        timeout=30,
    )
    assert (healthy.returncode, healthy.stdout, healthy.stderr) == (
        0,
        b"output-prefix\n",
        b"error-prefix\n",
    )
    active = fault
    try:
        expected_type = ExceptionGroup if fault == "unexpected" else _JavaScriptCaptureError
        with pytest.raises(expected_type) as caught:
            _run_javascript_probe(
                command + [fault],
                source=b"valid input\n",
                env=dict(os.environ),
                timeout=0.2 if fault == "deadline" else 30,
            )
        group = caught.value if fault == "unexpected" else caught.value.__cause__
        assert isinstance(group, ExceptionGroup)
        collection = next(
            exception
            for exception in group.exceptions
            if isinstance(exception, _JavaScriptCollectionTimeout)
        )
        assert collection.timeout == 2
        assert collection.output == b"output-prefix\n"
        assert collection.stderr == b"error-prefix\n"
        if fault == "unexpected":
            assert any(exception is cause for exception in group.exceptions)
        elif fault == "expected":
            assert any(exception.__cause__ is cause for exception in group.exceptions)
        else:
            execution = next(
                exception
                for exception in group.exceptions
                if type(exception) is subprocess.TimeoutExpired
            )
            assert execution.timeout == 0.2
    finally:
        for writer in writers:
            writer.close()
