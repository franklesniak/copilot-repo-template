"""Check that named code references in instructions identify a definition."""

from __future__ import annotations

import ast
import errno
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import NamedTuple

import pytest

_IDENTIFIER = r"[A-Za-z_$][\w$]*"
_QUALIFIED_NAME = rf"{_IDENTIFIER}(?:\.{_IDENTIFIER})*"
_CALL_SUFFIX = r"(?:\(\))?"
_CODE_DELIMITER = r"(?<!`)`(?!`)"
_NAME_TOKEN = rf"{_CODE_DELIMITER}{_QUALIFIED_NAME}{_CALL_SUFFIX}{_CODE_DELIMITER}"
_CODE_NAME = rf"{_CODE_DELIMITER}(?P<name>{_QUALIFIED_NAME}){_CALL_SUFFIX}{_CODE_DELIMITER}"
_NAME_LIST = rf"{_NAME_TOKEN}(?:(?:\s*,\s*(?:(?i:and|or)\s+)?|\s+(?i:and|or)\s+){_NAME_TOKEN})*"
_DESCRIPTOR = r"(?:(?i:helper|function|class|method|constant)\s+)?"
_CONNECTOR = rf"\s+{_DESCRIPTOR}(?i:in|of)\s+"
_SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".cjs"}
_SOURCE_BASENAME = rf"[^`/\s]+(?:{'|'.join(map(re.escape, sorted(_SOURCE_SUFFIXES)))})"
_REFERENCE = re.compile(
    r"(?<!\\)(?:\\\\)*\\`"
    rf"|(?P<names>{_NAME_LIST})\s+"
    r"(?:(?P<method_owner>(?i:method\s+of))|(?i:method\s+in)|(?:(?i:helper|function|class|constant)\s+)?(?i:in|of))\s+"
    rf"(?:{_CODE_DELIMITER}(?P<path>[^`\r\n]*/[^`\r\n]+){_CODE_DELIMITER}"
    rf"|{_CODE_DELIMITER}(?P<basename>(?(method_owner){_SOURCE_BASENAME}|[^`/\s]+)){_CODE_DELIMITER}(?!{_CONNECTOR})"
    r"|(?i:the\s+same\s+file)\b)"
    r"|(?P<delimiter>(?<!`)`+(?!`))(?P<span>.*?)(?<!`)(?P=delimiter)(?!`)",
    re.DOTALL,
)
_DISPLAYED_NAME = re.compile(_CODE_NAME)
_LIST_MARKER = r"(?:[-+*]|\d{1,9}[.)])[ \t]+"
_PROSE_BOUNDARY = re.compile(
    r"\n[ \t]*\n(?:[ \t]*\n)*"
    rf"|^(?P<fence_indent>[ \t]*)(?P<fence_marker>{_LIST_MARKER})?"
    r"(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)$"
    rf"|^(?P<list_indent>[ \t]*)(?P<list_marker>{_LIST_MARKER})"
    r"|^[ \t]*#{1,6}(?:[ \t]+|$)(?P<heading_text>[^\n]*)$",
    re.MULTILINE,
)
_GENERIC_PATH = re.compile(r"<[A-Za-z_][\w.-]*>")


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


def prose_paragraphs(content: str) -> Iterator[tuple[int, int]]:
    """Yield prose offsets, keeping fenced examples separate from assertions."""
    start = 0
    opened_fence = None
    fence_indent = 0
    list_indents = [0]
    for boundary in _PROSE_BOUNDARY.finditer(content):
        fence = boundary["fence"]
        if opened_fence is not None:
            if (
                fence is not None
                and boundary["fence_marker"] is None
                and fence_indent <= len(boundary["fence_indent"].expandtabs(4)) <= fence_indent + 3
                and fence.startswith(opened_fence)
                and not boundary["info"].strip()
            ):
                opened_fence = None
                start = boundary.end()
            continue
        kind = "fence" if fence is not None else "list"
        marker = boundary[f"{kind}_marker"]
        if marker is not None:
            indentation = boundary[f"{kind}_indent"]
            marker_indent = len(indentation.expandtabs(4))
            while list_indents[-1] > marker_indent:
                list_indents.pop()
            list_indents.append(len((indentation + marker).expandtabs(4)))
        if fence is not None:
            if fence.startswith("`") and "`" in boundary["info"]:
                continue
            indent = len((boundary["fence_indent"] + (marker or "")).expandtabs(4))
            enclosing_indent = next(
                (n for n in reversed(list_indents) if n <= indent <= n + 3), None
            )
            if enclosing_indent is None:
                continue
            fence_indent = enclosing_indent
            opened_fence = fence
        yield start, boundary.start()
        if boundary["heading_text"] is not None:
            yield boundary.span("heading_text")
        start = boundary.end()
    if opened_fence is None:
        yield start, len(content)


def references_in_instructions(content: str) -> Iterator[CodeReference]:
    """Read code references in source order with paragraph-local path reuse."""
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    for start, end in prose_paragraphs(content):
        previous_path = None
        for reference in _REFERENCE.finditer(content, start, end):
            if reference["basename"] is not None:
                continue
            span = reference["span"]
            if span is not None:
                # A bare span with spaces can be a command. An explicit claim can name a path with spaces.
                if (
                    reference["delimiter"] == "`"
                    and not any(char.isspace() for char in span)
                    and is_concrete_source_path(span)
                ):
                    previous_path = span
                continue
            if reference["names"] is None:
                continue
            path = reference["path"] if reference["path"] is not None else previous_path
            if path is None or not is_concrete_source_path(path):
                continue
            previous_path = path
            for name in _DISPLAYED_NAME.finditer(reference["names"]):
                offset = reference.start("names") + name.start()
                yield CodeReference(name["name"], path, content.count("\n", 0, offset) + 1)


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


def scope_statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Walk declarations inside control-flow blocks without entering nested scopes."""
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.stmt):
            yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))


def python_definitions(source: str | bytes) -> set[str]:
    """Read Python definitions without resolving imports or running the module."""
    names: set[str] = set()
    for statement in scope_statements(ast.parse(source).body):
        match statement:
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                names.add(name)
            case ast.ClassDef(name=name, body=members):
                names.add(name)
                names.update(
                    f"{name}.{member.name}"
                    for member in scope_statements(members)
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
            case ast.Assign(targets=targets):
                for target in targets:
                    names.update(assigned_names(target))
            case ast.AnnAssign(target=target):
                names.update(assigned_names(target))
    return names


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


_JAVASCRIPT_TIMEOUT_SECONDS = 10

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

function addMethods(name, definition, names) {
    for (const member of definition.body.body) {
        if (member.type === "MethodDefinition" && !member.computed && member.key.type === "Identifier") {
            names.add(`${name}.${member.key.name}`);
        }
    }
}

function declaredNames(statements) {
    const names = new Set();
    for (const statement of statements) {
        const declaration = statement.type.startsWith("Export") ? statement.declaration : statement;
        if (declaration?.type === "FunctionDeclaration" || declaration?.type === "ClassDeclaration") {
            if (declaration.id) {
                names.add(declaration.id.name);
                if (declaration.type === "ClassDeclaration") addMethods(declaration.id.name, declaration, names);
            }
        } else if (declaration?.type === "VariableDeclaration") {
            for (const variable of declaration.declarations) {
                if (isImport(variable.init)) continue;
                addBindings(variable.id, names);
                if (variable.id.type === "Identifier" && variable.init?.type === "ClassExpression") {
                    addMethods(variable.id.name, variable.init, names);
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


def javascript_definitions(source: bytes, suffix: str) -> set[str]:
    """Read top-level JavaScript bindings and class identifier methods without running the file."""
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
        result = subprocess.run(
            [
                node,
                "--expose-internals",
                "--input-type=commonjs",
                "-e",
                _JAVASCRIPT_PROBE,
                "--",
                suffix,
            ],
            input=source,
            capture_output=True,
            check=False,
            env=environment,
            timeout=_JAVASCRIPT_TIMEOUT_SECONDS,
        )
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
            if isinstance(found, str):
                reason = found
            elif reference.name not in found:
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
        "Use `X` in `src/<package>/example.py`, `G` in `tools/test_*.py`, or `W` in `tools/test_?.mjs`.\n"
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

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(SyntaxError, match=rf"^{re.escape(message)}$"):
        javascript_definitions(b"let valid;", ".js")


@pytest.mark.parametrize("failure", ["timeout", "launch"])
def test_javascript_parser_process_failures_are_reported(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Summarize a child-process failure without exposing an absolute filename."""
    monkeypatch.setattr(shutil, "which", lambda _name: "/test/node")

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if failure == "timeout":
            raise subprocess.TimeoutExpired("node", 10)
        raise PermissionError(errno.EACCES, "permission denied by fixture", "/private/node")

    monkeypatch.setattr(subprocess, "run", run)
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

    monkeypatch.setattr(subprocess, "run", run)
    assert javascript_definitions(b"let valid;", ".js") == {"valid"}
