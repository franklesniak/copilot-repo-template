"""Check explicitly named Markdown files for unclosed fences and misleading fence runs.

Read each file through the shared explicit-file provider. Check the full text
and each possible front-matter body with all 16 block model configurations.
The first reading to report a finding supplies the message. Print findings
in source order, with interior runs before unclosed fences at a shared location.

Direct execution reports missing PyYAML and a missing shared block model
separately. Restore required repository files from one revision and install
PyYAML for the selected interpreter, or use the managed hook where retained.
Normal imports and other import failures keep their original exceptions.

From the repository root, run Python 3.14 or 3.15 with this script and literal
filenames, including leading hyphens. When python selects that interpreter,
use: python .github/scripts/check_code_fences.py ./docs/guide.md
Manual use requires PyYAML>=6.0.3 and the co-retained model and input helpers;
it does not require the product Python module or pytest. The ordinary managed
checker and test hooks select Python 3.14 and install PyYAML==6.0.4. Git on PATH
is required for this root's own Git checkout; an archive does not borrow its
parent's index. Install packages using the interpreter that runs the check.
The exact yaml and instruction_contract_support names are converted only at
their separate direct-execution guards. Missing input helpers and unrelated,
transitive, plain ImportError and initialization failures retain their causes.
"""

from __future__ import annotations

import itertools
import os
import shlex
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from markdown_checked_files import InputPathError
from markdown_explicit_files import check_files

MANUAL_PYYAML_REQUIREMENT = "PyYAML>=6.0.3"


def display_path(value: str) -> str:
    """Keep diagnostics on one line and render ambiguous characters visibly."""
    return "".join(
        "\\\\" if char == "\\" else char if " " <= char <= "~" else ascii(char)[1:-1]
        for char in value
    )


def yaml_install_command() -> str | None:
    """Render the current interpreter's command, or None when its path is unknown.

    Windows uses PowerShell. Its literal process form requires FullLanguage.
    POSIX reconstruction preserves the original filesystem bytes and final LF.
    """
    if not sys.executable:
        return None
    if os.name == "nt" and any(character in "*?[]`" for character in sys.executable):

        def quote_powershell(value: str) -> str:
            """Keep ASCII literal-safe or reconstruct the exact UTF-16 units."""
            if all(" " <= character <= "~" for character in value):
                return "'" + value.replace("'", "''") + "'"
            encoded = value.encode("utf-16-le", "surrogatepass")
            units = ",".join(
                str(int.from_bytes(encoded[index : index + 2], "little"))
                for index in range(0, len(encoded), 2)
            )
            return f"(-join [char[]]({units}))"

        executable = quote_powershell(sys.executable)
        arguments = quote_powershell(
            subprocess.list2cmdline(["-m", "pip", "install", MANUAL_PYYAML_REQUIREMENT])
        )
        return (
            "& { param($process) try { "
            "$process.WaitForExit(); $global:LASTEXITCODE = $process.ExitCode; "
            "if ($process.ExitCode -ne 0) { throw 'Python dependency installation failed.' } "
            "} finally { $process.Dispose() } } "
            "([System.Diagnostics.Process]::Start([System.Diagnostics.ProcessStartInfo]@{"
        ) + f"FileName={executable}; Arguments={arguments}; UseShellExecute=$false}}))"
    if not all(" " <= character <= "~" for character in sys.executable):
        if os.name == "nt":
            encoded = sys.executable.encode("utf-16-le", "surrogatepass")
            units = ",".join(
                str(int.from_bytes(encoded[index : index + 2], "little"))
                for index in range(0, len(encoded), 2)
            )
            return f"& (-join [char[]]({units})) -m pip install '{MANUAL_PYYAML_REQUIREMENT}'"
        # POSIX command substitution removes trailing newlines; preserve them with a sentinel.
        octals = "".join(f"\\0{value:03o}" for value in os.fsencode(sys.executable))
        return (
            f"fence_python=$(printf '%b' '{octals}x'); "
            f"\"${{fence_python%x}}\" -m pip install '{MANUAL_PYYAML_REQUIREMENT}'"
        )
    if os.name == "nt":
        executable = sys.executable.replace("'", "''")
        return f"& '{executable}' -m pip install '{MANUAL_PYYAML_REQUIREMENT}'"
    return shlex.join((sys.executable, "-m", "pip", "install", MANUAL_PYYAML_REQUIREMENT))


try:
    import yaml  # type: ignore[import-untyped]  # noqa: F401
except ModuleNotFoundError as error:
    if __name__ != "__main__" or error.name != "yaml":
        raise
    install_command = yaml_install_command()
    if install_command is None:
        shell = "PowerShell" if os.name == "nt" else "POSIX shell"
        install_arguments = ("-m", "pip", "install", MANUAL_PYYAML_REQUIREMENT)
        arguments = (
            " ".join("'" + value.replace("'", "''") + "'" for value in install_arguments)
            if os.name == "nt"
            else shlex.join(install_arguments)
        )
        recovery = (
            f"Python did not report its executable path (sys.executable is unavailable). "
            f"Select the verified absolute Python path for this environment and relaunch "
            f"the checker to obtain a complete command. "
            f"Pass these {shell} arguments to that path: {arguments}. "
        )
    else:
        recovery = f"For this interpreter, run {install_command}. "
    print(
        f"The code fence check needs {MANUAL_PYYAML_REQUIREMENT} (import name yaml). "
        f"{recovery}"
        f"For an externally managed interpreter, use a virtual environment and its Python "
        f"for installation and checking. If retained, the check-code-fences hook installs "
        f"its configured version through pre-commit.",
        file=sys.stderr,
    )
    raise SystemExit(1) from error

try:
    import instruction_contract_support as support
except ModuleNotFoundError as error:
    if __name__ != "__main__" or error.name != "instruction_contract_support":
        raise
    print(
        "The code fence check could not import its shared block model "
        ".github/scripts/instruction_contract_support.py. Restore it and its required "
        "repository files from the same template revision. Retain the markdown module "
        "for the checker. The model is also retained by instruction-enforcement, "
        "template-sync-support, or github-actions.",
        file=sys.stderr,
    )
    raise SystemExit(1) from error

REPO_ROOT = Path(__file__).resolve().parents[2]

BYTE_ORDER_MARK = chr(0xFEFF)
TAB = chr(0x09)
NUL = chr(0x00)
# The tab stop of cmark-gfm 0.29 and of the shared block model.
TAB_SIZE = 4
FENCE_CHARACTER_NAMES = {"`": "backticks", "~": "tildes"}
# The characters that the second rule removes from the start of a line before
# it reads a run of the fence character: indentation and block quote markers.
LINE_PREFIX_CHARACTERS = " " + TAB + ">"
UNCLOSED = "unclosed"
FENCE_RUN = "fence-run"
MAX_MARKDOWN_BYTES = 1_048_576
CONTAINER_NAMES = {
    "document": "document",
    "footnote": "footnote definition",
    "list": "list item",
    "quote": "block quote",
}

RULE_HINT = (
    "Close each fenced block explicitly in its containing block and keep any interior "
    "run of the same fence character shorter than the opener. If your documentation "
    "writing guide includes a code fence rule, see that rule for details."
)
NO_FILE_NAMES_MESSAGE = (
    "The code fence check needs one or more file names, relative to the repository root."
)


@dataclass(frozen=True)
class Reading:
    """One combination of the options of ``markdown_block_line_kinds()``."""

    footnotes: bool
    tables: bool
    github_items: bool
    uppercase_cdata: bool


# Each combination of the options, the GitHub reading first: footnote
# definitions, tables, and the GitHub list item rules on, and the CDATA keyword
# in any letter case.
READINGS = tuple(
    Reading(footnotes, tables, github_items, uppercase_cdata)
    for footnotes, tables, github_items, uppercase_cdata in itertools.product(
        (True, False), (True, False), (True, False), (False, True)
    )
)


@dataclass(frozen=True)
class Finding:
    """One reported line of a file.

    ``line`` and ``column`` count from 1. ``kind`` is ``UNCLOSED`` for a block
    without a closing fence line, reported at its opening fence, or
    ``FENCE_RUN`` for a line inside a block that starts with a run of the fence
    character.
    """

    display_path: str
    line: int
    column: int
    kind: str
    message: str

    def format_message(self) -> str:
        """Return the finding in the GNU form ``path:line:column: message``."""
        return f"{self.display_path}:{self.line}:{self.column}: {self.message} {RULE_HINT}"


def expand_tabs(line: str) -> str:
    """Return ``line`` with each tab expanded to the next tab stop of cmark-gfm 0.29.0.gfm.13.

    cmark-gfm adds one column for each byte that is not a tab, and a tab
    advances to the next multiple of four columns (``S_advance_offset()`` in
    ``src/blocks.c``). A footnote definition label is the one block start that
    can hold bytes outside ASCII, so a tab after a later block quote or list
    marker on the same line reaches a stop that counts the UTF-8 bytes of the
    label. ``str.expandtabs()`` and the shared block model count one column for
    each code point. cmark-gfm reads a NUL character as U+FFFD, which takes
    three bytes. The other characters stay as they are, so each character
    offset after the label keeps its distance to the next.

    """
    if TAB not in line or (line.isascii() and NUL not in line):
        return line.expandtabs(TAB_SIZE)
    parts = line.split(TAB)
    expanded: list[str] = []
    column = 0
    for part in parts[:-1]:
        column += len(part.encode("utf-8", "surrogatepass")) + 2 * part.count(NUL)
        width = TAB_SIZE - column % TAB_SIZE
        expanded.append(part + " " * width)
        column += width
    expanded.append(parts[-1])
    return "".join(expanded)


def raw_column(line: str, expanded_offset: int) -> int:
    """Return the 1-based column in ``line`` of an offset in ``expand_tabs(line)``.

    A tab advances to the next multiple of four byte columns, as
    ``expand_tabs()`` counts it, and it counts as one column of the result, as
    each other character does.
    """
    expanded = 0
    byte_column = 0
    for index, character in enumerate(line):
        if expanded >= expanded_offset:
            return index + 1
        if character == TAB:
            width = TAB_SIZE - byte_column % TAB_SIZE
            expanded += width
            byte_column += width
        else:
            expanded += 1
            byte_column += len(character.encode("utf-8", "surrogatepass"))
            byte_column += 2 if character == NUL else 0
    return len(line) + 1


def unclosed_message(length: int, name: str, container: str, last_line: int) -> str:
    """Return the message for a block that opens with ``length`` fence characters."""
    return (
        f"fenced code block without a closing fence line: the block that opens here with "
        f"{length} {name} ends with its {CONTAINER_NAMES[container]} after line {last_line}, "
        f"so the text up to there renders as code where a "
        f"page shows it. Add a line that holds only the fence characters, at least {length} "
        f"{name}, and optional spaces or tabs."
    )


def fence_run_message(run: int, name: str, opening_line: int) -> str:
    """Return the message for a line that starts with ``run`` fence characters."""
    return (
        f"line in the fenced code block that opens on line {opening_line} starts with "
        f"{run} {name}, at least as many as the opening fence, but it does not close the "
        f"block, because it holds other text or too much indentation. Close the block with a "
        f"line that holds only the fence characters, or give the block a longer fence than "
        f"each such run."
    )


def reading_findings(lines: list[str], reading: Reading, display_path: str) -> list[Finding]:
    """Return the findings of one reading of ``lines``, block by block.

    The blocks come in the order of their opening fences. The fence-run
    findings of a block come first, and then the finding of its opening fence
    when the block has no closing fence line. So the list is not always in the
    order of the lines; ``find_fence_defects()`` sorts the findings.

    The shared block model reads each line with the tabs that
    ``expand_tabs()`` expands. The columns count the code points of ``lines``.
    ``find_fence_defects()`` adds a byte order mark that it removed from the
    first line to the columns of that line.
    """
    fence_infos: dict[int, str] = {}
    fence_closes: set[int] = set()
    fence_containers: dict[int, str] = {}
    kinds = support.markdown_block_line_kinds(
        [expand_tabs(line) for line in lines],
        footnotes=reading.footnotes,
        fence_infos=fence_infos,
        fence_closes=fence_closes,
        fence_containers=fence_containers,
        tables=reading.tables,
        uppercase_cdata=reading.uppercase_cdata,
        github_items=reading.github_items,
    )
    findings: list[Finding] = []
    for start in sorted(fence_infos):
        opening = support.line_body(lines[start])
        expanded = expand_tabs(opening)
        info = fence_infos[start]
        # The info string is the rest of the line after the run of the fence character.
        if not expanded.endswith(info):
            raise RuntimeError(
                f"{display_path}:{start + 1}: the shared block model returned an info string "
                f"that does not end the opening fence line."
            )
        before_info = expanded[: len(expanded) - len(info)]
        character = before_info[-1]
        length = len(before_info) - len(before_info.rstrip(character))
        name = FENCE_CHARACTER_NAMES[character]
        index = start + 1
        closed = False
        while (
            index < len(lines)
            and kinds[index] == support.MARKDOWN_FENCED_CODE_LINE
            and index not in fence_infos
        ):
            if index in fence_closes:
                closed = True
                break
            body = support.line_body(lines[index])
            text = body.lstrip(LINE_PREFIX_CHARACTERS)
            run = len(text) - len(text.lstrip(character))
            if run >= length:
                findings.append(
                    Finding(
                        display_path,
                        index + 1,
                        len(body) - len(text) + 1,
                        FENCE_RUN,
                        fence_run_message(run, name, start + 1),
                    )
                )
            index += 1
        if not closed:
            column = raw_column(opening, len(before_info) - length)
            findings.append(
                Finding(
                    display_path,
                    start + 1,
                    column,
                    UNCLOSED,
                    unclosed_message(length, name, fence_containers[start], index),
                )
            )
    return findings


def find_fence_defects(text: str, display_path: str) -> list[Finding]:
    """Return each fence defect that any reading of ``text`` shows, in the order of the lines.

    The readings are the text after each possible end of a leading YAML front
    matter block and the whole text, each with every combination of the
    options of the shared block model (``READINGS``). A defect at one line
    and column of one kind is returned once, with the message of the first
    reading that shows it. One line can hold a defect of each kind, and the
    fence run then comes first.
    """
    bom_columns = 0
    if text.startswith(BYTE_ORDER_MARK):
        text = text[1:]
        bom_columns = 1
    lines = support.markdown_lines(text)
    texts = [
        *([""] * rows + lines[rows:] for rows in support.markdown_front_matter_ends(lines)),
        lines,
    ]
    found: dict[tuple[int, int, str], Finding] = {}
    for reading_lines in texts:
        for reading in READINGS:
            for finding in reading_findings(reading_lines, reading, display_path):
                # The columns of line 1 in the file also count the removed byte order mark.
                column = finding.column + (bom_columns if finding.line == 1 else 0)
                key = (finding.line, column, finding.kind)
                found.setdefault(key, replace(finding, column=column))
    return [found[key] for key in sorted(found)]


def scan_fences(stream: BinaryIO, filename: str) -> Iterator[str]:
    """Read bounded, checked bytes and yield only authored-source findings."""
    data = stream.read(MAX_MARKDOWN_BYTES + 1)
    if len(data) > MAX_MARKDOWN_BYTES:
        raise InputPathError(
            f"the file is larger than the {MAX_MARKDOWN_BYTES}-byte limit of the check; "
            f"split it into smaller files."
        )
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InputPathError(
            f"unable to read file "
            f"(UnicodeDecodeError: not valid UTF-8 at byte offset {error.start})"
        ) from error
    for finding in find_fence_defects(source, display_path(filename)):
        yield finding.format_message()


def main(argv: Sequence[str] | None = None, root: Path = REPO_ROOT) -> int:
    """Check the literal filename arguments beneath the trusted root."""
    file_names = sys.argv[1:] if argv is None else argv
    if not file_names:
        print(NO_FILE_NAMES_MESSAGE, file=sys.stderr)
        return 1
    return check_files(
        file_names,
        root.resolve(),
        scan=scan_fences,
        display=display_path,
        stdout=sys.stdout,
        stderr=sys.stderr,
    )


if __name__ == "__main__":
    raise SystemExit(main())
