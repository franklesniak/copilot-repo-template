"""Authored-source Markdown block facts for the shared support facade."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right

from instruction_contract_support import (
    MARKDOWN_FENCED_CODE_LINE,
    line_body,
    parse_fence_close_from_content,
    parse_fence_open_from_content,
)

MARKDOWN_HTML_BLOCK_ENDS = (
    (
        re.compile(
            r" {0,3}<(?:script|pre|style|textarea)(?=[ \t\v\f>]|$)", re.IGNORECASE | re.ASCII
        ),
        re.compile(r"</(?:script|pre|style|textarea)>", re.IGNORECASE | re.ASCII),
    ),
    (re.compile(r" {0,3}<!--"), re.compile(r"-->")),
    (re.compile(r" {0,3}<\?"), re.compile(r"\?>")),
    (re.compile(r" {0,3}<![A-Z]"), re.compile(r">")),
    # re2c builds these scanners with --case-insensitive, so the keyword matches in any
    # ASCII letter case. With uppercase_cdata, only "<![CDATA[" starts the block.
    (re.compile(r" {0,3}<!\[[Cc][Dd][Aa][Tt][Aa]\["), re.compile(r"\]\]>")),
)


MARKDOWN_HTML_CDATA_CASE_START = re.compile(r" {0,3}<!\[(?!CDATA\[)[Cc][Dd][Aa][Tt][Aa]\[")


MARKDOWN_HTML_TAG_BLOCK_START = re.compile(
    r" {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|"
    r"colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|"
    r"frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|"
    r"noframes|ol|optgroup|option|p|param|section|source|summary|table|tbody|td|tfoot|th|"
    r"thead|title|tr|track|ul)(?=[ \t\v\f>]|/>|$)",
    re.IGNORECASE | re.ASCII,
)


MARKDOWN_HTML_COMPLETE_TAG = re.compile(
    r" {0,3}(?:</[A-Za-z][A-Za-z0-9-]*[ \t\v\f]*>|"
    r"<(?!(?:script|pre|style|textarea)(?=[ \t\v\f>]|$))"
    r"[A-Za-z][A-Za-z0-9-]*(?:[ \t\v\f]+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:[ \t\v\f]*=[ \t\v\f]*(?:[^ \t\v\f\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*[ \t\v\f]*/?>)"
    r"[ \t\f]*",
    re.IGNORECASE | re.ASCII,
)


MARKDOWN_BLANK_HTML_END = re.compile(r"^[ \t]*$")


MARKDOWN_LIST_MARKER = re.compile(r"[-+*]|[0-9]{1,9}[).]")


def markdown_html_block_end(
    content: str, *, paragraph: bool, uppercase_cdata: bool = False
) -> re.Pattern[str] | None:
    """Return the end condition of a raw HTML block that ``content`` starts, or None.

    The starts are those of cmark-gfm 0.29.0.gfm.13. Its type 1 block starts
    at "<script", "<pre", "<style", or "<textarea" and ends at the end tag of
    any of them, a type 4 block starts at "<!" and an uppercase ASCII letter,
    and a type 6 block starts at "<source" but not at "<search". With
    ``uppercase_cdata``, a type 5 block starts only at the CDATA keyword in
    capitals. Callers can inspect both readings when applying a source rule.
    """
    if uppercase_cdata and MARKDOWN_HTML_CDATA_CASE_START.match(content):
        return None
    for start, end in MARKDOWN_HTML_BLOCK_ENDS:
        if start.match(content):
            return end
    if MARKDOWN_HTML_TAG_BLOCK_START.match(content) or (
        not paragraph and MARKDOWN_HTML_COMPLETE_TAG.fullmatch(content)
    ):
        return MARKDOWN_BLANK_HTML_END
    return None


def markdown_thematic_span(line: str) -> tuple[int, int]:
    """Return the offsets where a thematic break can start, in one reverse pass.

    From an offset in the range, the rest of the line holds only one marker
    character and spaces, with three or more markers. The range is empty when
    the line does not end with such a run.
    """
    index = len(line) - 1
    while index >= 0 and line[index] == " ":
        index -= 1
    if index < 0 or line[index] not in "*-_":
        return 0, -1
    marker = line[index]
    count = 0
    third_last = -1
    while index >= 0 and line[index] in (marker, " "):
        if line[index] == marker:
            count += 1
            if count == 3:
                third_last = index
        index -= 1
    return index + 1, third_last


def markdown_container_start(
    line: str, offset: int, thematic: tuple[int, int], *, paragraph: bool
) -> tuple[str, int, bool] | None:
    """Return a block quote or list item that starts at ``offset``.

    The result holds the kind, the content column, and whether a list item is
    empty on this line. ``thematic`` is the result of markdown_thematic_span().
    """
    start = offset
    while start < len(line) and start - offset < 4 and line[start] == " ":
        start += 1
    if start - offset > 3 or start >= len(line):
        return None
    if line[start] == ">":
        end = start + 1
        return "quote", end + (end < len(line) and line[end] == " "), False
    if thematic[0] <= offset <= thematic[1]:
        return None
    marker = MARKDOWN_LIST_MARKER.match(line, start)
    if marker is None:
        return None
    end = marker.end()
    content = end
    while content < len(line) and content - end < 5 and line[content] == " ":
        content += 1
    if content == end and content < len(line):
        return None
    empty = not line[content:].strip(" ") if content - end == 5 else content == len(line)
    # Only an item with text, and an ordered item that starts at 1, interrupts a paragraph.
    if paragraph and (empty or (marker.group()[0].isdigit() and int(marker.group()[:-1]) != 1)):
        return None
    return "list", end + (content - end if not empty and content - end <= 4 else 1), empty


MARKDOWN_FOOTNOTE_DEFINITION_START = re.compile(r" {0,3}\[\^[^\] \t\r\n\x00]+\]:[ \t]*")


def markdown_blank_line_footnote_end(
    line: str,
    spaces: int,
    matched: int,
    end: int,
    column_starts: list[int],
    footnote_indexes: list[int],
) -> int:
    """Return the number of open containers that a blank line continues.

    The containers from ``matched`` up to ``end`` hold no block quote, and
    the rest of ``line`` holds ``spaces`` columns of spaces. A list item takes
    its columns, or all columns that are left. cmark-gfm 0.29 continues a
    footnote definition only at four or more columns, or at an empty line
    (``parse_footnote_definition_block_prefix()`` in ``src/blocks.c``). So
    the first footnote definition with fewer columns left ends the containers.
    ``column_starts`` holds the column where each container starts, and
    ``footnote_indexes`` holds the index of each footnote definition, both in
    ascending order. Two binary searches find that definition.
    """
    if not line or not footnote_indexes:
        return end
    # A footnote definition from this index on starts with fewer than four columns left.
    first = bisect_right(column_starts, column_starts[matched] + spaces - 4)
    position = bisect_left(footnote_indexes, max(first, matched))
    if position < len(footnote_indexes) and footnote_indexes[position] < end:
        return footnote_indexes[position]
    return end


MARKDOWN_TABLE_DELIMITER_ROW = re.compile(
    r"\|?[ \t\v\f]*:?-+:?[ \t\v\f]*(?:\|[ \t\v\f]*:?-+:?[ \t\v\f]*)*(?:\|[ \t\v\f]*)?"
)


def markdown_table_row_cells(row: str) -> int:
    """Return the number of cells that cmark-gfm 0.29 reads in a table row.

    ``row_from_string()`` in ``extensions/table.c`` reads ``row`` from its
    start: an optional "|" and the spaces, tabs, vertical tabs, and form feeds
    after it, then cells. A cell ends at a "|" that no backslash precedes, and
    that "|" takes the same white space after it. A row of only "|" holds no
    cell. One pass reads the row.
    """
    index = 0
    if row.startswith("|"):
        index = 1
        while index < len(row) and row[index] in " \t\v\f":
            index += 1
    cells = 0
    while index < len(row):
        pipe = row.find("|", index)
        while pipe > 0 and row[pipe - 1] == "\\":
            pipe = row.find("|", pipe + 1)
        cells += 1
        if pipe < 0:
            break
        index = pipe + 1
        while index < len(row) and row[index] in " \t\v\f":
            index += 1
    return cells


def markdown_table_start(header: str, line: str) -> bool | None:
    """Return whether ``line`` starts a table after the paragraph line ``header``.

    cmark-gfm 0.29 tries a table at a line that continues a paragraph in
    every open container, with fewer than four columns of indentation, when no
    other block starts there (``try_opening_table_header()`` in
    ``extensions/table.c``). The result is None when ``line`` is no delimiter
    row: the paragraph continues and can try a later line. It is False when
    the last paragraph line ``header`` has another cell count: cmark-gfm then
    tries no later line of the paragraph (``CMARK_NODE__TABLE_VISITED``). It
    is True when a table starts. cmark-gfm reads ``header`` from its first
    character that is not a space or a tab, except on a lazy line, where it
    keeps the spaces after the open containers; the caller gives that text.
    """
    row = line.lstrip(" \t")
    if MARKDOWN_TABLE_DELIMITER_ROW.fullmatch(row) is None:
        return None
    return markdown_table_row_cells(header) == markdown_table_row_cells(row)


MARKDOWN_INDENTED_CODE_LINE = "indented-code"


MARKDOWN_HTML_BLOCK_LINE = "html-block"


MARKDOWN_PARAGRAPH_START_LINE = "paragraph-start"


MARKDOWN_PARAGRAPH_LINE = "paragraph"


MARKDOWN_INDENTED_PARAGRAPH_LINE = "indented-paragraph"


MARKDOWN_TABLE_LINE = "table"


MARKDOWN_OTHER_LINE = "other"


MARKDOWN_TASK_ITEM_BOX = re.compile(r"\[[ xX]\] +")


MARKDOWN_DEFINITION_LINE = re.compile(
    r" {0,3}\[(?P<label>(?:[^\[\]\\]|\\.)+)\]: *"
    r"(?P<destination><[^<>\n]*>|[^ <][^ ]*)?"
    r"(?: +(?P<title>\"[^\"]*\"|'[^']*'|\([^()]*\)))? *"
)


MARKDOWN_DEFINITION_TITLE = re.compile(r" *(?:\"[^\"]*\"|'[^']*'|\([^()]*\)) *")


MARKDOWN_DEFINITION_DESTINATION = re.compile(
    r" *(?:<[^<>\n]*>|[^ <][^ ]*)(?P<title> +(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))? *"
)


def markdown_definition_state(text: str, state: str, *, lazy: bool) -> str:
    """Return the state after a line of a paragraph that holds only definitions, or "" for text.

    ``state`` is "destination" after a label without a destination, "title"
    after a destination without a title, and "done" after a title, or ""
    before the first line. A label on a lazy line after spaces is text,
    because cmark-gfm 0.29 keeps those spaces in the paragraph. The state is
    an approximation for ``markdown_block_line_kinds(..., github_items=True)``:
    a title or a label that continues on the next line ends it.
    """
    if state == "destination":
        destination = MARKDOWN_DEFINITION_DESTINATION.fullmatch(text)
        if destination is not None:
            return "done" if destination.group("title") else "title"
    if state == "title" and MARKDOWN_DEFINITION_TITLE.fullmatch(text):
        return "done"
    definition = None if lazy and text.startswith(" ") else MARKDOWN_DEFINITION_LINE.fullmatch(text)
    if definition is None or not definition.group("label").strip(" "):
        return ""
    if definition.group("destination") is None:
        return "destination"
    return "done" if definition.group("title") else "title"


def markdown_block_line_kinds(
    lines: list[str],
    *,
    footnotes: bool = False,
    fence_infos: dict[int, str] | None = None,
    fence_closes: set[int] | None = None,
    fence_containers: dict[int, str] | None = None,
    tables: bool = False,
    table_starts: set[int] | None = None,
    uppercase_cdata: bool = False,
    cdata_starts: set[int] | None = None,
    html_blocks: list[list[tuple[int, str]]] | None = None,
    github_items: bool = False,
    github_item_lines: set[int] | None = None,
) -> list[str]:
    """Return the block kind of each line, with the CommonMark container and HTML blocks.

    Each kind is one of the ``MARKDOWN_*_LINE`` names: a line of a fenced code
    block (also its fence lines), of an indented code block, or of a raw HTML
    block; the first line of a paragraph; a line that continues a paragraph,
    also lazily, with at most three spaces or with four or more spaces after
    the open containers; or another line, such as a blank line, a heading, or
    a thematic break. Each container that a line continues takes at least one
    character of the line, except where only spaces are left. There, one
    binary search finds the next block quote, so a blank line costs O(log n)
    for n open containers.

    A list item whose marker line holds no text continues at a blank line
    only while the line's spaces reach the item's content column, as in
    cmark-gfm (``parse_node_item_prefix()``). The columns of the item and of
    the list items around it, after the innermost block quote, are summed
    once, when the item opens. The item ends at any other blank line, and it
    holds no text until a line that is not blank.

    With ``github_items``, the model also follows two rules of cmark-gfm 0.29
    that leave a list item with no block, as the GitHub parse of
    ``check-prohibited-placeholders.py`` and the link block scanner of the
    contract core do. First, the tasklist extension takes a box, "[ ]", "[x]",
    or "[X]" with a space or a tab after it, when the line holds only spaces
    before the marker of the item that opens there (``open_tasklist_item()``
    in ``extensions/tasklist.c``). When only spaces follow the box, no
    paragraph opens, and the item ends at a blank line as an item whose marker
    line holds no text, with the content column at the box. Text after the box
    is paragraph text, also a fence or a tag, because no other block starts
    after the box. Second, cmark-gfm removes a paragraph of only link reference
    definitions when a blank line ends it (``finalize()`` in
    ``src/blocks.c``). When that paragraph is the first block of a list item,
    the item then holds no block and ends at a later blank line as an item
    whose marker line holds no text. The model reads a paragraph of only
    definitions with a line grammar (``markdown_definition_state()``): a
    title or a label that continues on a later line makes the paragraph text,
    so the item stays open as in the reading without the rules. A caller
    reads this reading in addition to the reading without the rules, in the
    direction that fails closed. Without ``github_items``, the model reads the
    box as text, as CommonMark readers do, and keeps an item of definitions
    open, as markdown-it does. ``github_item_lines``, when given, receives the
    index of each line where a rule applies or can apply: a marker line with a
    box and no text or text that starts with "[", and the blank line that ends
    such a first paragraph. Without such a line, the two readings give the same
    result.

    With ``footnotes``, a footnote definition (``[^label]:``) is a container too,
    as cmark-gfm reads it with its footnote option: it can interrupt a
    paragraph, its text starts after the label, and a later line continues it
    with four or more spaces after the enclosing containers. An empty line
    also continues it, but another blank line with fewer columns ends it, such
    as a line of one to three spaces or a bare ``>`` line in a block quote
    (``markdown_blank_line_footnote_end()``). Without ``footnotes``, the
    result does not change.

    ``fence_infos``, when given, receives the index and the info string of each
    line that opens a fenced code block, so a caller can tell a fence that
    ends and a fence that opens on the next line apart. ``fence_closes``, when
    given, receives the index of each line that closes a fenced code block
    with a closing fence. A fence without such a line ends with its container
    or at the end of the text. ``fence_containers``, when given, maps each opener
    to its innermost container: list, quote, footnote, or document.

    With ``tables``, a GitHub Flavored Markdown table is a block of its own,
    as cmark-gfm 0.29 reads it (``extensions/table.c``). A delimiter row that
    ``markdown_table_start()`` accepts after a paragraph line in the same
    containers turns that line into the header row, and the delimiter row and
    each later row get ``MARKDOWN_TABLE_LINE``. A table is not a paragraph:
    any block can start after it, such as a type 7 HTML block, indented code,
    a thematic break, or any list item, a line that does not continue its
    containers is not lazy text, and a blank line ends it. Every other line
    in the same containers that holds a cell is a row, also a "===" line; a
    line of only "|" starts a paragraph. Without ``tables``, a
    table stays paragraph text, as a reader without the table extension reads
    it. ``table_starts``, when given, receives the index of each line where a
    table starts, or would start without ``tables``. Without such a line, the
    two readings give the same result.

    A raw HTML block starts as in cmark-gfm 0.29, which renders GitHub pages,
    also at the CDATA keyword in any letter case, such as ``<![cdata[``. With
    ``uppercase_cdata``, such a block starts only at ``<![CDATA[``, and the
    other line is paragraph text.
    ``cdata_starts``, when given, receives the index of each line where a
    block starts at the keyword in another letter case. Without such a line,
    the two readings give the same result.

    A line that does not continue every open container can start a type 7
    HTML block, as in cmark-gfm 0.29, also when the container that it does
    not continue holds an open paragraph.

    ``html_blocks``, when given, receives one list for each raw HTML block
    outside a footnote definition, with the index of each line of the block
    and the text of that line after the open containers, which cmark-gfm
    passes to the page as raw HTML. A caller can then read the raw HTML that
    stays open after the block ends. cmark-gfm renders a footnote definition
    at the end of the page, or not at all when no reference uses it, so the
    list leaves out a block in a footnote definition.
    """

    def html_rules(content: str, *, paragraph: bool) -> re.Pattern[str] | None:
        return markdown_html_block_end(
            content, paragraph=paragraph, uppercase_cdata=uppercase_cdata
        )

    kinds: list[str] = []
    containers: list[tuple[str, int]] = []
    # The index of each block quote in ``containers``, in ascending order.
    quote_indexes: list[int] = []
    # The index of each footnote definition in ``containers``, and the column
    # where each container starts, for markdown_blank_line_footnote_end().
    footnote_indexes: list[int] = []
    column_starts: list[int] = []
    fence: tuple[str, int] | None = None
    html_end: re.Pattern[str] | None = None
    # The lines of the open raw HTML block in ``html_blocks``, or None.
    html_block: list[tuple[int, str]] | None = None
    paragraph = False
    # Whether a table is the open block of the innermost container, whether the
    # open paragraph tried a table already, and the text of its last line.
    table = False
    table_tried = False
    header = ""
    empty_item: int | None = None
    # The columns that a line of spaces needs after the innermost block quote
    # to continue the item without text.
    empty_item_columns = 0
    # The list item whose first block is the open paragraph, when that paragraph
    # can hold only definitions, and the state of its last definition
    # (``github_items``, markdown_definition_state()).
    definition_item: int | None = None
    definition_state = ""
    for raw_line in lines:
        line = line_body(raw_line).expandtabs(4)
        thematic = markdown_thematic_span(line)
        # The rest of the line from an offset holds only spaces at or past this end.
        text_end = len(line.rstrip(" "))
        offset = 0
        matched = 0
        while matched < len(containers):
            if offset >= text_end:
                # Spaces continue each list item up to the next block quote and end
                # that quote. A footnote definition needs four columns or an empty
                # line. Only the blank state of the rest matters below.
                following = bisect_left(quote_indexes, matched)
                matched = markdown_blank_line_footnote_end(
                    line,
                    len(line) - offset,
                    matched,
                    quote_indexes[following] if following < len(quote_indexes) else len(containers),
                    column_starts,
                    footnote_indexes,
                )
                break
            kind, width = containers[matched]
            start = offset
            limit = offset + (4 if kind == "quote" else width)
            while start < len(line) and start < limit and line[start] == " ":
                start += 1
            if kind == "quote":
                if start - offset > 3 or start == len(line) or line[start] != ">":
                    break
                offset = start + 1
                offset += offset < len(line) and line[offset] == " "
            elif start == len(line):
                offset = start
            elif start - offset >= width:
                offset += width
            else:
                break
            matched += 1
        rest = line[offset:]
        blank = not rest.strip(" ")
        # The list item that holds no block yet at the start of this line.
        item_without_block = empty_item
        if not blank:
            empty_item = None
        elif empty_item is not None and (
            matched <= empty_item or len(line) - offset < empty_item_columns
        ):
            # A list item can begin with at most one blank line. In cmark-gfm,
            # only spaces that reach the content column continue it, and it
            # stays without text.
            matched = min(matched, empty_item)
            empty_item = None
        full = matched == len(containers)
        # A table continues only at a line with text in all its containers.
        in_table = table and full and not blank
        table = False
        if fence is not None:
            if full:
                kinds.append(MARKDOWN_FENCED_CODE_LINE)
                if parse_fence_close_from_content(
                    rest,
                    fence_character=fence[0],
                    minimum_length=fence[1],
                    allow_arbitrary_indent=False,
                ):
                    fence = None
                    if fence_closes is not None:
                        fence_closes.add(len(kinds) - 1)
                continue
            fence = None
        if html_end is not None:
            if full and not (html_end is MARKDOWN_BLANK_HTML_END and blank):
                if html_block is not None:
                    html_block.append((len(kinds), rest))
                kinds.append(MARKDOWN_HTML_BLOCK_LINE)
                if html_end is not MARKDOWN_BLANK_HTML_END and html_end.search(rest):
                    html_end = None
                continue
            html_end = None
        if (
            paragraph
            and not blank
            and not (
                markdown_container_start(line, offset, thematic, paragraph=full) is not None
                or (footnotes and MARKDOWN_FOOTNOTE_DEFINITION_START.match(line, offset))
                or re.match(r" {0,3}#{1,6}(?:[ \t]|$)", rest)
                or (full and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", rest))
                or re.fullmatch(r" {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})", rest)
                or parse_fence_open_from_content(rest, allow_arbitrary_indent=False) is not None
                or html_rules(rest, paragraph=full) is not None
            )
        ):
            # Paragraph text continues, also lazily without its container markers.
            # Each block start above allows at most three spaces of indentation.
            indented = len(rest) - len(rest.lstrip(" ")) >= 4
            if (tables or table_starts is not None) and full and not indented and not table_tried:
                starts_table = markdown_table_start(header, rest)
                table_tried = starts_table is not None
                if starts_table and table_starts is not None:
                    table_starts.add(len(kinds))
                if starts_table and tables:
                    kinds.append(MARKDOWN_TABLE_LINE)
                    table = True
                    paragraph = False
                    # cmark-gfm makes the table before it reads the definitions.
                    definition_item = None
                    continue
            # cmark-gfm keeps the spaces of a lazy line in the paragraph text.
            header = rest.lstrip(" ") if full else rest
            if definition_item is not None:
                definition_state = markdown_definition_state(
                    header, definition_state, lazy=not full
                )
                if not definition_state:
                    definition_item = None
            kinds.append(MARKDOWN_INDENTED_PARAGRAPH_LINE if indented else MARKDOWN_PARAGRAPH_LINE)
            continue
        paragraph_underline = (
            paragraph and full and bool(re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", rest))
        )
        del containers[matched:]
        del quote_indexes[bisect_left(quote_indexes, matched) :]
        del footnote_indexes[bisect_left(footnote_indexes, matched) :]
        del column_starts[matched:]
        if (
            blank
            and paragraph
            and definition_item is not None
            and definition_state != "destination"
            and definition_item < len(containers)
        ):
            # cmark-gfm removes the paragraph of only definitions at this line,
            # so the item holds no block again, and a later blank line ends it
            # as an item whose marker line holds no text.
            if github_item_lines is not None:
                github_item_lines.add(len(kinds))
            if github_items:
                after_quote = quote_indexes[-1] + 1 if quote_indexes else 0
                empty_item = definition_item
                empty_item_columns = sum(
                    width for _kind, width in containers[after_quote : definition_item + 1]
                )
        paragraph = False
        definition_item = None
        if blank or paragraph_underline:
            kinds.append(MARKDOWN_OTHER_LINE)
            continue
        # The text after a task list box, or the end of the line when no text follows,
        # and the first column of the line that is not a space, found once, so a line
        # of many containers costs no scan for each container.
        task_text: int | None = None
        line_text_start = len(line) - len(line.lstrip(" "))
        while True:
            started = markdown_container_start(line, offset, thematic, paragraph=False)
            label = (
                MARKDOWN_FOOTNOTE_DEFINITION_START.match(line, offset)
                if footnotes and started is None
                else None
            )
            if started is not None or label is not None:
                column_starts.append(column_starts[-1] + containers[-1][1] if containers else 0)
            if label is not None:
                # The text of a footnote definition continues four columns after
                # the enclosing containers, whatever the indentation of the label.
                footnote_indexes.append(len(containers))
                containers.append(("footnote", 4))
                offset = label.end()
                continue
            if started is None:
                break
            kind, end, empty = started
            if empty:
                empty_item = len(containers)
            elif kind == "list" and offset <= line_text_start:
                # Only spaces come before the marker, so the tasklist extension
                # of cmark-gfm 0.29 can take a box at the content of the item.
                box = MARKDOWN_TASK_ITEM_BOX.match(line, end)
                if (
                    box is not None
                    and github_item_lines is not None
                    and (box.end() == len(line) or line[box.end()] in "[|")
                ):
                    github_item_lines.add(len(kinds))
                if box is not None and github_items:
                    # No paragraph opens after a box with no text, so the item
                    # holds no block. Text after the box is paragraph text.
                    task_text = box.end()
                    if task_text == len(line):
                        empty_item = len(containers)
            if kind == "quote":
                quote_indexes.append(len(containers))
            containers.append((kind, end - offset))
            offset = end
        if empty_item is not None:
            # Each summed container took at least one character of this line.
            after_quote = quote_indexes[-1] + 1 if quote_indexes else 0
            empty_item_columns = sum(width for _kind, width in containers[after_quote:])
        # The paragraph is the first block of the innermost list item when the
        # item opens at this line or holds no block yet.
        first_block_item = (
            len(containers) - 1
            if containers
            and containers[-1][0] == "list"
            and (len(containers) > matched or item_without_block == len(containers) - 1)
            else None
        )
        rest = line[offset:]
        if task_text is not None:
            # cmark-gfm starts no other block after the box.
            rest = line[task_text:]
            paragraph = bool(rest)
            if paragraph:
                header = rest
                table_tried = False
                definition_state = markdown_definition_state(rest, "", lazy=False)
                if definition_state:
                    definition_item = first_block_item
            kinds.append(MARKDOWN_PARAGRAPH_START_LINE if paragraph else MARKDOWN_OTHER_LINE)
            continue
        if not rest.strip(" "):
            kinds.append(MARKDOWN_OTHER_LINE)
            continue
        if len(rest) - len(rest.lstrip(" ")) >= 4:
            # An indented code line: no fence, HTML block, or paragraph opens here.
            kinds.append(MARKDOWN_INDENTED_CODE_LINE)
            continue
        opened = parse_fence_open_from_content(rest, allow_arbitrary_indent=False)
        if opened is not None:
            fence = (opened[0], opened[1])
            if fence_infos is not None:
                fence_infos[len(kinds)] = opened[2]
            if fence_containers is not None:
                fence_containers[len(kinds)] = containers[-1][0] if containers else "document"
            kinds.append(MARKDOWN_FENCED_CODE_LINE)
            continue
        html_end = html_rules(rest, paragraph=False)
        if html_end is not None:
            if cdata_starts is not None and MARKDOWN_HTML_CDATA_CASE_START.match(rest):
                cdata_starts.add(len(kinds))
            html_block = None
            if html_blocks is not None and not footnote_indexes:
                html_block = [(len(kinds), rest)]
                html_blocks.append(html_block)
            kinds.append(MARKDOWN_HTML_BLOCK_LINE)
            if html_end is not MARKDOWN_BLANK_HTML_END and html_end.search(rest):
                html_end = None
            continue
        paragraph = not (
            re.match(r" {0,3}#{1,6}(?:[ \t]|$)", rest)
            or re.fullmatch(r" {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})", rest)
        )
        if (
            paragraph
            and in_table
            and len(containers) == matched
            and markdown_table_row_cells(rest.lstrip(" ")) > 0
        ):
            # No block starts at this line of the table, and it holds a cell, so
            # it is a row. A line of only "|" holds no cell and starts a paragraph.
            kinds.append(MARKDOWN_TABLE_LINE)
            table = True
            paragraph = False
            continue
        if paragraph:
            header = rest.lstrip(" ")
            table_tried = False
            definition_state = markdown_definition_state(header, "", lazy=False)
            if definition_state:
                definition_item = first_block_item
        kinds.append(MARKDOWN_PARAGRAPH_START_LINE if paragraph else MARKDOWN_OTHER_LINE)
    return kinds


MARKDOWN_FRONT_MATTER_OPEN = re.compile(r"---[ \t]*")


MARKDOWN_FRONT_MATTER_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")


def markdown_front_matter_ends(lines: list[str]) -> tuple[int, ...]:
    """Return each number of leading lines that a YAML front matter block can hold.

    GitHub shows a leading YAML front matter block as a table and renders the
    text after it as its own document, but it does not document where the
    block ends. Jekyll ends the block at the first later "---" or "..." line.
    ``policy_front_matter_rows()`` in the contract core ends it at the first
    later "---" line, or at the first "..." line when no "---" line follows.
    The result holds both ends once, in ascending order. It is empty when the
    first line opens no block or when no later line closes it. A "..." line
    after the first closing "---" line is not an end, so a lone "..." line in a
    later code example adds no reading. One pass reads the lines.
    """
    if not lines or MARKDOWN_FRONT_MATTER_OPEN.fullmatch(line_body(lines[0])) is None:
        return ()
    first_end = 0
    for row in range(1, len(lines)):
        closing = line_body(lines[row])
        if MARKDOWN_FRONT_MATTER_CLOSE.fullmatch(closing) is None:
            continue
        first_end = first_end or row + 1
        if closing.startswith("-"):
            return tuple(sorted({first_end, row + 1}))
    return (first_end,) if first_end else ()
