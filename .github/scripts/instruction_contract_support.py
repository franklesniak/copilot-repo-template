"""Bounded repository I/O and Markdown primitives shared by instruction checking."""

from __future__ import annotations

import importlib
import inspect
import json
import os
import re
import shlex
import subprocess
import sys
from bisect import bisect_left
from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from heapq import merge
from operator import itemgetter
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal, cast

import yaml  # type: ignore[import-untyped]

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

REMOVAL_DECISION = "REMOVE-LOCAL"


def _dependency_install_command(requirement: str) -> str:
    """Render recovery text for the invoking Python and named shell; do not run it."""
    arguments = ["-m", "pip", "install", "--upgrade", requirement]

    def quote_powershell(part: str) -> str:
        """Preserve printable ASCII or construct exact UTF-16 units in one line."""
        pieces: list[str] = []
        needs_expression = False
        for character in part:
            if not character.isascii() or not character.isprintable():
                needs_expression = True
                units = character.encode("utf-16-le", errors="surrogatepass")
                for offset in range(0, len(units), 2):
                    value = int.from_bytes(units[offset : offset + 2], "little")
                    pieces.append(f"' + [char]{value} + '")
            else:
                pieces.append("''" if character == "'" else character)
        token = "'" + "".join(pieces) + "'"
        return f"({token})" if needs_expression else token

    if not sys.executable:
        if sys.platform == "win32":
            shell = "PowerShell"
            suffix = " ".join(quote_powershell(part) for part in arguments)
        else:
            shell = "POSIX shell"
            suffix = shlex.join(arguments)
        return (
            f"this environment's Python. Python did not report its executable path "
            f"(sys.executable is unavailable). Select its verified absolute Python path. "
            f"Use that path to relaunch validation and obtain a complete shell command. "
            f"Alternatively, pass these {shell} arguments to it: {suffix}"
        )
    if sys.platform == "win32":
        executable = quote_powershell(sys.executable)
        if any(character in "*?[]`" for character in sys.executable):
            native_arguments = quote_powershell(subprocess.list2cmdline(arguments))
            return (
                (
                    "PowerShell (FullLanguage): & { param($process) try { "
                    "$process.WaitForExit(); $global:LASTEXITCODE = $process.ExitCode; "
                    "if ($process.ExitCode -ne 0) { throw 'Python dependency installation failed.' } "
                    "} finally { $process.Dispose() } } "
                    "([System.Diagnostics.Process]::Start([System.Diagnostics.ProcessStartInfo]@{"
                )
                + f"FileName={executable}; Arguments={native_arguments}; UseShellExecute=$false}}))"
            )
        return "PowerShell: & " + " ".join(
            [executable, *(quote_powershell(part) for part in arguments)]
        )
    if any(not character.isascii() or not character.isprintable() for character in sys.executable):
        encoded = "".join(f"\\0{byte:03o}" for byte in os.fsencode(sys.executable))
        # The sentinel preserves trailing newlines; subshell positionals do not alter the caller.
        return (
            f"POSIX shell: ( set -- \"$(printf '%b_' '{encoded}')\"; "
            f'"${{1%_}}" {shlex.join(arguments)} )'
        )
    return "POSIX shell: " + shlex.join([sys.executable, *arguments])


MARKDOWN_FENCE_CONTEXT = "markdown"


EMBEDDED_MARKDOWN_FENCE_CONTEXT = "embedded-markdown"


LIST_MARKER = r"(?:[-+*]|[0-9]{1,9}[.)])"
LIST_MARKER_RE = re.compile(
    rf"^(?P<indent> {{0,3}})(?P<marker>{LIST_MARKER})(?P<spaces> {{1,4}})(?P<rest>.*)$"
)


EMBEDDED_LIST_MARKER_RE = re.compile(
    rf"^(?P<indent> *)(?P<marker>{LIST_MARKER})(?P<spaces> {{1,4}})(?P<rest>.*)$"
)
FENCE_CONTAINER_QUOTE = re.compile(r" {0,3}> ?")
FENCE_CONTAINER_FOOTNOTE = re.compile(r" {0,3}\[\^[^\] \t\r\n]+\]: *")
FENCE_CONTAINER_LIST = re.compile(rf" {{0,3}}{LIST_MARKER}(?= |$)")
FENCE_ATX = re.compile(r" {0,3}#{1,6}(?: |$)")
FENCE_SETEXT = re.compile(r" {0,3}(?:=+|-+) *")
FenceContainer = tuple[Literal["quote", "list", "footnote"], int]
FENCE_BLOCK_HTML = re.compile(
    r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|"
    r"dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|"
    r"h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|"
    r"optgroup|option|p|param|section|source|summary|table|tbody|td|tfoot|th|thead|title|tr|"
    r"track|ul)(?=[ \v\f>]|/>|$)",
    re.IGNORECASE | re.ASCII,
)
FENCE_LITERAL_HTML = re.compile(
    r"<(?:pre|script|style|textarea)(?=[ \v\f>]|$)", re.IGNORECASE | re.ASCII
)
FENCE_HTML_CLOSE = re.compile(r"</(?:pre|script|style|textarea)>", re.IGNORECASE | re.ASCII)
FENCE_HTML_BLANK = re.compile(r"^ *$")
FENCE_HTML_TAG = re.compile(
    r"(?:</[A-Za-z][A-Za-z0-9-]*[ \v\f]*>|"
    r"<[A-Za-z][A-Za-z0-9-]*(?:[ \v\f]+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:[ \v\f]*=[ \v\f]*(?:[^ \v\f\"'=<>\x60]+|'[^']*'|\"[^\"]*\"))?)*[ \v\f]*/?>)"
    r"[ \f]*"
)
FENCE_HTML_TYPES = (
    ("<!--", re.compile("-->")),
    ("<?", re.compile(r"\?>")),
    ("<![cdata[", re.compile(r"\]\]>")),
)


CLAUDE_ECMASCRIPT_SPACE = (
    r"\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
CLAUDE_FRONTMATTER_OPEN = re.compile(rf"^---[{CLAUDE_ECMASCRIPT_SPACE}]*")
CLAUDE_FRONTMATTER_SPACE = re.compile(rf"[{CLAUDE_ECMASCRIPT_SPACE}]*")


class TemplateSyncMaterializationError(Exception):
    """Raised when shared template-sync planning cannot continue safely."""


class RepositoryPathError(TemplateSyncMaterializationError):
    """Raised when a repository path is unsafe or malformed."""


RENDERED_PHRASE_EXTENSIONS = ("table", "autolink", "tagfilter", "strikethrough", "tasklist")


class RenderedPhrasePrerequisiteError(TemplateSyncMaterializationError):
    """Report a failed prerequisite before rendered phrase evaluation."""

    def __init__(self, prerequisite: str, cause: str) -> None:
        """Include the selected mode, prerequisite, and cause in the validation error."""
        super().__init__(f"Required phrase mode 'rendered', prerequisite {prerequisite}: {cause}")


@dataclass(frozen=True)
class RenderedPhraseRuntime:
    """Verified parser handles for an explicitly enabled validation run."""

    cmark: ModuleType
    native: ModuleType
    html5lib: ModuleType
    options: int


class RenderedPhraseEvidenceError(TemplateSyncMaterializationError):
    """Report inconsistent or excessive evidence from an enabled render."""

    def __init__(self, cause: str) -> None:
        """Identify the mode and describe the bounded failure."""
        super().__init__(f"Required phrase mode 'rendered', native evidence: {cause}")


@dataclass(frozen=True, slots=True)
class RenderedNativeNode:
    """An owned snapshot of one node, ordered by its native preorder index."""

    kind: str
    parent: int | None
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    content: bytes | None = None
    literal: bytes | None = None
    url: bytes | None = None
    title: bytes | None = None
    heading_level: int = 0
    tight_list: bool | None = None
    footnote_target: int | None = None
    next_sibling: int | None = None


class RenderedNativeTreeAccess:
    """Bind the required C accessors from the verified, loaded extension."""

    def __init__(self, runtime: RenderedPhraseRuntime) -> None:
        """Verify the symbols before the caller allocates a native document."""
        try:
            import ctypes
        except ImportError as error:
            raise RenderedPhrasePrerequisiteError(
                "native tree ABI", "ctypes is unavailable"
            ) from error

        origin = getattr(runtime.native.__spec__, "origin", None)
        if not isinstance(origin, str) or not Path(origin).is_absolute():
            raise RenderedPhrasePrerequisiteError(
                "native tree ABI", "loaded extension path is unavailable"
            )
        try:
            library = ctypes.CDLL(origin)
        except OSError as error:
            raise RenderedPhrasePrerequisiteError(
                "native tree ABI", "extension symbols could not be loaded"
            ) from error

        pointer = ctypes.c_void_p
        integer = ctypes.c_int
        string = ctypes.c_char_p

        def bind(name: str, result: Any, arguments: tuple[Any, ...] = (pointer,)) -> Any:
            try:
                accessor = getattr(library, name)
            except AttributeError as error:
                raise RenderedPhrasePrerequisiteError(
                    "native tree ABI", f"missing symbol {name}"
                ) from error
            accessor.argtypes = list(arguments)
            accessor.restype = result
            return accessor

        if bind("cmark_version_string", string, ())() != b"0.29.0.gfm.13":
            raise RenderedPhrasePrerequisiteError(
                "native tree ABI", "unexpected accessor library version"
            )
        self.type = bind("cmark_node_get_type", integer)
        self.type_name = bind("cmark_node_get_type_string", string)
        self.first_child = bind("cmark_node_first_child", pointer)
        self.next_sibling = bind("cmark_node_next", pointer)
        self.start_line = bind("cmark_node_get_start_line", integer)
        self.start_column = bind("cmark_node_get_start_column", integer)
        self.end_line = bind("cmark_node_get_end_line", integer)
        self.end_column = bind("cmark_node_get_end_column", integer)
        self.content = bind("cmark_node_get_string_content", string)
        self.literal = bind("cmark_node_get_literal", string)
        self.url = bind("cmark_node_get_url", string)
        self.title = bind("cmark_node_get_title", string)
        self.heading_level = bind("cmark_node_get_heading_level", integer)
        self.tight_list = bind("cmark_node_get_list_tight", integer)
        self.footnote_definition = bind("cmark_node_parent_footnote_def", pointer)
        self.free = bind("cmark_node_free", None)
        self.new_node = bind("cmark_node_new", pointer, (integer,))
        self.set_literal = bind("cmark_node_set_literal", integer, (pointer, string))
        self.prepend_child = bind("cmark_node_prepend_child", integer, (pointer, pointer))
        self.append_child = bind("cmark_node_append_child", integer, (pointer, pointer))
        self.insert_before = bind("cmark_node_insert_before", integer, (pointer, pointer))
        self.insert_after = bind("cmark_node_insert_after", integer, (pointer, pointer))

        class CmarkAllocator(ctypes.Structure):
            _fields_ = [
                ("calloc", pointer),
                ("realloc", pointer),
                ("free", ctypes.CFUNCTYPE(None, pointer)),
            ]

        allocator = bind("cmark_get_default_mem_allocator", ctypes.POINTER(CmarkAllocator), ())()
        if not allocator or not allocator.contents.free:
            raise RenderedPhrasePrerequisiteError(
                "native tree ABI", "native renderer allocator is unavailable"
            )

        def free_html(address: int) -> None:
            allocator.contents.free(address)

        self.free_html = free_html


@dataclass(slots=True)
class RenderedNativeTree:
    """Copied evidence and private native handles for one open render."""

    nodes: tuple[RenderedNativeNode, ...]
    _parser: Any
    _root: Any
    _addresses: tuple[int, ...]
    _source: bytes | None
    _runtime: RenderedPhraseRuntime
    _access: RenderedNativeTreeAccess
    _rendered: bool = False

    @property
    def source_bytes(self) -> bytes:
        """Return the immutable source used by this live native tree."""
        if self._source is None:
            raise RenderedPhraseEvidenceError("the native tree is closed")
        return self._source

    def authored_html(self, index: int) -> bytes:
        """Read the complete authored HTML payload from this live native node."""
        if (
            self._source is None
            or not 0 <= index < len(self.nodes)
            or self.nodes[index].kind not in {"html_inline", "html_block"}
        ):
            raise RenderedPhraseEvidenceError("the native HTML node is unavailable")
        literal = self._access.literal(self._addresses[index])
        if literal is None:
            raise RenderedPhraseEvidenceError("the native HTML payload is unavailable")
        return cast("bytes", literal)

    def __copy__(self) -> RenderedNativeTree:
        """Do not duplicate native ownership."""
        raise TypeError("An open native render tree cannot be copied.")

    def __deepcopy__(self, _memo: dict[int, Any]) -> RenderedNativeTree:
        """Do not duplicate native ownership."""
        raise TypeError("An open native render tree cannot be copied.")


def snapshot_rendered_native_tree(
    access: RenderedNativeTreeAccess,
    root: int,
    *,
    maximum_nodes: int,
    maximum_evidence_bytes: int,
) -> tuple[tuple[RenderedNativeNode, ...], tuple[int, ...]]:
    """Copy typed native evidence within node and byte budgets."""
    stack: list[tuple[int, int | None, int | None]] = [(root, None, None)]
    indices: dict[int, int] = {}
    nodes: list[RenderedNativeNode] = []
    footnotes: list[tuple[int, int]] = []
    evidence_bytes = 0
    while stack:
        address, parent, previous_sibling = stack.pop()
        index = len(nodes)
        if index >= maximum_nodes:
            raise RenderedPhraseEvidenceError("the native tree exceeds its node limit")
        if address in indices:
            raise RenderedPhraseEvidenceError("a native node occurs more than once in the tree")
        indices[address] = index
        native_type = access.type(address)
        # The pinned ABI uses these public enum values for footnotes but
        # reports both kinds as unknown through the string accessor.
        if native_type == 0x800B:
            kind = "footnote_definition"
        elif native_type == 0xC00B:
            kind = "footnote_reference"
        else:
            native_name: bytes | None = access.type_name(address)
            if not native_name or native_name == b"<unknown>":
                raise RenderedPhraseEvidenceError("the native tree has an unknown node type")
            kind = native_name.decode("ascii")
        if (parent is None) != (kind == "document"):
            raise RenderedPhraseEvidenceError("the native tree has an invalid document root")
        if previous_sibling is not None:
            nodes[previous_sibling] = replace(nodes[previous_sibling], next_sibling=index)

        start_line, end_line = access.start_line(address), access.end_line(address)
        start_column, end_column = access.start_column(address), access.end_column(address)
        child, sibling = access.first_child(address), access.next_sibling(address)
        padding = kind == "table_cell" and start_column == 0
        if padding and (end_column != 0 or child is not None):
            raise RenderedPhraseEvidenceError("a generated table cell has inconsistent evidence")
        # Childless headings and padding cells can have an unwritten content
        # buffer, which the native C string getter does not guard.
        has_content = (
            kind == "table"
            or (kind == "table_cell" and not padding)
            or (kind in {"paragraph", "heading"} and child is not None)
        )
        content = access.content(address) if has_content else None
        literal = (
            access.literal(address)
            if kind in {"text", "code", "html_inline", "footnote_reference", "footnote_definition"}
            else None
        )
        url = access.url(address) if kind in {"link", "image"} else None
        title = access.title(address) if kind in {"link", "image"} else None
        evidence_bytes += sum(
            len(value) for value in (content, literal, url, title) if value is not None
        )
        if evidence_bytes > maximum_evidence_bytes:
            raise RenderedPhraseEvidenceError("the native tree exceeds its evidence byte limit")
        if kind == "footnote_reference":
            target = access.footnote_definition(address)
            if target is None:
                raise RenderedPhraseEvidenceError("a native footnote reference has no definition")
            footnotes.append((index, target))
        nodes.append(
            RenderedNativeNode(
                kind,
                parent,
                start_line,
                start_column,
                end_line,
                end_column,
                content,
                literal,
                url,
                title,
                access.heading_level(address) if kind == "heading" else 0,
                bool(access.tight_list(address)) if kind == "list" else None,
            )
        )
        if sibling is not None:
            stack.append((sibling, parent, index))
        if child is not None:
            stack.append((child, index, None))

    for index, address in footnotes:
        target_index = indices.get(address)
        if target_index is None or nodes[target_index].kind != "footnote_definition":
            raise RenderedPhraseEvidenceError(
                "a native footnote points outside its definition tree"
            )
        nodes[index] = replace(nodes[index], footnote_target=target_index)
    return tuple(nodes), tuple(indices)


@contextmanager
def open_rendered_native_tree(
    runtime: RenderedPhraseRuntime,
    access: RenderedNativeTreeAccess,
    source: bytes,
    *,
    maximum_input_bytes: int = 1024 * 1024,
    maximum_nodes: int = 262_144,
    maximum_evidence_bytes: int = 8 * 1024 * 1024,
) -> Iterator[RenderedNativeTree]:
    """Parse once, snapshot evidence, and keep the same root open for rendering."""
    if len(source) > maximum_input_bytes:
        raise RenderedPhraseEvidenceError("the Markdown source exceeds its input byte limit")
    ffi, lib = runtime.native.ffi, runtime.native.lib
    parser = lib.cmark_parser_new(runtime.options)
    if parser == ffi.NULL:
        raise RenderedPhraseEvidenceError("the native parser could not be created")
    root = ffi.NULL
    tree = None
    try:
        for name in RENDERED_PHRASE_EXTENSIONS:
            extension = lib.cmark_find_syntax_extension(name.encode("ascii"))
            if extension == ffi.NULL or not lib.cmark_parser_attach_syntax_extension(
                parser, extension
            ):
                raise RenderedPhrasePrerequisiteError(
                    "native tree ABI", f"extension {name} could not be attached"
                )
        lib.cmark_parser_feed(parser, source, len(source))
        root = lib.cmark_parser_finish(parser)
        if root == ffi.NULL:
            raise RenderedPhraseEvidenceError("the native parser did not return a document")
        nodes, addresses = snapshot_rendered_native_tree(
            access,
            int(ffi.cast("uintptr_t", root)),
            maximum_nodes=maximum_nodes,
            maximum_evidence_bytes=maximum_evidence_bytes,
        )
        tree = RenderedNativeTree(nodes, parser, root, addresses, source, runtime, access)
        yield tree
    finally:
        if tree is not None:
            tree._parser = tree._root = None
            tree._addresses = ()
            tree._source = None
        try:
            if root != ffi.NULL:
                access.free(int(ffi.cast("uintptr_t", root)))
        finally:
            lib.cmark_parser_free(parser)


def verify_rendered_hidden_gaps(
    parent: Element,
    begin: Element,
    contents: list[Element],
    roots: dict[Element, Element],
    boundaries: dict[Element, tuple[bool, Element | None]],
) -> None:
    """Confirm that intervening DOM text shares the state observed at its boundaries."""
    from xml.etree.ElementTree import Comment

    hidden = roots.get(parent)
    in_tag = False

    def verify(text: str | None, owner: Element) -> None:
        if text and not in_tag and roots.get(owner) is not hidden:
            raise RenderedPhraseEvidenceError("authored HTML moved text across a hidden boundary")

    verify(begin.tail, parent)
    stack: list[tuple[Iterator[Element], Element, Element | None]] = [
        (iter(contents), parent, None)
    ]
    while stack:
        children, owner, tail_owner = stack[-1]
        child = next(children, None)
        if child is None:
            if tail_owner is not None:
                verify(owner.tail, tail_owner)
            stack.pop()
            continue
        if child in boundaries:
            in_tag, hidden = boundaries[child]
        elif child.tag is not Comment:
            verify("\n" if child.tag == "br" else child.text, child)
            stack.append((iter(child), child, owner))
            continue
        verify(child.tail, owner)


def extract_rendered_unit_text(
    root: Element,
    prefix: str,
    units: dict[int, tuple[str, str | None]],
    replacements: dict[int, tuple[int, str, bytes | None]],
    *,
    maximum_nodes: int,
    visible_footnote_references: set[int] | None = None,
    authored_html_units: dict[int, int] | None = None,
    hidden_html_boundaries: dict[int, tuple[bool, bool]] | None = None,
) -> dict[int, str]:
    """Read only paired native units and normalize identified generated text."""
    from xml.etree.ElementTree import Comment

    authored_html = {} if authored_html_units is None else authored_html_units
    expected = units.keys() | replacements.keys() | authored_html.keys()
    positions: dict[tuple[int, str], tuple[Element, int]] = {}
    marker_elements: set[Element] = set()
    marker_order: dict[Element, int] = {}
    hidden_roots: dict[Element, Element] = {}
    foster_contexts: set[Element] = set()
    cached_children: dict[Element, list[Element]] = {}
    for count, parent in enumerate(root.iter(), 1):
        if count > maximum_nodes:
            raise RenderedPhraseEvidenceError("the HTML tree exceeds its node limit")
        if parent in marker_elements:
            marker_order[parent] = count
        hidden = hidden_roots.get(parent)
        if hidden is None and (
            parent.tag in {"script", "style", "template"} or "hidden" in parent.attrib
        ):
            hidden_roots[parent] = hidden = parent
        if hidden is not None:
            hidden_roots.update((child, hidden) for child in parent)
        if authored_html:
            if parent.tag in {"td", "th", "caption", "template"}:
                foster_contexts.discard(parent)
            elif parent in foster_contexts or parent.tag in {
                "table",
                "thead",
                "tbody",
                "tfoot",
                "tr",
                "colgroup",
            }:
                foster_contexts.add(parent)
                foster_contexts.update(parent)
        for index, marker in enumerate(parent):
            if marker.tag is not Comment or not (marker.text or "").startswith(prefix):
                continue
            match = re.fullmatch(r"([0-9]{1,6}):([be])", (marker.text or "")[len(prefix) :])
            if match is None:
                raise RenderedPhraseEvidenceError("a rendered identity marker is malformed")
            number, edge = int(match[1]), match[2]
            key = (number, edge)
            if number not in expected or key in positions:
                raise RenderedPhraseEvidenceError(
                    "a rendered identity marker is unexpected or repeated"
                )
            positions[key] = (parent, index)
            marker_elements.add(marker)
            if parent not in cached_children:
                cached_children[parent] = list(parent)
    if len(positions) != 2 * len(expected):
        raise RenderedPhraseEvidenceError("the rendered identity markers are incomplete")

    paired_children = 0

    def paired(number: int) -> tuple[Element, Element, list[Element], Element]:
        nonlocal paired_children
        parent, start = positions[number, "b"]
        end_parent, end = positions[number, "e"]
        if parent is not end_parent or start >= end:
            raise RenderedPhraseEvidenceError(
                "rendered identity markers have conflicting parents or order"
            )
        paired_children += end - start - 1
        if paired_children > 2 * maximum_nodes:
            raise RenderedPhraseEvidenceError("rendered identity intervals exceed their work limit")
        children = cached_children[parent]
        return parent, children[start], children[start + 1 : end], children[end]

    replacements_by_marker: dict[Element, tuple[int, int, Element, Element, str]] = {}
    hidden_replacements: dict[int, list[tuple[Element, Element]]] = {}
    for number, (owner, kind, literal) in replacements.items():
        parent, begin, contents, end = paired(number)
        tag = "br" if kind == "linebreak" else "sup"
        tail = "\n" if kind == "linebreak" else ""
        if (
            (begin.tail or "")
            or len(contents) != 1
            or contents[0].tag != tag
            or (contents[0].tail or "") != tail
        ):
            raise RenderedPhraseEvidenceError(
                "a generated inline fragment disagrees with its native node"
            )
        fragment = contents[0]
        if tag == "br":
            complete = not fragment.attrib and not fragment.text and not len(fragment)
        else:
            complete = (
                fragment.attrib == {"class": "footnote-ref"}
                and not fragment.text
                and len(fragment) == 1
                and fragment[0].tag == "a"
                and fragment[0].get("data-footnote-ref") == ""
                and not len(fragment[0])
                and not fragment[0].tail
                and literal is not None
                and literal.isdigit()
                and (fragment[0].text or "").encode("utf-8") == literal
            )
        if not complete:
            raise RenderedPhraseEvidenceError("a generated inline fragment has unexpected HTML")
        if parent in hidden_roots:
            hidden_replacements.setdefault(owner, []).append((begin, end))
        else:
            replacements_by_marker[begin] = (number, owner, fragment, end, tail)

    results: dict[int, str] = {}
    used_replacements: set[Element] = set()
    visible_references: set[int] = set()
    authored_by_unit: dict[int, list[int]] = {}
    for index, owner in sorted(authored_html.items()):
        authored_by_unit.setdefault(owner, []).append(index)
    authored_markers: set[Element] = set()
    observed_html: dict[int, tuple[bool, bool]] = {}
    previous_end = 0
    for number in sorted(units):
        parent, begin, contents, end_marker = paired(number)
        expected_tag, expected_sourcepos = units[number]
        if parent.tag != expected_tag:
            raise RenderedPhraseEvidenceError("a rendered unit has an unexpected HTML parent")
        if parent.get("data-sourcepos") != expected_sourcepos:
            raise RenderedPhraseEvidenceError(
                "a rendered unit disagrees with its native source position"
            )
        if not previous_end < marker_order[begin] < marker_order[end_marker]:
            raise RenderedPhraseEvidenceError("rendered units overlap or differ from native order")
        previous_end = marker_order[end_marker]
        last_boundary = marker_order[begin]
        hidden = hidden_roots.get(parent)
        hidden_gaps: dict[Element, tuple[bool, Element | None]] = {}
        for html_index in authored_by_unit.pop(number, ()):
            before_parent, before_index = positions[html_index, "b"]
            after_parent, after_index = positions[html_index, "e"]
            before = cached_children[before_parent][before_index]
            after = cached_children[after_parent][after_index]
            next_hidden = hidden_roots.get(after_parent)
            if (
                not last_boundary < marker_order[before] < marker_order[after] < previous_end
                or hidden_roots.get(before_parent) is not hidden
            ):
                raise RenderedPhraseEvidenceError("authored HTML changed native source order")
            if (hidden is not None or next_hidden is not None) and (
                before_parent in foster_contexts or after_parent in foster_contexts
            ):
                # Table insertion can move text while leaving both comments
                # in place. Those comments cannot prove this source range.
                raise RenderedPhraseEvidenceError("hidden HTML has ambiguous table placement")
            observed_html[html_index] = (hidden is not None, next_hidden is not None)
            authored_markers.update((before, after))
            hidden_gaps[before] = (True, hidden)
            hidden_gaps[after] = (False, next_hidden)
            last_boundary = marker_order[after]
            hidden = next_hidden
        if hidden is not hidden_roots.get(parent):
            raise RenderedPhraseEvidenceError("authored HTML has an unmatched hidden boundary")
        if hidden_gaps:
            verify_rendered_hidden_gaps(parent, begin, contents, hidden_roots, hidden_gaps)
        for hidden_start, hidden_end in hidden_replacements.pop(number, ()):
            if (
                not marker_order[begin]
                < marker_order[hidden_start]
                < marker_order[hidden_end]
                < previous_end
            ):
                raise RenderedPhraseEvidenceError(
                    "a hidden inline marker crossed its native unit boundary"
                )
        if parent in hidden_roots:
            results[number] = ""
            continue
        parts = [begin.tail or ""]
        stack = [(iter(contents), "")]
        while stack:
            siblings, tail = stack[-1]
            child = next(siblings, None)
            if child is None:
                parts.append(tail)
                stack.pop()
                continue
            replacement = replacements_by_marker.get(child)
            if replacement is not None:
                reference, owner, native_child, end, text = replacement
                if (
                    owner != number
                    or child in used_replacements
                    or next(siblings, None) is not native_child
                    or next(siblings, None) is not end
                ):
                    raise RenderedPhraseEvidenceError(
                        "an inline marker crossed its native unit boundary"
                    )
                used_replacements.add(child)
                if replacements[reference][1] == "footnote_reference":
                    visible_references.add(reference)
                parts.extend((text, end.tail or ""))
            elif child in authored_markers:
                parts.append(child.tail or "")
            elif child in marker_elements:
                raise RenderedPhraseEvidenceError("rendered unit boundaries overlap")
            elif child.tag is Comment or child in hidden_roots:
                parts.append(child.tail or "")
            elif child.tag == "br":
                parts.extend(("\n", child.tail or ""))
            else:
                parts.append(child.text or "")
                stack.append((iter(child), child.tail or ""))
        results[number] = "".join(parts)
    if len(used_replacements) != len(replacements_by_marker) or hidden_replacements:
        raise RenderedPhraseEvidenceError("a generated inline fragment is outside its native unit")
    if authored_by_unit:
        raise RenderedPhraseEvidenceError("authored HTML is outside its native unit")
    if visible_footnote_references is not None:
        visible_footnote_references.update(visible_references)
    if hidden_html_boundaries is not None:
        hidden_html_boundaries.update(observed_html)
    return results


def parse_rendered_html_fragment(
    html5lib: ModuleType, source: str, *, maximum_nodes: int
) -> Element:
    """Count retained and temporary HTML nodes before the pinned builder allocates them."""
    # html5lib 1.1 creates a document at initialization and one at parse
    # reset. The fragment replaces the synthetic HTML root in the result.
    remaining = maximum_nodes + 3
    base_builder = html5lib.getTreeBuilder("etree")

    def bounded(node_class: type[Any]) -> type[Any]:
        class BoundedNode(node_class):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                nonlocal remaining
                if remaining <= 0:
                    raise RenderedPhraseEvidenceError(
                        "the HTML parser exceeds its node construction limit"
                    )
                remaining -= 1
                super().__init__(*args, **kwargs)

        return BoundedNode

    # The pinned Element class also calls its concrete type for clones.
    bounded_builder = type(
        "BoundedTreeBuilder",
        (base_builder,),
        {
            "documentClass": bounded(base_builder.documentClass),
            "doctypeClass": bounded(base_builder.doctypeClass),
            "elementClass": bounded(base_builder.elementClass),
            "commentClass": bounded(base_builder.commentClass),
            "fragmentClass": bounded(base_builder.fragmentClass),
        },
    )

    parser = html5lib.HTMLParser(tree=bounded_builder, namespaceHTMLElements=False)
    return cast("Element", parser.parseFragment(source))


def render_native_unit_text(
    tree: RenderedNativeTree,
    unit_indices: tuple[int, ...],
    *,
    maximum_html_bytes: int = 16 * 1024 * 1024,
    maximum_html_nodes: int = 1_048_576,
    visible_footnote_references: set[int] | None = None,
    authored_html_units: dict[int, int] | None = None,
    hidden_html_boundaries: dict[int, tuple[bool, bool]] | None = None,
) -> dict[int, str]:
    """Render the live root once and retain text identified by native node index."""
    import secrets
    from xml.etree.ElementTree import Element

    if tree._root is None or tree._parser is None or tree._source is None or tree._rendered:
        raise RenderedPhraseEvidenceError("the native tree is closed or has already rendered")
    runtime, access = tree._runtime, tree._access
    if len(set(unit_indices)) != len(unit_indices) or any(
        not 0 <= index < len(tree.nodes) for index in unit_indices
    ):
        raise RenderedPhraseEvidenceError("the requested native unit indices are inconsistent")

    units: dict[int, tuple[str, str | None]] = {}
    for index in unit_indices:
        node = tree.nodes[index]
        parent = tree.nodes[node.parent] if node.parent is not None else None
        html_owner = node
        if node.kind == "heading" and 1 <= node.heading_level <= 6:
            tag = f"h{node.heading_level}"
        elif node.kind == "paragraph" and parent is not None:
            grandparent = tree.nodes[parent.parent] if parent.parent is not None else None
            tag = "li" if grandparent is not None and grandparent.tight_list else "p"
            if tag == "li":
                html_owner = parent
        elif (
            node.kind == "table_cell"
            and node.start_column > 0
            and parent is not None
            and parent.kind in {"table_header", "table_row"}
        ):
            tag = "th" if parent.kind == "table_header" else "td"
        else:
            raise RenderedPhraseEvidenceError("a requested node has no supported rendered unit")
        sourcepos = None
        if runtime.options & 2:  # CMARK_OPT_SOURCEPOS
            sourcepos = (
                f"{html_owner.start_line}:{html_owner.start_column}"
                f"-{html_owner.end_line}:{html_owner.end_column}"
            )
        units[index] = tag, sourcepos

    replacements: dict[int, tuple[int, str, bytes | None]] = {}
    authored_html = {} if authored_html_units is None else authored_html_units
    if any(not 0 <= index < len(tree.nodes) for index in authored_html):
        raise RenderedPhraseEvidenceError("the requested authored HTML indices are inconsistent")
    owners: list[tuple[int | None, bool]] = []
    for index, node in enumerate(tree.nodes):
        owner, image = owners[node.parent] if node.parent is not None else (None, False)
        if index in units:
            if owner is not None or image:
                raise RenderedPhraseEvidenceError("requested native units overlap")
            owner = index
        elif owner is not None and not image and node.kind in {"linebreak", "footnote_reference"}:
            replacements[index] = (owner, node.kind, node.literal)
        if index in authored_html and (
            image or node.kind != "html_inline" or owner != authored_html[index]
        ):
            raise RenderedPhraseEvidenceError("authored HTML has inconsistent native ownership")
        owners.append((owner, image or node.kind == "image"))

    prefix = f"codex-unit-{secrets.token_hex(12)}:"
    if prefix.encode("ascii") in tree._source:
        raise RenderedPhraseEvidenceError("a generated marker conflicts with original source")
    marker_indices = units.keys() | replacements.keys() | authored_html.keys()
    marker_bytes = sum(2 * (len(prefix) + len(str(index)) + 9) for index in marker_indices)
    if marker_bytes > maximum_html_bytes or 2 * len(marker_indices) + 1 > maximum_html_nodes:
        raise RenderedPhraseEvidenceError("generated HTML markers exceed the render budget")
    tree._rendered = True

    def attach_marker(index: int, edge: str, placement: Any) -> None:
        # CMARK_NODE_HTML_INLINE is accepted as an inline child by both the
        # core node types and the pinned table extension.
        marker = access.new_node(0xC005)
        if marker is None:
            raise RenderedPhraseEvidenceError("a native identity marker could not be created")
        attached = False
        try:
            comment = f"<!--{prefix}{index}:{edge}-->".encode("ascii")
            attached = bool(
                access.set_literal(marker, comment) and placement(tree._addresses[index], marker)
            )
            if not attached:
                raise RenderedPhraseEvidenceError("a native identity marker could not be placed")
        finally:
            if not attached:
                access.free(marker)

    for index in units:
        attach_marker(index, "b", access.prepend_child)
        attach_marker(index, "e", access.append_child)
    for index in replacements:
        attach_marker(index, "b", access.insert_before)
        attach_marker(index, "e", access.insert_after)
    for index in authored_html:
        attach_marker(index, "b", access.insert_before)
        attach_marker(index, "e", access.insert_after)

    ffi, lib = runtime.native.ffi, runtime.native.lib
    extensions = lib.cmark_parser_get_syntax_extensions(tree._parser)
    output = lib.cmark_render_html(tree._root, runtime.options, extensions)
    if output == ffi.NULL:
        raise RenderedPhraseEvidenceError("the native renderer did not return HTML")
    try:
        html = ffi.string(output, maximum_html_bytes + 1)
        if len(html) > maximum_html_bytes:
            raise RenderedPhraseEvidenceError("the native HTML exceeds its byte limit")
    finally:
        access.free_html(int(ffi.cast("uintptr_t", output)))
    try:
        root = parse_rendered_html_fragment(
            runtime.html5lib, html.decode("utf-8"), maximum_nodes=maximum_html_nodes
        )
    except RenderedPhraseEvidenceError:
        raise
    except Exception as error:
        raise RenderedPhraseEvidenceError(
            "the rendered HTML could not be decoded or parsed"
        ) from error
    if not isinstance(root, Element):
        raise RenderedPhraseEvidenceError("the rendered HTML parser returned an unexpected tree")
    return extract_rendered_unit_text(
        root,
        prefix,
        units,
        replacements,
        maximum_nodes=maximum_html_nodes,
        visible_footnote_references=visible_footnote_references,
        authored_html_units=authored_html,
        hidden_html_boundaries=hidden_html_boundaries,
    )


def load_rendered_phrase_runtime() -> RenderedPhraseRuntime:
    """Verify the optional runtime without parsing any Markdown or HTML."""
    from importlib import metadata, util

    def pinned_distribution(name: str, version: str) -> metadata.Distribution:
        try:
            distribution = metadata.distribution(name)
            installed_version = distribution.version
        except metadata.PackageNotFoundError as error:
            raise RenderedPhrasePrerequisiteError(
                name, f"distribution {version} is not installed"
            ) from error
        except Exception as error:
            raise RenderedPhrasePrerequisiteError(
                name, "distribution metadata could not be read"
            ) from error
        if installed_version != version:
            raise RenderedPhrasePrerequisiteError(
                name, f"installed distribution must be version {version}"
            )
        return distribution

    def verify_module_origin(
        name: str, origin: object, distribution: metadata.Distribution
    ) -> None:
        member_base = name.replace(".", "/")
        try:
            recorded_paths = (
                Path(str(distribution.locate_file(member))).resolve()
                for member in distribution.files or ()
                if member.as_posix() == f"{member_base}/__init__.py"
                or member.as_posix() == f"{member_base}.py"
                or (
                    member.as_posix().startswith(f"{member_base}.")
                    and member.suffix in {".pyd", ".so"}
                )
            )
            matches_origin = isinstance(origin, str) and Path(origin).resolve() in recorded_paths
        except (OSError, RuntimeError, ValueError, TypeError) as error:
            raise RenderedPhrasePrerequisiteError(
                name, "module origin could not be verified"
            ) from error
        if not matches_origin:
            raise RenderedPhrasePrerequisiteError(
                name, "loaded module is outside its installed distribution"
            )

    def import_pinned_module(name: str, distribution: metadata.Distribution) -> ModuleType:
        try:
            module = importlib.import_module(name)
        except Exception as error:
            raise RenderedPhrasePrerequisiteError(
                name, "module could not be imported or loaded"
            ) from error
        verify_module_origin(name, getattr(module.__spec__, "origin", None), distribution)
        return module

    cmark_distribution = pinned_distribution("cmarkgfm", "2025.10.22")
    html5lib_distribution = pinned_distribution("html5lib", "1.1")
    for name, distribution in (
        ("cmarkgfm", cmark_distribution),
        ("html5lib", html5lib_distribution),
    ):
        try:
            spec = util.find_spec(name)
        except (ImportError, ValueError) as error:
            raise RenderedPhrasePrerequisiteError(
                name, "module location could not be resolved"
            ) from error
        if spec is None:
            raise RenderedPhrasePrerequisiteError(name, "module is unavailable on the import path")
        verify_module_origin(name, spec.origin, distribution)
    import_pinned_module("cmarkgfm", cmark_distribution)
    cmark = import_pinned_module("cmarkgfm.cmark", cmark_distribution)
    native = import_pinned_module("cmarkgfm._cmark", cmark_distribution)
    html5lib = import_pinned_module("html5lib", html5lib_distribution)

    try:
        native_version = native.ffi.string(native.lib.cmark_version_string()).decode("ascii")
    except Exception as error:
        raise RenderedPhrasePrerequisiteError(
            "native cmark-gfm", "loaded version could not be read"
        ) from error
    if native_version != "0.29.0.gfm.13":
        raise RenderedPhrasePrerequisiteError(
            "native cmark-gfm", "loaded version must be 0.29.0.gfm.13"
        )
    if getattr(cmark, "_cmark", None) is not native:
        raise RenderedPhrasePrerequisiteError(
            "cmarkgfm.cmark", "wrapper uses a different native module"
        )

    options = 0
    for name, value in (
        ("CMARK_OPT_UNSAFE", 131072),
        ("CMARK_OPT_FOOTNOTES", 8192),
        ("CMARK_OPT_SOURCEPOS", 2),
    ):
        if getattr(native.lib, name, None) != value:
            raise RenderedPhrasePrerequisiteError(
                f"native cmark-gfm {name}", f"option must have value {value}"
            )
        options |= value

    try:
        native.lib.cmark_gfm_core_extensions_ensure_registered()
    except Exception as error:
        raise RenderedPhrasePrerequisiteError(
            "native cmark-gfm extensions", "registration failed"
        ) from error
    for name in RENDERED_PHRASE_EXTENSIONS:
        try:
            is_missing = (
                native.lib.cmark_find_syntax_extension(name.encode("ascii")) == native.ffi.NULL
            )
        except Exception as error:
            raise RenderedPhrasePrerequisiteError(
                f"native cmark-gfm extension {name}", "lookup failed"
            ) from error
        if is_missing:
            raise RenderedPhrasePrerequisiteError(
                f"native cmark-gfm extension {name}", "extension is unavailable"
            )

    if getattr(html5lib, "__version__", None) != "1.1":
        raise RenderedPhrasePrerequisiteError("html5lib", "loaded module must be version 1.1")
    html_parser = getattr(html5lib, "HTMLParser", None)
    if not callable(html_parser) or not callable(getattr(html_parser, "parseFragment", None)):
        raise RenderedPhrasePrerequisiteError("html5lib", "fragment parser is unavailable")
    if not callable(getattr(html5lib, "getTreeBuilder", None)):
        raise RenderedPhrasePrerequisiteError(
            "html5lib", "ElementTree builder factory is unavailable"
        )
    return RenderedPhraseRuntime(cmark, native, html5lib, options)


@dataclass(frozen=True)
class ProtectedFileDecision:
    """A path-scoped protected-file decision recorded in the marker."""

    path: str
    decision: str
    adoption_mode: str | None
    authorization_basis: str | None
    authorized_scope: str | None
    tailored_authorization_basis: str | None
    reason: str | None


@dataclass(frozen=True)
class ProtectedGuideContractWaiver:
    """A protected-guide obligation waiver recorded in the marker."""

    path: str
    contract_key: str
    target_path: str | None
    target_module: str | None
    linked_local_override_path: str | None
    reason: str
    authorization_basis: str


@dataclass(frozen=True)
class MarkdownLineState:
    """One Markdown-rendered line classified by fenced-code visibility."""

    line_number: int
    line: str
    is_fenced: bool


@dataclass(frozen=True)
class MarkdownFence:
    """Active line-oriented Markdown fenced-code block state."""

    character: str
    length: int
    info: str
    quote_depth: int
    list_content_indent: int | None
    allow_arbitrary_indent: bool


@dataclass(frozen=True)
class ClaudeImportSource:
    """Claude-loaded source with physical line coordinates preserved.

    The frontmatter end is the exclusive code-point offset after removing at
    most one leading BOM. It includes consumed whitespace and is None if no
    leading block matched.
    """

    text: str
    frontmatter_end: int | None


def claude_frontmatter_end(source: str) -> int | None:
    """Match the Claude Code 2.1.268 loader's leading block on BOM-stripped input."""
    opening = CLAUDE_FRONTMATTER_OPEN.match(source)
    if opening is None:
        return None
    # Any earlier LF in this whitespace run has the same closing candidates.
    opening_lf = source.rfind("\n", 3, opening.end())
    if opening_lf == -1:
        return None
    closing = source.find("---", opening_lf + 1)
    if closing == -1:
        return None
    space = CLAUDE_FRONTMATTER_SPACE.match(source, closing + 3)
    assert space is not None
    return space.end()


def prepare_claude_import_source(text: str) -> ClaudeImportSource:
    """Retain unmatched input and pad a removed block with its consumed LF count."""
    source = text.removeprefix("\ufeff")
    end = claude_frontmatter_end(source)
    if end is None:
        return ClaudeImportSource(text, None)
    return ClaudeImportSource("\n" * source.count("\n", 0, end) + source[end:], end)


def os_error_summary(error: OSError) -> str:
    """Return an OSError summary that avoids implicit filesystem paths."""
    return f"{type(error).__name__}: {error.strerror or 'I/O error'}"


def repository_relative_path(path: Path, repo_root: Path) -> str:
    """Return a POSIX-style path relative to the repository root."""
    return path.relative_to(repo_root).as_posix()


def resolve_repo_path(repo_root: Path, raw_path: str) -> Path:
    """Resolve ``raw_path`` inside ``repo_root`` and reject path traversal."""
    candidate = Path(raw_path)
    if candidate.is_absolute():
        path = candidate.resolve()
    else:
        path = (repo_root / candidate).resolve()

    try:
        path.relative_to(repo_root)
    except ValueError as error:
        raise RepositoryPathError(f"Path escapes the repository root: {raw_path}") from error
    return path


def read_repository_text(
    path: Path,
    repo_root: Path,
    *,
    encoding: str = "utf-8",
    maximum_bytes: int | None = None,
    preserve_newlines: bool = False,
) -> str:
    """Read a caller-resolved repository file with strict decoding and safe errors.

    A supplied nonnegative byte limit bounds the read before decoding. Without
    a limit, retain the existing text-reader size behavior. Unless requested,
    both paths normalize universal newlines. Callers retain responsibility for
    path containment.
    I/O, oversized input, and decoding failures raise the existing domain error.
    """
    if maximum_bytes is not None and maximum_bytes < 0:
        raise ValueError("maximum_bytes must be nonnegative.")
    try:
        if maximum_bytes is None:
            with path.open(encoding=encoding, newline="" if preserve_newlines else None) as stream:
                return stream.read()
        with path.open("rb") as stream:
            data = stream.read(maximum_bytes + 1)
        if len(data) > maximum_bytes:
            relative_path = repository_relative_path(path, repo_root)
            raise TemplateSyncMaterializationError(
                f"{relative_path} exceeds the {maximum_bytes}-byte input limit."
            )
        text = data.decode(encoding)
        return text if preserve_newlines else text.replace("\r\n", "\n").replace("\r", "\n")
    except OSError as error:
        relative_path = repository_relative_path(path, repo_root)
        raise TemplateSyncMaterializationError(
            f"Unable to read {relative_path}: {os_error_summary(error)}"
        ) from error
    except UnicodeDecodeError as error:
        relative_path = repository_relative_path(path, repo_root)
        raise TemplateSyncMaterializationError(
            f"Invalid {encoding} in {relative_path}: {error.reason}."
        ) from error


def parse_json_mapping(text: str, display_path: str) -> dict[str, Any]:
    """Parse one JSON object, rejecting repeated names before dictionary creation."""

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        """Preserve object order while rejecting ambiguous decoded names."""
        document: dict[str, Any] = {}
        for key, value in pairs:
            if key in document:
                raise TemplateSyncMaterializationError(
                    f"Invalid JSON in {display_path}: duplicate object key {key!r}."
                )
            document[key] = value
        return document

    try:
        parsed = json.loads(text, object_pairs_hook=unique_object)
    except json.JSONDecodeError as error:
        raise TemplateSyncMaterializationError(
            f"Invalid JSON in {display_path}: {error}"
        ) from error
    if not isinstance(parsed, dict):
        raise TemplateSyncMaterializationError(f"{display_path} must contain a JSON object.")
    return cast(dict[str, Any], parsed)


def mapping_source_display_path(path: Path, repo_root: Path) -> str:
    """Describe caller-resolved inputs without authorizing access or leaking roots."""
    if path.is_relative_to(repo_root):
        return repository_relative_path(path, repo_root)
    return path.name


def load_json_mapping(
    path: Path, repo_root: Path, *, maximum_bytes: int | None = None
) -> dict[str, Any]:
    """Load a unique-key JSON object with an optional pre-decode byte limit."""
    return parse_json_mapping(
        read_repository_text(path, repo_root, maximum_bytes=maximum_bytes),
        mapping_source_display_path(path, repo_root),
    )


# Keep this complete block identical in both standalone YAML readers.
# validate-placeholder-schema-examples.py carries the constants, exception and mixin classes only;
# test_standalone_hook_merge_policy_matches_the_shared_reader checks that partial copy.
# BEGIN TEMPORARY PYYAML 6.0.4/6.0.5 COMPATIBILITY
_YAML_MERGE_TAG = "tag:yaml.org,2002:merge"
_YAML_604 = "6.0.4"
_YAML_605 = "6.0.5"
_YAML_LEGACY_VERSION = "6.0.3"
_YAML_COUNT_OVERFLOW = sys.maxsize + 1
_YAML_ORDERED_CONTEXTS = {
    "tag:yaml.org,2002:omap": "while constructing an ordered map",
    "tag:yaml.org,2002:pairs": "while constructing pairs",
}


class YamlMergeCompatibilityError(Exception):
    """Identify a marked merge diagnostic separately from other YAML errors."""


class _YamlMergeAdmission:
    """Inspect semantic merge dependencies on the original composed document."""

    _yaml: Any
    _yaml_version: str | None
    _merged: bool = False

    if TYPE_CHECKING:
        # The other base of the assembled loader supplies these methods.
        def get_single_node(self) -> Any: ...
        def construct_document(self, node: Any) -> Any: ...
        def flatten_mapping(self, node: Any) -> None: ...

    def _merge_error(self, owner: Any, mark: Any, message: str) -> Exception:
        error_type: type[Exception] = type(
            "MarkedMergeError",
            (self._yaml.constructor.ConstructorError, YamlMergeCompatibilityError),
            {},
        )
        return error_type("while constructing a mapping", owner.start_mark, message, mark)

    def _prepare_merges(self, root: Any) -> None:
        nodes = self._yaml.nodes
        seen: set[Any] = set()
        pending = [root]
        self._merge_plans: dict[Any, tuple[list[tuple[Any, Any]], list[tuple[Any, Any]]]] = {}
        self._ordered_contexts: dict[Any, str] = {}
        self._item_counts: dict[Any, tuple[int, int]] = {}
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            if isinstance(node, nodes.SequenceNode):
                context = _YAML_ORDERED_CONTEXTS.get(node.tag)
                if context is not None:
                    self._ordered_contexts[node.start_mark] = context
                pending.extend(reversed(node.value))
            elif isinstance(node, nodes.MappingNode):
                directives: list[tuple[Any, Any]] = []
                own: list[tuple[Any, Any]] = []
                # The stack visits sibling nodes in source order.
                for key, value in reversed(node.value):
                    pending.extend((value, key))
                for key, value in node.value:
                    if key.tag != _YAML_MERGE_TAG:
                        own.append((key, value))
                        continue
                    if not self._merged:
                        runtime = self._yaml_version or "unknown"
                        raise self._merge_error(
                            node,
                            key.start_mark,
                            f"YAML merge input uses unsupported PyYAML {runtime}; "
                            f"install the verified {_YAML_605} runtime or use explicit mappings",
                        )
                    # Strict loaders own checked_mapping_nodes and reject repeated
                    # semantic merge keys before stock flattening. The permissive
                    # loader needs this check on the original merge sources.
                    if getattr(self, "_yaml_version", None) == _YAML_605 and not hasattr(
                        self, "checked_mapping_nodes"
                    ):
                        candidates = (
                            value.value if isinstance(value, nodes.SequenceNode) else [value]
                        )
                        for source in candidates:
                            if not isinstance(source, nodes.MappingNode):
                                sequence = isinstance(value, nodes.SequenceNode)
                                expected = (
                                    "a mapping" if sequence else "a mapping or list of mappings"
                                )
                                raise self._yaml.constructor.ConstructorError(
                                    "while constructing a mapping",
                                    node.start_mark,
                                    f"expected {expected} for merging, but found {source.id}",
                                    source.start_mark,
                                )
                    directives.append((value, key.start_mark))
                if directives:
                    self._merge_plans[node] = (own, directives)

        self._reject_recursive_merges()

    def _merge_sources(self, directives: list[tuple[Any, Any]]) -> Iterator[tuple[Any, Any]]:
        # Retain one plan entry per directive. A source sequence may be shared.
        nodes = self._yaml.nodes
        for value, mark in directives:
            if isinstance(value, nodes.MappingNode):
                yield value, mark
            elif isinstance(value, nodes.SequenceNode):
                # Stock flattening reports malformed sources. Use legacy insertion order here.
                for source in reversed(value.value):
                    if isinstance(source, nodes.MappingNode):
                        yield source, mark

    def _reject_recursive_merges(self) -> None:
        active: set[Any] = set()
        checked: set[Any] = set()
        for start, (_, directives) in self._merge_plans.items():
            if start in checked:
                continue
            active.add(start)
            stack = [(start, self._merge_sources(directives))]
            while stack:
                owner, remaining = stack[-1]
                edge = next(remaining, None)
                if edge is None:
                    active.remove(owner)
                    checked.add(owner)
                    stack.pop()
                    continue
                source, mark = edge
                if source in active:
                    raise self._merge_error(
                        owner,
                        mark,
                        "recursive YAML merges require a verified corrected PyYAML release",
                    )
                if source not in checked and source in self._merge_plans:
                    active.add(source)
                    stack.append((source, self._merge_sources(self._merge_plans[source][1])))

    def get_single_data(self) -> Any:
        # Replace the stock introduction to construction, preserving its call depth.
        node = self.get_single_node()
        if node is None:
            return None
        self._prepare_merges(node)
        try:
            return self.construct_document(node)
        except self._yaml.constructor.ConstructorError as error:
            counts = self._item_counts.get(error.problem_mark)
            context = self._ordered_contexts.get(error.context_mark)
            if counts is not None and context is not None and error.context == context:
                logical, retained = counts
                problem = f"expected a single mapping item, but found {retained} items"
                if logical != retained and error.problem == problem:
                    if logical == _YAML_COUNT_OVERFLOW:
                        error.problem = "expected a single mapping item, but found more than the supported item count"
                    else:
                        error.problem = f"expected a single mapping item, but found {logical} items"
                    if len(error.args) >= 3 and error.args[2] == problem:
                        error.args = (*error.args[:2], error.problem, *error.args[3:])
            raise


class _YamlMergeCompatibilityLoader(_YamlMergeAdmission):
    """Keep the stock flatten traversal and project before dict construction."""

    _merged = True

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        if isinstance(node, self._yaml.nodes.MappingNode):
            # Keep stock dispatch, checks and recursion depth. In particular, do
            # not wrap flatten_mapping on every merge reference.
            self.flatten_mapping(node)
            if node in self._merge_plans:
                self._install_merge_projection(node)
        return self._yaml.constructor.BaseConstructor.construct_mapping(self, node, deep=deep)

    def _install_merge_projection(self, root: Any) -> None:
        # The released constructor already walked this subtree successfully.
        # Restore the bounded legacy ordering bottom-up without recursion.
        stack = [(root, self._merge_sources(self._merge_plans[root][1]))]
        while stack:
            node, remaining = stack[-1]
            edge = next(remaining, None)
            if edge is not None:
                source, _ = edge
                if source in self._merge_plans:
                    stack.append((source, self._merge_sources(self._merge_plans[source][1])))
                continue

            own, directives = self._merge_plans.pop(node)
            first: dict[tuple[Any, Any], tuple[int, tuple[Any, Any]]] = {}
            last: dict[tuple[Any, Any], tuple[int, tuple[Any, Any]]] = {}
            position = 0
            logical = len(own)
            for source, _ in self._merge_sources(directives):
                count, _ = self._item_counts.get(
                    source.start_mark, (len(source.value), len(source.value))
                )
                logical = min(logical + count, _YAML_COUNT_OVERFLOW)
                for pair in source.value:
                    # PyYAML caches construction by node. Preserve the first
                    # evaluation of each distinct pair and its last assignment.
                    occurrence = (position, pair)
                    first.setdefault(pair, occurrence)
                    last.pop(pair, None)
                    last[pair] = occurrence
                    position += 1

            prefix = []
            previous = -1
            for index, pair in merge(first.values(), last.values(), key=itemgetter(0)):
                if index != previous:
                    prefix.append(pair)
                    previous = index
            node.value = prefix + own
            self._item_counts[node.start_mark] = (logical, len(node.value))
            stack.pop()


def _load_yaml_with_merge_compatibility(
    text: str,
    yaml_module: Any,
    loader_type: Any,
    *,
    dependency_error: type[Exception],
    merge_compatibility: bool = True,
) -> Any:
    """Bound integer construction and optionally apply the retained merge policy."""
    # The integer bound remains required after the temporary merge layer retires.
    # Synchronize integer changes in instruction_contract_support.py,
    # replace-template-placeholders.py, and validate-placeholder-schema-examples.py.
    # Run test_bounded_integer_constructor_copies_have_exact_ast_parity in
    # tests/test_instruction_yaml_duplicates.py after changes.
    feature = "SafeLoader class"
    try:
        if not isinstance(loader_type, type):
            raise TypeError("SafeLoader must be a class")
        loader_type = cast(Any, loader_type)
        feature = "implicit resolver table get"
        if not callable(loader_type.yaml_implicit_resolvers.get):
            raise TypeError("implicit resolver table get must be callable")
        feature = "integer constructor table entry"
        _ORIGINAL_INTEGER_CONSTRUCTOR = loader_type.yaml_constructors["tag:yaml.org,2002:int"]
        feature = "callable integer constructor"
        if not callable(_ORIGINAL_INTEGER_CONSTRUCTOR):
            raise TypeError("integer constructor must be callable")
        feature = "ConstructorError exception family"
        error_type = yaml_module.constructor.ConstructorError
        if not isinstance(error_type, type) or not issubclass(error_type, yaml_module.YAMLError):
            raise TypeError("ConstructorError must derive from YAMLError")
        feature = "loader-local integer constructor registration"

        class BoundedIntegerSafeLoader(loader_type):
            """Limit base-60 integers while retaining the installed integer constructor."""

            def construct_bounded_yaml_int(self, node: Any) -> Any:
                """Refuse more than 1000 base-60 places before numeric construction."""
                value = self.construct_scalar(node).replace("_", "")
                if value and value[0] in "+-":
                    value = value[1:]
                # Preserve the installed constructor's zero/binary/hex/octal priority.
                if (
                    value
                    and value[0] != "0"
                    and ":" in value
                    and len(value.split(":", maxsplit=1000)) > 1000
                ):
                    raise yaml_module.constructor.ConstructorError(
                        "while constructing a sexagesimal int",
                        node.start_mark,
                        "exceeded maximum (1000) places",
                    )
                return _ORIGINAL_INTEGER_CONSTRUCTOR(self, node)

        BoundedIntegerSafeLoader.add_constructor(
            "tag:yaml.org,2002:int", BoundedIntegerSafeLoader.construct_bounded_yaml_int
        )
    except (AttributeError, LookupError, TypeError) as error:
        raise dependency_error(
            f"PyYAML feature {feature} is unavailable. This reader requires the retained "
            f"PyYAML 6.0.3/6.0.4/6.0.5 feature set. In a managed environment, restore "
            f"the caller's retained PyYAML requirement. Otherwise use the running interpreter "
            f"{sys.executable!r} with argument list "
            f"['-m', 'pip', 'install', 'PyYAML==6.0.5']."
        ) from error
    loader_type = BoundedIntegerSafeLoader
    if merge_compatibility:
        try:
            value = getattr(yaml_module, "__version__", None)
        except Exception:  # noqa: BLE001
            # Metadata may be absent or unreadable. Never wrap parse errors here.
            value = None
        version = value if type(value) is str else None
        if version != _YAML_LEGACY_VERSION:
            mixin = (
                _YamlMergeCompatibilityLoader
                if version in (_YAML_604, _YAML_605)
                else _YamlMergeAdmission
            )
            loader_type = type(
                "TemporaryYamlMergeLoader",
                (mixin, loader_type),
                {"_yaml": yaml_module, "_yaml_version": version},
            )
    loader = loader_type(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


# END TEMPORARY PYYAML 6.0.4/6.0.5 COMPATIBILITY


_YAML_POLICY_SETUP_ERROR: Exception | None = None
try:

    class UniqueKeySafeLoader(yaml.SafeLoader):
        """Reject repeated explicit keys while preserving safe YAML merge behavior."""

        def __init__(self, stream: str) -> None:
            """Keep per-document mapping identities without changing global constructors."""
            super().__init__(stream)
            self.checked_mapping_nodes: set[int] = set()

        def flatten_mapping(self, node: Any) -> None:
            """Check original keys once, before merges create intentional overrides."""
            if id(node) in self.checked_mapping_nodes:
                return
            self.checked_mapping_nodes.add(id(node))
            explicit_keys: dict[Any, Any] = {}
            merge_key = object()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    key = merge_key
                elif key_node.tag == "tag:yaml.org,2002:value":
                    # SafeConstructor normalizes the special '=' key to a string.
                    key = self.construct_scalar(key_node)
                else:
                    key = self.construct_object(key_node)
                if not isinstance(key, Hashable):
                    raise yaml.constructor.ConstructorError(
                        "while constructing a mapping",
                        node.start_mark,
                        "found unhashable key",
                        key_node.start_mark,
                    )
                if key in explicit_keys:
                    raise yaml.constructor.ConstructorError(
                        "while constructing a mapping",
                        explicit_keys[key],
                        "found duplicate explicit mapping key",
                        key_node.start_mark,
                    )
                explicit_keys[key] = key_node.start_mark
            # Alias nodes can refer to an already-flattened mapping. Checking that
            # mapping again would mistake inherited overrides for explicit duplicates.
            super().flatten_mapping(node)

    class InstructionProfileSafeLoader(UniqueKeySafeLoader):
        """Require the phrase mode to be an explicit top-level profile property."""

        def construct_document(self, node: Any) -> Any:
            """Inspect source mappings before the normal safe merge expansion."""
            pending = [node]
            seen: set[int] = set()
            while pending:
                current = pending.pop()
                if id(current) in seen:
                    continue
                seen.add(id(current))
                if isinstance(current, yaml.MappingNode):
                    for key, value in current.value:
                        if (
                            current is not node
                            and isinstance(key, yaml.ScalarNode)
                            and key.value == "required_phrase_mode"
                        ):
                            raise yaml.constructor.ConstructorError(
                                "while constructing the instruction profile",
                                node.start_mark,
                                "required_phrase_mode must be declared only at the top level",
                                key.start_mark,
                            )
                        pending.extend((key, value))
                elif isinstance(current, yaml.SequenceNode):
                    pending.extend(current.value)
            return super().construct_document(node)

except (AttributeError, LookupError, TypeError) as error:
    _YAML_POLICY_SETUP_ERROR = error


def parse_yaml_mapping(
    text: str, display_path: str, *, instruction_profile: bool = False
) -> dict[str, Any]:
    """Parse one safe mapping; reject duplicates and wrap YAML errors with context.

    Explicit keys must be unique before merge expansion. Safe aliases and
    inherited merge overrides retain PyYAML semantics. Callers own file access,
    decoding and any input-size limit.
    """
    if _YAML_POLICY_SETUP_ERROR is not None:
        feature = "SafeLoader policy construction"
        raise TemplateSyncMaterializationError(
            f"PyYAML feature {feature} is unavailable. This reader requires the retained "
            f"PyYAML 6.0.3/6.0.4/6.0.5 feature set. In a managed environment, restore "
            f"the caller's retained PyYAML requirement. Otherwise use the running interpreter "
            f"{sys.executable!r} with argument list "
            f"['-m', 'pip', 'install', 'PyYAML==6.0.5']."
        ) from _YAML_POLICY_SETUP_ERROR
    try:
        loader = InstructionProfileSafeLoader if instruction_profile else UniqueKeySafeLoader
        parsed = _load_yaml_with_merge_compatibility(
            text, yaml, loader, dependency_error=TemplateSyncMaterializationError
        )
    except TemplateSyncMaterializationError:
        raise
    except yaml.YAMLError as error:
        raise TemplateSyncMaterializationError(
            f"Invalid YAML in {display_path}: {error}"
        ) from error
    if not isinstance(parsed, dict):
        raise TemplateSyncMaterializationError(f"{display_path} must contain a YAML mapping.")
    return cast(dict[str, Any], parsed)


def load_permissive_yaml(text: str) -> Any:
    """Safely read operational YAML with its existing permissive policy."""
    return _load_yaml_with_merge_compatibility(
        text,
        yaml,
        getattr(yaml, "SafeLoader", None),
        dependency_error=TemplateSyncMaterializationError,
    )


def load_yaml_mapping(
    path: Path,
    repo_root: Path,
    *,
    maximum_bytes: int | None = None,
    instruction_profile: bool = False,
) -> dict[str, Any]:
    """Load a unique-key YAML mapping with an optional pre-decode byte limit."""
    return parse_yaml_mapping(
        read_repository_text(path, repo_root, encoding="utf-8-sig", maximum_bytes=maximum_bytes),
        mapping_source_display_path(path, repo_root),
        instruction_profile=instruction_profile,
    )


def validate_local_schema_references(schema: dict[str, Any], specification: Any) -> None:
    """Inspect schema resources without treating annotation data as executable schemas."""
    pending = [specification.create_resource(schema)]
    while pending:
        resource = pending.pop()
        node = resource.contents
        if isinstance(node, dict):
            for keyword in ("$ref", "$dynamicRef"):
                if keyword in node:
                    reference = node[keyword]
                    if not isinstance(reference, str) or not reference.startswith("#"):
                        raise TemplateSyncMaterializationError(
                            "Only local instruction schema references are supported."
                        )
        pending.extend(resource.subresources())


def jsonschema_accepts_registry(jsonschema_module: Any) -> bool:
    """Return whether jsonschema_module accepts registry as a validator keyword.

    Inspect Draft202012Validator without constructing it. Accept a keyword-capable
    registry parameter or arbitrary keyword arguments; reject a missing constructor
    or a positional-only registry without keyword support. Return False when
    inspect.signature raises TypeError or ValueError; other failures propagate.
    """
    validator = getattr(jsonschema_module, "Draft202012Validator", None)
    if validator is None:
        return False
    try:
        parameters = inspect.signature(validator).parameters
    except TypeError, ValueError:
        return False
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        or (
            parameter.name == "registry"
            and parameter.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        )
        for parameter in parameters.values()
    )


def validate_schema(
    document: dict[str, Any], schema: dict[str, Any], document_path: Path, repo_root: Path
) -> None:
    """Validate loaded document/schema mappings using Draft 2020-12; return None on success.

    Use document_path relative to repo_root in document-validation diagnostics.
    Load jsonschema and used referencing companions, then check registry keyword
    support before checking the schema. Raise TemplateSyncMaterializationError for
    required-import or capability failures, invalid schemas, rejected documents or
    unsupported or unresolved schema references. Keep original ImportErrors as causes,
    with context notes for broken loading. Unrelated later validation failures propagate.
    """
    dependency = "jsonschema"
    try:
        jsonschema_module = cast(Any, importlib.import_module(dependency))
        dependency = "referencing"
        referencing_module = cast(Any, importlib.import_module(dependency))
        dependency = "referencing.jsonschema"
        referencing_schema = cast(Any, importlib.import_module(dependency))
        dependency = "referencing.exceptions"
        referencing_errors = cast(Any, importlib.import_module(dependency))
    except ImportError as error:
        known_imports = {
            "jsonschema",
            "referencing",
            "referencing.jsonschema",
            "referencing.exceptions",
        }
        missing_name = error.name
        if missing_name is not None and missing_name in known_imports:
            dependency = missing_name
        if isinstance(error, ModuleNotFoundError) and missing_name in known_imports:
            detail = (
                "Schema validation requires jsonschema>=4.18.0 (import jsonschema). "
                if dependency == "jsonschema"
                else f"Unable to import {dependency}. Schema validation requires jsonschema>=4.18.0. "
            )
        else:
            error.add_note(
                f"Instruction schema validation could not load the required jsonschema>=4.18.0 "
                f"dependency bundle while importing {dependency}."
            )
            detail = (
                f"Schema dependency loading failed while importing {dependency}. "
                f"Schema validation requires jsonschema>=4.18.0. "
                f"If the requirement is already installed, inspect the active environment "
                f"for a broken or shadowed dependency. "
            )
        raise TemplateSyncMaterializationError(
            detail
            + (
                f"If this interpreter is externally managed, create a virtual environment and use "
                f"that environment's Python for both installation and this command. "
                f"Install or upgrade with {_dependency_install_command('jsonschema>=4.18.0')}"
            )
        ) from error
    if not jsonschema_accepts_registry(jsonschema_module):
        raise TemplateSyncMaterializationError(
            f"jsonschema Draft202012Validator is unavailable or does not support the registry keyword. "
            f"Schema validation requires jsonschema>=4.18.0. "
            f"If this interpreter is externally managed, create a virtual environment and use "
            f"that environment's Python for both installation and this command. "
            f"Install or upgrade with {_dependency_install_command('jsonschema>=4.18.0')}"
        )
    try:
        jsonschema_module.Draft202012Validator.check_schema(schema)
    except jsonschema_module.exceptions.SchemaError as error:
        raise TemplateSyncMaterializationError("Invalid instruction validation schema.") from error
    try:
        validate_local_schema_references(schema, referencing_schema.DRAFT202012)
        validator = jsonschema_module.Draft202012Validator(
            schema, registry=referencing_module.Registry()
        )
        errors = sorted(validator.iter_errors(document), key=lambda error: error.json_path)
    except (
        referencing_errors.Unresolvable,
        referencing_errors.CannotDetermineSpecification,
        referencing_schema.UnknownDialect,
    ) as error:
        raise TemplateSyncMaterializationError(
            "Unable to resolve an instruction validation schema reference."
        ) from error
    if not errors:
        return

    relative_path = repository_relative_path(document_path, repo_root)
    messages = "\n".join(f"  - {error.json_path}: {error.message}" for error in errors[:10])
    remaining = len(errors) - 10
    if remaining > 0:
        messages += f"\n  - ... {remaining} more validation error(s)"
    raise TemplateSyncMaterializationError(
        f"Schema validation failed for {relative_path}:\n{messages}"
    )


def normalize_repository_path(raw_path: str, field_name: str) -> tuple[str, bool]:
    """Normalize a marker path and return ``(path, is_directory_prefix)``."""
    if "\\" in raw_path:
        raise RepositoryPathError(f"{field_name} must use POSIX separators: {raw_path}")
    if raw_path.startswith("/"):
        raise RepositoryPathError(f"{field_name} must be repository-relative: {raw_path}")

    is_directory = raw_path.endswith("/")
    stripped = raw_path.strip("/")
    if not stripped:
        raise RepositoryPathError(f"{field_name} must not be empty: {raw_path}")
    parts = stripped.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise RepositoryPathError(f"{field_name} must not contain traversal segments: {raw_path}")
    return stripped, is_directory


def line_body(line: str) -> str:
    """Return ``line`` without a trailing text line ending."""
    return line.rstrip("\r\n")


def leading_policy_frontmatter_end(lines: Sequence[str], *, strip_bom: bool = False) -> int:
    """Return the exclusive bound of a complete leading YAML header."""
    if not lines:
        return 0
    first_line = line_body(lines[0])
    if strip_bom:
        first_line = first_line.removeprefix("\ufeff")
    if first_line != "---":
        return 0
    return next(
        (index + 1 for index in range(1, len(lines)) if line_body(lines[index]) == "---"),
        0,
    )


def markdown_lines(text: str, *, keepends: bool = False) -> list[str]:
    """Return physical Markdown rows as a list."""
    return list(iter_markdown_lines(text, keepends=keepends))


def iter_markdown_lines(text: str, *, keepends: bool = False) -> Iterator[str]:
    """Split only CR, LF and CRLF physical lines, preserving other characters.

    The fixed delimiter pattern scans once. Empty input and terminal endings
    follow splitlines behavior without promoting Unicode/control separators.
    """
    start = 0
    for ending in re.finditer(r"\r\n?|\n", text):
        yield text[start : ending.end() if keepends else ending.start()]
        start = ending.end()
    if start < len(text):
        yield text[start:]


def markdown_utf8_width(text: str) -> int:
    """Count UTF-8 columns with the renderer's replacement width for NUL."""
    return len(text.replace("\0", "\ufffd").encode("utf-8", errors="surrogatepass"))


def _markdown_tab_width(column: int) -> int:
    return 4 - column % 4


def expand_markdown_tabs(line: str) -> str:
    """Expand a physical Markdown row using cmark-gfm's UTF-8 tab columns."""
    if "\t" not in line:
        return line
    fields = line.split("\t")
    expanded: list[str] = []
    column = 0
    for field in fields[:-1]:
        column += markdown_utf8_width(field)
        padding = _markdown_tab_width(column)
        expanded.extend((field, " " * padding))
        column += padding
    expanded.append(fields[-1])
    return "".join(expanded)


def markdown_source_content(line: str, column: int, *, expand_remaining_indent: bool = True) -> str:
    """Remove an offset into the tab-expanded row while preserving its raw suffix."""
    offset = 0
    expanded_offset = 0
    extra_bytes = 0
    while offset < len(line) and (
        expanded_offset < column or (expand_remaining_indent and line[offset] in " \t")
    ):
        character = line[offset]
        if character == "\t":
            expanded_offset += _markdown_tab_width(expanded_offset + extra_bytes)
        else:
            expanded_offset += 1
            if character == "\0" or not character.isascii():
                extra_bytes += markdown_utf8_width(character) - 1
        offset += 1
    return " " * max(0, expanded_offset - column) + line[offset:]


def consume_blockquote_prefix(
    line: str,
    *,
    max_depth: int | None = None,
    allow_arbitrary_indent: bool = False,
    start: int = 0,
) -> tuple[int, int]:
    """Return ``(depth, offset)`` after consuming Markdown blockquote prefixes.

    The returned offset is relative to ``start``.
    ``allow_arbitrary_indent`` lifts GFM's 0-3 space limit on the indentation
    preceding each ``>`` so blockquote-contained fences inside deeply-indented
    YAML ``value: |`` block scalars are recognized as well.
    """
    depth = 0
    offset = start
    while max_depth is None or depth < max_depth:
        spaces = 0
        while offset < len(line) and line[offset] == " " and (allow_arbitrary_indent or spaces < 3):
            offset += 1
            spaces += 1
        if offset >= len(line) or line[offset] != ">":
            offset -= spaces
            break
        offset += 1
        depth += 1
        if offset < len(line) and line[offset] == " ":
            offset += 1
    return depth, offset - start


def line_is_outside_list_item(line: str, content_indent: int) -> bool:
    """Return whether ``line`` ends a conservative list-item containing block."""
    if not line.strip(" \t"):
        return False
    leading_spaces = len(line) - len(line.lstrip(" "))
    return leading_spaces < content_indent


def parse_fence_open_from_content(
    content: str,
    *,
    allow_arbitrary_indent: bool,
) -> tuple[str, int, str] | None:
    """Return opening fence ``(character, length, info)`` from Markdown content."""
    leading_spaces = len(content) - len(content.lstrip(" "))
    if not allow_arbitrary_indent and leading_spaces > 3:
        return None
    stripped = content[leading_spaces:]
    if not stripped.startswith(("```", "~~~")):
        return None

    fence_character = stripped[0]
    fence_length = 0
    while fence_length < len(stripped) and stripped[fence_length] == fence_character:
        fence_length += 1
    if fence_length < 3:
        return None

    info = stripped[fence_length:]
    if fence_character == "`" and "`" in info:
        return None
    return fence_character, fence_length, info


def parse_fence_close_from_content(
    content: str,
    *,
    fence_character: str,
    minimum_length: int,
    allow_arbitrary_indent: bool,
    source_line: str | None = None,
) -> bool:
    """Check a structural margin and the closer's original terminal whitespace."""
    if source_line is not None:
        terminal = source_line[len(source_line.rstrip(" \t")) :]
        if "\t" in terminal:
            content = content.rstrip(" ") + terminal
    leading_spaces = len(content) - len(content.lstrip(" "))
    if not allow_arbitrary_indent and leading_spaces > 3:
        return False
    stripped = content[leading_spaces:]
    if not stripped.startswith(fence_character * minimum_length):
        return False

    fence_length = 0
    while fence_length < len(stripped) and stripped[fence_length] == fence_character:
        fence_length += 1
    if fence_length < minimum_length:
        return False
    return stripped[fence_length:].strip(" \t") == ""


def extend_fence_containers(
    line: str,
    offset: int,
    containers: list[FenceContainer],
    thematic: tuple[int, int],
    *,
    paragraph: bool,
) -> tuple[int, int | None, bool]:
    """Read prefixes, empty item depth and a rejected non-first ordered marker."""
    empty_list: int | None = None
    while offset < len(line):
        if (quote := FENCE_CONTAINER_QUOTE.match(line, offset)) is not None:
            containers.append(("quote", 0))
            offset = quote.end()
        elif (footnote := FENCE_CONTAINER_FOOTNOTE.match(line, offset)) is not None:
            containers.append(("footnote", 4))
            offset = footnote.end()
        elif is_thematic_suffix_at(line, offset, thematic):
            break
        elif (item := FENCE_CONTAINER_LIST.match(line, offset)) is not None:
            marker_end = item.end()
            content = marker_end
            while content < len(line) and content - marker_end < 5 and line[content] == " ":
                content += 1
            marker = item.group().lstrip(" ")
            empty = (
                not line[content:].strip(" ") if content - marker_end == 5 else content == len(line)
            )
            non_first_ordered = marker[0].isdigit() and int(marker[:-1]) != 1
            if paragraph and (empty or non_first_ordered):
                return offset, empty_list, non_first_ordered and not empty
            if not 1 <= content - marker_end <= 4 or empty:
                content = marker_end + 1
            if empty:
                empty_list = len(containers)
            containers.append(("list", content - offset))
            offset = min(content, len(line))
        else:
            break
        paragraph = False
    return offset, empty_list, False


def markdown_thematic_suffix(line: str) -> tuple[int, int]:
    """Index a possible final thematic run once, avoiding nested suffix rescans."""
    index = len(line) - 1
    while index >= 0 and line[index] == " ":
        index -= 1
    if index < 0 or line[index] not in "*_-":
        return len(line), -1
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


def is_thematic_suffix_at(line: str, offset: int, thematic: tuple[int, int]) -> bool:
    """Recognize a pre-indexed thematic suffix at a valid block indentation."""
    return thematic[0] <= offset <= thematic[1] and not line.startswith("    ", offset)


def parse_markdown_fence_open(
    line: str,
    fence_context: str,
    *,
    row: int = 0,
    allow_ordered: Callable[[int], bool] | None = None,
) -> MarkdownFence | None:
    """Return active fence state when ``line`` opens a fenced-code block.

    Both contexts recognize blockquote- and list-contained fences; the embedded
    context (``allow_arbitrary_indent``) lifts GFM's 0-3 space indentation caps
    so containing-block fences inside deeply-indented YAML ``value: |`` block
    scalars are recognized as opaque too.
    """
    allow_arbitrary_indent = fence_context == EMBEDDED_MARKDOWN_FENCE_CONTEXT
    quote_depth, quote_offset = consume_blockquote_prefix(
        line, allow_arbitrary_indent=allow_arbitrary_indent
    )
    content = line[quote_offset:]

    list_marker_re = EMBEDDED_LIST_MARKER_RE if allow_arbitrary_indent else LIST_MARKER_RE
    list_match = list_marker_re.match(content)
    if list_match is not None:
        rest = list_match.group("rest")
        # Greedy marker padding has already consumed up to four spaces.
        # In ordinary Markdown, extra padding starts indented item content.
        if not allow_arbitrary_indent and rest.startswith(" "):
            return None
        list_content_indent = (
            len(list_match.group("indent"))
            + len(list_match.group("marker"))
            + len(list_match.group("spaces"))
        )
        opened = parse_fence_open_from_content(
            rest,
            allow_arbitrary_indent=allow_arbitrary_indent,
        )
        if opened is not None:
            if (
                allow_ordered is not None
                and list_match.group("marker")[0].isdigit()
                and not allow_ordered(row)
            ):
                return None
            character, length, info = opened
            return MarkdownFence(
                character=character,
                length=length,
                info=info,
                quote_depth=quote_depth,
                list_content_indent=list_content_indent,
                allow_arbitrary_indent=allow_arbitrary_indent,
            )

    opened = parse_fence_open_from_content(content, allow_arbitrary_indent=allow_arbitrary_indent)
    if opened is None:
        return None
    character, length, info = opened
    return MarkdownFence(
        character=character,
        length=length,
        info=info,
        quote_depth=quote_depth,
        list_content_indent=None,
        allow_arbitrary_indent=allow_arbitrary_indent,
    )


def active_fence_content(line: str, active_fence: MarkdownFence) -> str | None:
    """Return line content inside ``active_fence`` or ``None`` if its container ended."""
    if active_fence.quote_depth:
        quote_depth, quote_offset = consume_blockquote_prefix(
            line,
            max_depth=active_fence.quote_depth,
            allow_arbitrary_indent=active_fence.allow_arbitrary_indent,
        )
        if quote_depth < active_fence.quote_depth:
            return None
        content = line[quote_offset:]
    else:
        content = line

    if active_fence.list_content_indent is None:
        return content
    if line_is_outside_list_item(content, active_fence.list_content_indent):
        return None
    if len(content) >= active_fence.list_content_indent:
        return content[active_fence.list_content_indent :]
    return ""


def match_fence_containers(
    line: str,
    containers: Sequence[FenceContainer],
    quotes: list[int],
    strict: list[int],
    *,
    empty_list: int | None,
) -> tuple[int, int]:
    """Return the count and physical offset of the container prefixes still open."""
    offset = 0
    matched = 0
    text_end = len(line.rstrip(" "))
    for kind, width in containers:
        if offset == len(line):
            # Blank suffixes continue lists without consuming columns. A
            # completely empty physical row also continues footnotes.
            blockers = strict if line else quotes
            index = bisect_left(blockers, matched)
            matched = blockers[index] if index < len(blockers) else len(containers)
            break
        if kind == "quote":
            quote = FENCE_CONTAINER_QUOTE.match(line, offset)
            if quote is None:
                break
            offset = quote.end()
        elif line.startswith(" " * width, offset):
            offset += width
        elif kind == "list" and offset >= text_end:
            offset = len(line)
        else:
            break
        matched += 1
    if empty_list is not None and offset >= text_end:
        # An item that starts empty cannot consume an initial blank row.
        matched = min(matched, empty_list)
    return matched, offset


def footnote_fence_html_end(content: str, *, paragraph: bool) -> re.Pattern[str] | None:
    """Return the raw HTML block's ending rule when a new block starts here."""
    line = content.lstrip(" ")
    if len(content) - len(line) > 3:
        return None
    if FENCE_LITERAL_HTML.match(line):
        return FENCE_HTML_CLOSE
    for prefix, end in FENCE_HTML_TYPES:
        if line[: len(prefix)].lower() == prefix:
            return end
    if re.match(r"<![A-Z]", line):
        return re.compile(">")
    if FENCE_BLOCK_HTML.match(line) or (not paragraph and FENCE_HTML_TAG.fullmatch(line)):
        return FENCE_HTML_BLANK
    return None


def continues_lazy_container_paragraph(line: str, offset: int, thematic: tuple[int, int]) -> bool:
    """Check whether the unmatched suffix starts a block at the matched ancestor."""
    content = line[offset:]
    stripped = content.lstrip(" ")
    if not stripped:
        return False
    if len(content) - len(stripped) > 3:
        return True
    if (
        FENCE_ATX.match(content)
        or is_thematic_suffix_at(line, offset, thematic)
        or parse_fence_open_from_content(content, allow_arbitrary_indent=False) is not None
        or footnote_fence_html_end(content, paragraph=False) is not None
    ):
        return False
    # At the matched ancestor, the open paragraph is a descendant of an unmatched
    # container. This allows a new block that could not interrupt a direct paragraph.
    consumed, _, _ = extend_fence_containers(line, offset, [], thematic, paragraph=False)
    return consumed == offset


def _markdown_table_cells(line: str) -> list[str]:
    content = line.strip(" ")
    if content in {"", "|"}:
        return []
    content = content.removeprefix("|")
    if content.endswith("|") and not content.endswith("\\|"):
        content = content[:-1]
    return re.split(r"(?<!\\)\|", content)


def _markdown_table_delimiter_columns(line: str) -> int:
    """Count table delimiter cells after excluding indented code, lists, and setext underlines."""
    if (
        line.startswith("    ")
        or FENCE_CONTAINER_LIST.match(line)
        or ("|" not in line and ":" not in line)
    ):
        return 0
    delimiters = _markdown_table_cells(line)
    if len(delimiters) <= 65535 and all(
        re.fullmatch(r":?-+:?", cell.strip(" ")) for cell in delimiters
    ):
        return len(delimiters)
    return 0


def _continues_markdown_table(line: str, offset: int, thematic: tuple[int, int]) -> bool:
    """An actual block start ends the current table, even without a blank row."""
    content = line[offset:]
    return bool(
        content.strip(" ") not in {"", "|"}
        and not content.startswith("    ")
        and not FENCE_ATX.match(content)
        and not FENCE_CONTAINER_QUOTE.match(content)
        and not FENCE_CONTAINER_FOOTNOTE.match(content)
        and not FENCE_CONTAINER_LIST.match(content)
        and not is_thematic_suffix_at(line, offset, thematic)
        and parse_fence_open_from_content(content, allow_arbitrary_indent=False) is None
        and footnote_fence_html_end(content, paragraph=False) is None
    )


@dataclass(frozen=True, slots=True)
class FootnoteProse:
    """A visible post-fence row with the note’s physical column and block state."""

    column: int
    starts_block: bool
    heading: bool = False


def footnote_fence_rows(
    lines: Sequence[str],
    *,
    markdown_document: bool,
    outer_opening_containers: dict[int, tuple[FenceContainer, ...]] | None = None,
    post_fence_prose: dict[int, FootnoteProse] | None = None,
    ordinary_openers: set[int] | None = None,
    blocked_ordered_rows: set[int] | None = None,
) -> dict[int, str]:
    """Return supplemental fence info by physical row, ignoring document metadata.

    Optionally record outside prefixes at fence openings and the structural
    offsets of visible text still owned by a footnote after a fence closes.
    Ordinary callers may collect witnessed openers or proven paragraph continuations.
    """
    first_row = leading_policy_frontmatter_end(lines, strip_bom=True) if markdown_document else 0
    body = lines[first_row:]
    collect_ordered_context = ordinary_openers is not None or blocked_ordered_rows is not None
    if not collect_ordered_context and not any("[^" in line for line in body):
        return {}
    if not any("```" in line or "~~~" in line for line in body):
        return {}
    rows: dict[int, str] = {}
    containers: list[FenceContainer] = []
    quote_positions: list[int] = []
    strict_positions: list[int] = []
    empty_list: int | None = None
    active: tuple[str, int, str] | None = None
    active_footnote = False
    post_fence_depth = 0
    html_end: re.Pattern[str] | None = None
    paragraph = False
    previous_paragraph_line = ""
    table_header_tested = False
    in_table = False
    for row, raw in enumerate(body, first_row):
        content = line_body(raw)
        if markdown_document and row == 0:
            content = content.removeprefix("\ufeff")
        line = expand_markdown_tabs(content)
        matched, offset = match_fence_containers(
            line, containers, quote_positions, strict_positions, empty_list=empty_list
        )
        empty_list = None
        content = line[offset:]
        full = matched == len(containers)
        if active is not None:
            if full:
                character, length, info = active
                if active_footnote:
                    rows[row] = info
                if not parse_fence_close_from_content(
                    content,
                    fence_character=character,
                    minimum_length=length,
                    allow_arbitrary_indent=False,
                    source_line=line_body(raw),
                ):
                    continue
            if active_footnote and post_fence_prose is not None:
                # A fence can end at a closer or when one of its containers ends.
                post_fence_depth = next(
                    index + 1
                    for index in reversed(strict_positions)
                    if containers[index][0] == "footnote"
                )
            active = None
            if full:
                continue
        if html_end is not None and full:
            if html_end.search(content):
                html_end = None
            continue
        html_end = None
        thematic = markdown_thematic_suffix(line)
        if in_table and full and _continues_markdown_table(line, offset, thematic):
            if post_fence_depth and post_fence_prose is not None:
                post_fence_prose[row] = FootnoteProse(offset, starts_block=False)
            continue
        in_table = False
        if full and paragraph and not table_header_tested:
            columns = _markdown_table_delimiter_columns(content)
            if columns:
                table_header_tested = True
                if columns == len(_markdown_table_cells(previous_paragraph_line)):
                    in_table = True
                    paragraph = False
                    if post_fence_depth and post_fence_prose is not None:
                        post_fence_prose[row] = FootnoteProse(offset, starts_block=False)
                    continue
        if not full and paragraph and continues_lazy_container_paragraph(line, offset, thematic):
            previous_paragraph_line = content
            if post_fence_depth and post_fence_prose is not None:
                post_fence_prose[row] = FootnoteProse(offset, starts_block=False)
            continue
        if post_fence_depth > matched:
            # A sibling started at the same depth is a different footnote.
            post_fence_depth = 0

        del containers[matched:]
        if not full:
            del quote_positions[bisect_left(quote_positions, matched) :]
            del strict_positions[bisect_left(strict_positions, matched) :]
        if not content.strip(" "):
            paragraph = False
            continue

        offset, empty_list, blocked_ordered = extend_fence_containers(
            line, offset, containers, thematic, paragraph=paragraph and full
        )
        if blocked_ordered and blocked_ordered_rows is not None:
            blocked_ordered_rows.add(row)
        for index in range(matched, len(containers)):
            kind = containers[index][0]
            if kind == "quote":
                quote_positions.append(index)
            if kind != "list":
                strict_positions.append(index)
        content = line[offset:]
        paragraph = paragraph and full and matched == len(containers)
        active = parse_fence_open_from_content(content, allow_arbitrary_indent=False)
        if active is not None:
            active_footnote = len(strict_positions) > len(quote_positions)
            if ordinary_openers is not None and not active_footnote:
                ordinary_openers.add(row)
            if active_footnote:
                rows[row] = active[2]
                if outer_opening_containers is not None:
                    first_note = next(
                        index for index, (kind, _) in enumerate(containers) if kind == "footnote"
                    )
                    outer_opening_containers[row] = tuple(containers[:first_note])
            paragraph = False
            continue
        html_end = footnote_fence_html_end(content, paragraph=paragraph)
        if html_end is not None:
            if html_end.search(content):
                html_end = None
            paragraph = False
        elif FENCE_ATX.match(content):
            if post_fence_depth and post_fence_prose is not None:
                post_fence_prose[row] = FootnoteProse(offset, starts_block=True, heading=True)
            paragraph = False
        elif (
            content.strip(" ")
            and not is_thematic_suffix_at(line, offset, thematic)
            and not (paragraph and FENCE_SETEXT.fullmatch(content))
        ):
            starts_block = not paragraph
            paragraph = paragraph or len(content) - len(content.lstrip(" ")) < 4
            if starts_block:
                table_header_tested = False
            previous_paragraph_line = content if paragraph else ""
            if paragraph and post_fence_depth and post_fence_prose is not None:
                post_fence_prose[row] = FootnoteProse(offset, starts_block=starts_block)
        else:
            paragraph = False
    return rows


def markdown_ordered_fence_guard(
    lines: Sequence[str],
    *,
    markdown_document: bool = False,
    require_opening_evidence: bool = False,
) -> Callable[[int], bool]:
    """Use lazy physical-row evidence to qualify syntactically valid ordered openers."""
    evidence: set[int] | None = None

    def allows(row: int) -> bool:
        nonlocal evidence
        if evidence is None:
            evidence = set()
            if require_opening_evidence:
                # Workflow opacity must see a real opener in the raw source.
                footnote_fence_rows(lines, markdown_document=False, ordinary_openers=evidence)
            else:
                # Ordinary readers reject only a proven continuation. Parse metadata
                # separately so its HTML-like scalars cannot affect body decisions.
                source = lines
                if source and source[0].startswith("\ufeff"):
                    source = (source[0].removeprefix("\ufeff"), *source[1:])
                header = leading_policy_frontmatter_end(source) if markdown_document else 0
                if header:
                    footnote_fence_rows(
                        source[:header], markdown_document=False, blocked_ordered_rows=evidence
                    )
                    body_rows: set[int] = set()
                    footnote_fence_rows(
                        source[header:], markdown_document=False, blocked_ordered_rows=body_rows
                    )
                    evidence.update(row + header for row in body_rows)
                else:
                    footnote_fence_rows(
                        source, markdown_document=False, blocked_ordered_rows=evidence
                    )
        if require_opening_evidence:
            return row in evidence
        return row not in evidence

    return allows


def markdown_line_states(
    lines: Iterable[str],
    *,
    fence_context: str,
    markdown_document: bool = False,
    consume_initial_bom: bool = False,
) -> tuple[MarkdownLineState, ...]:
    """Classify fenced-code and live rows while retaining original text.

    Pass markdown_document=True for a whole Markdown document. The supplemental
    footnote scan then ignores leading metadata and the initial BOM. Ordinary
    Markdown fence decisions use UTF-8 tab columns in either document mode.
    The optional BOM handling removes one mark from the first ordinary row.
    """
    states: list[MarkdownLineState] = []
    active_fence: MarkdownFence | None = None
    physical = tuple(lines)
    is_markdown = fence_context == MARKDOWN_FENCE_CONTEXT
    allow_ordered = (
        markdown_ordered_fence_guard(physical, markdown_document=markdown_document)
        if is_markdown
        else None
    )
    footnotes = (
        footnote_fence_rows(physical, markdown_document=markdown_document) if is_markdown else {}
    )

    for line_number, raw_line in enumerate(physical, 1):
        if consume_initial_bom and line_number == 1:
            raw_line = raw_line.removeprefix("\ufeff")
        if line_number - 1 in footnotes:
            states.append(MarkdownLineState(line_number, raw_line, True))
            active_fence = None
            continue
        line = line_body(raw_line)
        if is_markdown:
            line = expand_markdown_tabs(line)
        if active_fence is not None:
            content = active_fence_content(line, active_fence)
            if content is not None:
                is_close = parse_fence_close_from_content(
                    content,
                    fence_character=active_fence.character,
                    minimum_length=active_fence.length,
                    allow_arbitrary_indent=active_fence.allow_arbitrary_indent,
                    source_line=line_body(raw_line) if is_markdown else None,
                )
                states.append(
                    MarkdownLineState(
                        line_number=line_number,
                        line=raw_line,
                        is_fenced=True,
                    )
                )
                if is_close:
                    active_fence = None
                continue
            active_fence = None

        active_fence = parse_markdown_fence_open(
            line, fence_context, row=line_number - 1, allow_ordered=allow_ordered
        )
        states.append(
            MarkdownLineState(
                line_number=line_number,
                line=raw_line,
                is_fenced=active_fence is not None,
            )
        )

    return tuple(states)


def lines_outside_markdown_fences(
    text: str,
    *,
    fence_context: str,
    markdown_document: bool = False,
    consume_initial_bom: bool = False,
) -> tuple[tuple[int, str], ...]:
    """Return live rows, using markdown_document=True for a whole document."""
    return tuple(
        (state.line_number, state.line)
        for state in markdown_line_states(
            markdown_lines(text),
            fence_context=fence_context,
            markdown_document=markdown_document,
            consume_initial_bom=consume_initial_bom,
        )
        if not state.is_fenced
    )
