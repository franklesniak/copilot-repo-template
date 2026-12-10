"""Bounded repository I/O and Markdown primitives shared by instruction checking."""

from __future__ import annotations

import importlib
import json
import re
import sys
from bisect import bisect_left
from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from heapq import merge
from operator import itemgetter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import yaml  # type: ignore[import-untyped]

REMOVAL_DECISION = "REMOVE-LOCAL"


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
            return path.read_text(encoding=encoding, newline="" if preserve_newlines else None)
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


# Keep this block identical in the two standalone YAML readers.
# BEGIN TEMPORARY PYYAML 6.0.4 COMPATIBILITY
_YAML_MERGE_TAG = "tag:yaml.org,2002:merge"
_YAML_604 = "6.0.4"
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
                            f"install the verified {_YAML_604} runtime or use explicit mappings",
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


class _Yaml604MergeLoader(_YamlMergeAdmission):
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


def _load_yaml_with_merge_compatibility(text: str, yaml_module: Any, loader_type: Any) -> Any:
    """Replace the yaml.load call with a loader scoped to this read."""
    try:
        value = getattr(yaml_module, "__version__", None)
    except Exception:  # noqa: BLE001
        # Metadata may be absent or unreadable. Never wrap parse errors here.
        value = None
    version = value if type(value) is str else None
    if version != _YAML_LEGACY_VERSION:
        mixin = _Yaml604MergeLoader if version == _YAML_604 else _YamlMergeAdmission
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


# END TEMPORARY PYYAML 6.0.4 COMPATIBILITY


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


def parse_yaml_mapping(text: str, display_path: str) -> dict[str, Any]:
    """Parse one safe mapping; reject duplicates and wrap YAML errors with context.

    Explicit keys must be unique before merge expansion. Safe aliases and
    inherited merge overrides retain PyYAML semantics. Callers own file access,
    decoding and any input-size limit.
    """
    try:
        parsed = _load_yaml_with_merge_compatibility(text, yaml, UniqueKeySafeLoader)
    except yaml.YAMLError as error:
        raise TemplateSyncMaterializationError(
            f"Invalid YAML in {display_path}: {error}"
        ) from error
    if not isinstance(parsed, dict):
        raise TemplateSyncMaterializationError(f"{display_path} must contain a YAML mapping.")
    return cast(dict[str, Any], parsed)


def load_permissive_yaml(text: str) -> Any:
    """Safely read operational YAML with its existing permissive policy."""
    return _load_yaml_with_merge_compatibility(text, yaml, yaml.SafeLoader)


def load_yaml_mapping(
    path: Path, repo_root: Path, *, maximum_bytes: int | None = None
) -> dict[str, Any]:
    """Load a unique-key YAML mapping with an optional pre-decode byte limit."""
    return parse_yaml_mapping(
        read_repository_text(path, repo_root, encoding="utf-8-sig", maximum_bytes=maximum_bytes),
        mapping_source_display_path(path, repo_root),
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


def validate_schema(
    document: dict[str, Any], schema: dict[str, Any], document_path: Path, repo_root: Path
) -> None:
    """Validate a loaded document against a Draft 2020-12 JSON Schema."""
    try:
        jsonschema_module = cast(Any, importlib.import_module("jsonschema"))
    except ImportError as error:
        raise TemplateSyncMaterializationError(
            "jsonschema is unavailable. Install jsonschema, or run this through "
            "the pre-commit hook, which declares the validator dependency."
        ) from error
    try:
        jsonschema_module.Draft202012Validator.check_schema(schema)
    except jsonschema_module.exceptions.SchemaError as error:
        raise TemplateSyncMaterializationError("Invalid instruction validation schema.") from error
    referencing_module = cast(Any, importlib.import_module("referencing"))
    referencing_schema = cast(Any, importlib.import_module("referencing.jsonschema"))
    referencing_errors = cast(Any, importlib.import_module("referencing.exceptions"))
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
    """Split only CR, LF and CRLF physical lines, preserving other characters.

    The fixed delimiter pattern scans once. Empty input and terminal endings
    follow splitlines behavior without promoting Unicode/control separators.
    """
    lines: list[str] = []
    start = 0
    for ending in re.finditer(r"\r\n?|\n", text):
        lines.append(text[start : ending.end() if keepends else ending.start()])
        start = ending.end()
    if start < len(text):
        lines.append(text[start:])
    return lines


def _markdown_tab_width(column: int) -> int:
    return 4 - column % 4


def _markdown_byte_width(text: str) -> int:
    # The renderer feeds NUL as U+FFFD, but the physical source retains NUL.
    return len(text.replace("\0", "\ufffd").encode("utf-8", errors="surrogatepass"))


def expand_markdown_tabs(line: str) -> str:
    """Expand a physical Markdown row using cmark-gfm's UTF-8 tab columns."""
    if "\t" not in line:
        return line
    fields = line.split("\t")
    expanded: list[str] = []
    column = 0
    for field in fields[:-1]:
        column += _markdown_byte_width(field)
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
                extra_bytes += _markdown_byte_width(character) - 1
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
) -> tuple[MarkdownLineState, ...]:
    """Classify fenced-code and live rows while retaining original text.

    Pass markdown_document=True for a whole Markdown document. The supplemental
    footnote scan then ignores leading metadata and the initial BOM. Ordinary
    Markdown fence decisions use UTF-8 tab columns in either document mode.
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
) -> tuple[tuple[int, str], ...]:
    """Return live rows, using markdown_document=True for a whole document."""
    return tuple(
        (state.line_number, state.line)
        for state in markdown_line_states(
            markdown_lines(text),
            fence_context=fence_context,
            markdown_document=markdown_document,
        )
        if not state.is_fenced
    )
