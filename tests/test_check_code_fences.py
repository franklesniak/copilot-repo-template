"""Exercise the fence CLI through copied runtime files and real Markdown input."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml  # type: ignore[import-untyped]

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"
CHECKER = "check_code_fences.py"
MODEL = "instruction_contract_support.py"
PROVIDER = (
    "markdown_source_blocks.py",
    "markdown_checked_files.py",
    "markdown_checked_windows.py",
    "markdown_explicit_files.py",
    "markdown_git_query.py",
    "markdown_git_records.py",
    "markdown_git_worktree.py",
)
RULE_HINT = (
    "Close each fenced block explicitly in its containing block and keep any interior "
    "run of the same fence character shorter than the opener. If your documentation "
    "writing guide includes a code fence rule, see that rule for details."
)
USAGE = "The code fence check needs one or more file names, relative to the repository root.\n"
MODEL_ERROR = (
    "The code fence check could not import its shared block model "
    ".github/scripts/instruction_contract_support.py. Restore it and its required "
    "repository files from the same template revision. Retain the markdown module "
    "for the checker. The model is also retained by instruction-enforcement, "
    "template-sync-support, or github-actions.\n"
)


def unclosed(line: int, column: int, container: str, end: int, character: str = "backticks") -> str:
    """State the exact expected unclosed diagnostic independent of the checker."""
    return (
        f"example.md:{line}:{column}: fenced code block without a closing fence line: "
        f"the block that opens here with 3 {character} ends with its {container} after line {end}, "
        f"so the text up to there renders as code where a page shows it. Add a line that "
        f"holds only the fence characters, at least 3 {character}, and optional spaces or tabs. "
        f"{RULE_HINT}\n"
    )


def fence_run(line: int, column: int, opening_line: int) -> str:
    """State the exact expected misleading interior run diagnostic."""
    return (
        f"example.md:{line}:{column}: line in the fenced code block that opens on line {opening_line} "
        f"starts with 3 backticks, at least as many as the opening fence, but it does not "
        f"close the block, because it holds other text or too much indentation. Close the "
        f"block with a line that holds only the fence characters, or give the block a longer "
        f"fence than each such run. {RULE_HINT}\n"
    )


class FenceCliTests(unittest.TestCase):
    """Test independent diagnostics on checked files without using the source checkout."""

    def setUp(self) -> None:
        workspace = TemporaryDirectory(prefix="fence-check-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.scripts = self.root / ".github" / "scripts"
        self.scripts.mkdir(parents=True)
        for name in (CHECKER, MODEL, *PROVIDER):
            shutil.copyfile(SCRIPTS / name, self.scripts / name)
        self.env = {
            key: value for key, value in os.environ.items() if not key.upper().startswith("PYTHON")
        }
        self.env["PYTHONUTF8"] = "1"
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"

    def run_cli(
        self, *names: str, interpreter_flags: tuple[str, ...] = (), cwd: Path | None = None
    ) -> tuple[int, str, str]:
        """Return the real exit status and normalized output streams."""
        result = subprocess.run(
            (
                sys.executable,
                "-B",
                *interpreter_flags,
                str(self.scripts / CHECKER),
                *names,
            ),
            cwd=self.root if cwd is None else cwd,
            env=self.env,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        return result.returncode, result.stdout, result.stderr

    def write(self, content: str | bytes, filename: str = "example.md") -> None:
        """Create a file with the precise newlines and bytes supplied by a test."""
        (self.root / filename).write_bytes(
            content.encode() if isinstance(content, str) else content
        )

    def normal_import_failure(
        self, *, interpreter_flags: tuple[str, ...] = ()
    ) -> dict[str, str | None]:
        """Observe the original exception at a normal import boundary in the copied root."""
        command = (
            "import json,sys\n"
            "try:\n import check_code_fences\n"
            "except Exception as error:\n"
            " print(json.dumps({'type':type(error).__name__,'name':getattr(error,'name',None),'message':str(error)}))\n"
            " sys.exit(7)\n"
        )
        result = subprocess.run(
            [sys.executable, "-B", *interpreter_flags, "-c", command],
            cwd=self.scripts,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual((result.returncode, result.stderr), (7, ""), result.stdout + result.stderr)
        failure: dict[str, str | None] = json.loads(result.stdout)
        return failure

    def package_error(self) -> str:
        """State the complete reviewed recovery message with this child interpreter."""
        if os.name == "nt":
            command = "& '" + sys.executable.replace("'", "''") + "' -m pip install 'PyYAML>=6.0.3'"
        else:
            command = shlex.join([sys.executable, "-m", "pip", "install", "PyYAML>=6.0.3"])
        return (
            f"The code fence check needs PyYAML>=6.0.3 (import name yaml). "
            f"For this interpreter, run {command}. "
            f"For an externally managed interpreter, use a virtual environment and its Python "
            f"for installation and checking. If retained, the check-code-fences hook installs "
            f"its configured version through pre-commit.\n"
        )

    def git(
        self, *arguments: str, content: bytes | None = None, index: Path | None = None
    ) -> bytes:
        """Use native Git with only deliberate fixture configuration and optional index."""
        if shutil.which("git") is None:
            self.skipTest("Native Git is unavailable for this checkout-specific control")
        environment = {
            key: value for key, value in self.env.items() if not key.upper().startswith("GIT_")
        }
        environment.update(
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_SYSTEM=os.devnull,
            GIT_TERMINAL_PROMPT="0",
        )
        if index is not None:
            environment["GIT_INDEX_FILE"] = str(index)
        result = subprocess.run(
            ["git", *arguments],
            cwd=self.root,
            env=environment,
            input=content,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="backslashreplace"))
        return result.stdout

    def test_unclosed_names_its_actual_container(self) -> None:
        """Control first: add only an explicit closing fence on line 5."""
        cases = (
            (
                "- Item\n  Text\n  ```text\n  Code\n  More\nOutside\n",
                "  ",
                3,
                "list item",
                5,
            ),
            (
                "> Quote\n> Text\n> ```text\n> Code\nOutside\n",
                "> ",
                3,
                "block quote",
                4,
            ),
            (
                "[^n]\n\n[^n]: ```text\n    Code\n    More\nOutside\n",
                "    ",
                7,
                "footnote definition",
                5,
            ),
            ("# Document\n\n```text\nCode\n", "", 1, "document", 4),
            (
                "Text\n\n[^n]: ```text\n    Code\n    More\nOutside\n",
                "    ",
                7,
                "footnote definition",
                5,
            ),
            (
                "`[^n]`\n\n[^n]: ```text\n    Code\n    More\nOutside\n",
                "    ",
                7,
                "footnote definition",
                5,
            ),
            (
                "[^N]: Earlier\n\n[^n]: ```text\n    Code\n    More\nOutside\n",
                "    ",
                7,
                "footnote definition",
                5,
            ),
        )
        for source, prefix, column, container, end in cases:
            with self.subTest(prefix=source.splitlines()[0], container=container):
                lines = source.splitlines(keepends=True)
                self.write("".join((*lines[:4], f"{prefix}```\n", *lines[4:])))
                self.assertEqual(self.run_cli("example.md"), (0, "", ""))
                self.write(source)
                self.assertEqual(
                    self.run_cli("example.md"),
                    (1, unclosed(3, column, container, end), ""),
                )

    def test_interior_run_reports_even_with_a_valid_close(self) -> None:
        for line, column in (("``` prose", 1), ("    ```", 5), (" > ```", 4)):
            with self.subTest(line=line):
                self.write(f"```text\n{line}\n```\n")
                self.assertEqual(self.run_cli("example.md"), (1, fence_run(2, column, 1), ""))

    def test_longer_outer_fence_allows_shorter_runs_and_other_characters(self) -> None:
        self.write("````text\n```\n~~~\n```` \t\n")
        self.assertEqual(self.run_cli("example.md"), (0, "", ""))

    def test_bom_only_changes_source_columns_on_line_one(self) -> None:
        for newline in ("\n", "\r", "\r\n"):
            with self.subTest(newline=newline):
                self.write(f"\ufeff```text{newline}``` extra{newline}")
                expected = unclosed(1, 2, "document", 2) + fence_run(2, 1, 1)
                self.assertEqual(self.run_cli("example.md"), (1, expected, ""))

    def test_front_matter_keeps_source_lines(self) -> None:
        self.write("---\ntitle: Test\n---\n~~~text\nCode\n")
        self.assertEqual(
            self.run_cli("example.md"), (1, unclosed(4, 1, "document", 5, "tildes"), "")
        )

    def test_each_reading_and_each_possible_frontmatter_body_reaches_the_actual_model(self) -> None:
        """Observe all sixteen actual classifier calls for each of three source readings."""
        command = (
            "from collections import Counter\nfrom itertools import product\n"
            "import check_code_fences as checker\n"
            "original=checker.support.markdown_block_line_kinds\ncalls=[]\n"
            "def observe(lines,**options):\n"
            " start=next((i for i,line in enumerate(lines) if line),len(lines))\n"
            " calls.append((start,tuple(options[k] for k in ('footnotes','tables','github_items','uppercase_cdata'))))\n"
            " return original(lines,**options)\n"
            "checker.support.markdown_block_line_kinds=observe\n"
            "assert checker.find_fence_defects('---\\nvalue: ordinary\\n...\\ndifferent: literal\\n---\\nplain\\n','example.md')==[]\n"
            "assert Counter(start for start,_ in calls)=={0:16,3:16,5:16}\n"
            "for start in (0,3,5):\n"
            " assert {values for current,values in calls if current==start}==set(product((False,True),repeat=4))\n"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", command],
            cwd=self.scripts,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_table_and_cdata_alternative_readings_can_each_supply_a_real_finding(self) -> None:
        cases = (
            ("heading|other\n---|---\n<custom>\n```text\nCode\n", 4, 5),
            ("<![cdata[\n```text\nCode\n", 2, 3),
        )
        for source, line, end in cases:
            with self.subTest(source=source):
                self.write(source + "```\n")
                self.assertEqual(self.run_cli("example.md"), (0, "", ""))
                self.write(source)
                self.assertEqual(
                    self.run_cli("example.md"), (1, unclosed(line, 1, "document", end), "")
                )

    def test_tildes_and_container_prefix_content_runs_obey_the_same_rule(self) -> None:
        for newline in ("\n", "\r", "\r\n"):
            for interior in ("~~~ extra", "    ~~~", "\t~~~", " >\t~~~"):
                with self.subTest(newline=newline, interior=interior):
                    self.write(f"~~~~text{newline}{interior}{newline}~~~~ \t{newline}")
                    self.assertEqual(self.run_cli("example.md"), (0, "", ""))
                    self.write(f"~~~text{newline}{interior}{newline}~~~{newline}")
                    code, out, err = self.run_cli("example.md")
                    self.assertEqual((code, err), (1, ""))
                    self.assertEqual(len(out.splitlines()), 1)
                    self.assertIn(
                        "starts with 3 tildes, at least as many as the opening fence", out
                    )

    def test_long_container_label_and_html_lines_keep_the_bounded_file_route(self) -> None:
        """Use real long lines below the byte limit; each child retains its time bound."""
        prefix = "> " * 3000
        label = "label" * 2000
        cases = (
            f"{prefix}```text\n{prefix}Code\n{prefix}```\n",
            "<custom " + 'name="value" ' * 2000 + ">\n```text\nCode\n",
            f"[^{label}]: ```text\n    Code\n    ```\n",
        )
        for source in cases:
            with self.subTest(length=len(source)):
                self.write(source)
                self.assertEqual(self.run_cli("example.md"), (0, "", ""))

    def test_byte_limit_and_utf8_errors_are_distinct_and_keep_processing(self) -> None:
        self.write(b" " * 1_048_576, "limit.md")
        self.write(b" " * 1_048_576 + b"\xff", "large.md")
        self.write(b"Valid\n\xff", "invalid.md")
        self.write("```text\n")
        self.assertEqual(self.run_cli("limit.md"), (0, "", ""))
        expected = (
            "large.md: the file is larger than the 1048576-byte limit of the check; "
            "split it into smaller files.\n"
            "invalid.md: unable to read file (UnicodeDecodeError: not valid UTF-8 at byte offset 6)\n"
        )
        self.assertEqual(
            self.run_cli("large.md", "invalid.md", "example.md", "example.md"),
            (1, unclosed(1, 1, "document", 1) * 2, expected),
        )

    def test_model_recovery(self) -> None:
        """Control first: run with no files before removing only the copied model."""
        self.assertEqual(self.run_cli(), (1, "", USAGE))
        self.write("```text\n")
        self.assertEqual(self.run_cli("example.md"), (1, unclosed(1, 1, "document", 1), ""))
        (self.scripts / MODEL).unlink()
        self.assertEqual(self.run_cli("example.md"), (1, "", MODEL_ERROR))
        result = subprocess.run(
            (sys.executable, "-B", "-c", "import check_code_fences"),
            cwd=self.scripts,
            env=self.env,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn(
            "ModuleNotFoundError: No module named 'instruction_contract_support'",
            result.stderr,
        )

    def test_missing_pyyaml_uses_exact_versioned_recovery(self) -> None:
        """Control first: check a closed file before disabling site packages."""
        self.write("```text\n```\n")
        self.assertEqual(self.run_cli("example.md"), (0, "", ""))
        self.write("```text\n")
        code, stdout, stderr = self.run_cli("example.md", interpreter_flags=("-S",))
        self.assertEqual((code, stdout, stderr), (1, "", self.package_error()))
        failure = self.normal_import_failure(interpreter_flags=("-S",))
        self.assertEqual((failure["type"], failure["name"]), ("ModuleNotFoundError", "yaml"))
        self.write("```text\n```\n")
        self.assertEqual(self.run_cli("example.md"), (0, "", ""))
        self.write("```text\n")
        self.assertEqual(self.run_cli("example.md"), (1, unclosed(1, 1, "document", 1), ""))

    def test_package_guard_preserves_other_names_plain_import_and_initialization_errors(
        self,
    ) -> None:
        """Control first: dependencies and a real closed file work before a copied yaml stub."""
        self.write("```text\n```\n")
        self.assertEqual(self.run_cli("example.md"), (0, "", ""))
        stub = self.scripts / "yaml.py"
        cases = (
            (
                "raise ModuleNotFoundError('package component', name='yaml_component')\n",
                "ModuleNotFoundError",
                "yaml_component",
                "package component",
            ),
            (
                "raise ModuleNotFoundError('other guard name', name='instruction_contract_support')\n",
                "ModuleNotFoundError",
                "instruction_contract_support",
                "other guard name",
            ),
            (
                "raise ImportError('plain package import')\n",
                "ImportError",
                None,
                "plain package import",
            ),
            (
                "raise RuntimeError('package initialization')\n",
                "RuntimeError",
                None,
                "package initialization",
            ),
        )
        for source, kind, name, message in cases:
            with self.subTest(kind=kind, name=name):
                stub.write_text(source, encoding="utf-8")
                code, out, err = self.run_cli("example.md")
                self.assertEqual((code, out), (1, ""))
                self.assertIn("Traceback", err)
                self.assertIn(message, err)
                self.assertNotIn("The code fence check needs PyYAML", err)
                self.assertNotIn(MODEL_ERROR, err)
                self.assertEqual(
                    self.normal_import_failure(), {"type": kind, "name": name, "message": message}
                )
        stub.unlink()
        self.assertEqual(self.run_cli("example.md"), (0, "", ""))

    def test_missing_input_helper_fails_before_no_argument_and_model_recovery(self) -> None:
        """Control first: the actual no-file route works before removing only its helper."""
        self.assertEqual(self.run_cli(), (1, "", USAGE))
        (self.scripts / "markdown_explicit_files.py").unlink()
        code, out, err = self.run_cli()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("ModuleNotFoundError: No module named 'markdown_explicit_files'", err)
        self.assertIn("Traceback", err)
        self.assertNotIn(USAGE, err)
        self.assertNotIn("The code fence check needs PyYAML", err)
        self.assertNotIn(MODEL_ERROR, err)

    def test_source_model_dependency_failure_is_not_a_missing_facade_diagnosis(self) -> None:
        """Control first: a real file works before removing the copied model implementation."""
        self.write("```text\n```\n")
        self.assertEqual(self.run_cli("example.md"), (0, "", ""))
        (self.scripts / "markdown_source_blocks.py").unlink()
        code, out, err = self.run_cli("example.md")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("ModuleNotFoundError: No module named 'markdown_source_blocks'", err)
        self.assertIn("Traceback", err)
        self.assertNotIn(MODEL_ERROR, err)

    def test_same_root_names_are_literal_and_findings_preserve_repetition(self) -> None:
        for name in ("-literal.md", "[literal].markdown", "spaced name.MDC", "name-\u200b.md"):
            with self.subTest(name=name):
                self.write("```text\n", name)
                displayed = "name-\\u200b.md" if name == "name-\u200b.md" else name
                expected = unclosed(1, 1, "document", 1).replace("example.md:", displayed + ":", 1)
                self.assertEqual(self.run_cli(name, name), (1, expected * 2, ""))

    def test_single_bom_is_source_column_one_only_and_findings_remain_immutable(self) -> None:
        command = (
            "import json\nfrom dataclasses import FrozenInstanceError\n"
            "import check_code_fences as checker\n"
            "findings=checker.find_fence_defects('\\ufeff```text\\n``` extra\\n','example.md')\n"
            "assert [(f.line,f.column,f.kind) for f in findings]==[(1,2,'unclosed'),(2,1,'fence-run')]\n"
            "try:\n findings[0].column=1\n"
            "except FrozenInstanceError:\n print('immutable source coordinates')\n"
            "else:\n raise AssertionError('mutable finding')\n"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", command],
            cwd=self.scripts,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (0, "immutable source coordinates\n", ""),
        )

    def test_both_source_model_import_orders_work_with_current_legacy_apis(self) -> None:
        for order in (
            ("instruction_contract_support", "markdown_source_blocks"),
            ("markdown_source_blocks", "instruction_contract_support"),
        ):
            with self.subTest(order=order):
                command = f"import {order[0]}\nimport {order[1]}\n" + (
                    "import instruction_contract_support as support\n"
                    "assert support.markdown_front_matter_ends(['---','key: value','---'])==(3,)\n"
                    "opens={}; closes=set(); containers={}\n"
                    "assert support.markdown_block_line_kinds(['```text','code','```'],fence_infos=opens,fence_closes=closes,fence_containers=containers)==['fenced-code']*3\n"
                    "assert opens=={0:'text'} and closes=={2} and containers=={0:'document'}\n"
                    "assert support.markdown_line_states(['\\ufeff```text','code','```'],fence_context='markdown',consume_initial_bom=True)[0].is_fenced\n"
                )
                result = subprocess.run(
                    [sys.executable, "-B", "-c", command],
                    cwd=self.scripts,
                    env=self.env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                    check=False,
                )
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_native_git_checks_explicit_tracked_untracked_ignored_and_force_added_files(
        self,
    ) -> None:
        self.git("init", "-q")
        (self.root / ".gitignore").write_text("ignored.md\nforce.md\n", encoding="utf-8")
        names = ("tracked.md", "untracked.md", "ignored.md", "force.md")
        for name in names:
            self.write("~~~text\n", name)
        self.git("add", "--", "tracked.md")
        self.git("add", "-f", "--", "force.md")
        expected = "".join(
            unclosed(1, 1, "document", 1, "tildes").replace("example.md:", name + ":", 1)
            for name in names
        )
        self.assertEqual(self.run_cli(*names), (1, expected, ""))
        self.assertTrue(all((self.root / name).read_bytes() == b"~~~text\n" for name in names))

    def test_native_pending_index_and_regular_type_change_use_actual_git_semantics(self) -> None:
        """Control first: the default regular stage reads the same unclosed file."""
        self.git("init", "-q")
        self.write("```text\n")
        self.git("add", "--", "example.md")
        self.assertEqual(self.run_cli("example.md"), (1, unclosed(1, 1, "document", 1), ""))
        pending = self.root / ".git" / "next-index-357.lock"
        oid = self.git("hash-object", "-w", "--stdin", content=b"```text\n").decode().strip()
        self.git("read-tree", "--empty", index=pending)
        self.git("update-index", "--add", "--cacheinfo", f"120000,{oid},example.md", index=pending)
        self.git("config", "core.symlinks", "false")
        self.env["GIT_INDEX_FILE"] = str(pending)
        skip = "example.md: skipped checkout placeholder (Git index symbolic link)\n"
        self.assertEqual(self.run_cli("example.md", "example.md"), (0, "", skip * 2))
        self.assertEqual((self.root / "example.md").read_bytes(), b"```text\n")
        entered = self.root / "entered"
        entered.mkdir()
        self.env["GIT_INDEX_FILE"] = "../.git/next-index-357.lock"
        self.assertEqual(self.run_cli("example.md", cwd=entered), (0, "", skip))
        self.git("config", "core.symlinks", "true")
        self.assertEqual(
            self.run_cli("example.md", cwd=entered), (1, unclosed(1, 1, "document", 1), "")
        )
        del self.env["GIT_INDEX_FILE"]
        self.assertEqual(self.run_cli("example.md"), (1, unclosed(1, 1, "document", 1), ""))

    def test_native_corrupt_index_keeps_known_argument_error_and_reads_no_content(self) -> None:
        self.git("init", "-q")
        self.write("```text\n")
        self.git("add", "--", "example.md")
        self.assertEqual(self.run_cli("example.md"), (1, unclosed(1, 1, "document", 1), ""))
        (self.root / ".git/index").write_bytes(b"controlled malformed index")
        code, out, err = self.run_cli("missing.md", "example.md")
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("missing.md: no filesystem entry (component missing.md)\n"))
        self.assertIn("Unable to classify explicit Markdown files: Git exited with status", err)

    def test_native_source_archive_does_not_borrow_parent_index(self) -> None:
        self.git("init", "-q")
        self.git("config", "core.symlinks", "false")
        archive = self.root / "archive"
        copied = archive / ".github/scripts"
        shutil.copytree(self.scripts, copied)
        (archive / "example.md").write_bytes(b"```text\n")
        oid = self.git("hash-object", "-w", "--stdin", content=b"```text\n").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", f"120000,{oid},archive/example.md")
        result = subprocess.run(
            [sys.executable, "-B", str(copied / CHECKER), "example.md"],
            cwd=archive,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (1, unclosed(1, 1, "document", 1), ""),
        )

    def test_native_symbolic_link_is_refused_without_changing_the_target(self) -> None:
        self.write("```text\n")
        link = self.root / "linked.md"
        try:
            link.symlink_to(self.root / "example.md")
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Native symbolic link creation is unavailable: {type(error).__name__}")
        self.assertTrue(link.is_symlink())
        code, out, err = self.run_cli("linked.md")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("symbolic links and junctions are not allowed", err)
        self.assertEqual((self.root / "example.md").read_bytes(), b"```text\n")

    def test_quote_prefix_space_does_not_consume_fence_indentation(self) -> None:
        """Control first: keep three indentation columns after the quote prefix."""
        self.write("> ```text\n> Code\n>    ```\n")
        self.assertEqual(self.run_cli("example.md"), (0, "", ""))
        self.write("> ```text\n> Code\n>     ```\n> ```\n")
        self.assertEqual(self.run_cli("example.md"), (1, fence_run(3, 7, 1), ""))

    def test_first_reading_wins_and_fence_run_sorts_before_unclosed(self) -> None:
        # With footnotes enabled, line 2 ends the list. The fence on line 3
        # then reaches line 4. Without footnotes line 3 stays in the list, so
        # line 4 opens its own fence and has both kinds of findings.
        self.write("- Item\n[^1]: Note.\n  ```\n```x\n")
        expected = (
            unclosed(3, 3, "document", 4) + fence_run(4, 1, 3) + unclosed(4, 1, "document", 4)
        )
        self.assertEqual(self.run_cli("example.md"), (1, expected, ""))

    def test_aggregation_and_bom_mutations_fail_the_exact_output_controls(self) -> None:
        """Control first: preserve each exact output before one independent source mutation."""
        checker = self.scripts / CHECKER
        original = checker.read_text(encoding="utf-8")
        aggregation = "- Item\n[^1]: Note.\n  ```\n```x\n"
        aggregation_output = (
            unclosed(3, 3, "document", 4) + fence_run(4, 1, 3) + unclosed(4, 1, "document", 4)
        )
        bom = "\ufeff```text\n``` extra\n"
        bom_output = unclosed(1, 2, "document", 2) + fence_run(2, 1, 1)
        mutations = (
            (
                aggregation,
                aggregation_output,
                "key = (finding.line, column, finding.kind)",
                "key = (finding.line,)",
            ),
            (
                aggregation,
                aggregation_output,
                "found.setdefault(key, replace(finding, column=column))",
                "found[key] = replace(finding, column=column)",
            ),
            (
                aggregation,
                aggregation_output,
                "sorted(found)",
                "sorted(found, key=lambda key: (key[0], key[1], key[2] == FENCE_RUN))",
            ),
            (
                bom,
                bom_output,
                "column = finding.column + (bom_columns if finding.line == 1 else 0)",
                "column = finding.column",
            ),
            (
                bom,
                bom_output,
                "column = finding.column + (bom_columns if finding.line == 1 else 0)",
                "column = finding.column + bom_columns",
            ),
            (
                bom,
                bom_output,
                "found.setdefault(key, replace(finding, column=column))",
                "found.setdefault(key, finding)",
            ),
        )
        for content, expected, before, after in mutations:
            with self.subTest(mutation=after):
                checker.write_text(original, encoding="utf-8")
                self.write(content)
                self.assertEqual(self.run_cli("example.md"), (1, expected, ""))
                self.assertEqual(original.count(before), 1)
                checker.write_text(original.replace(before, after), encoding="utf-8")
                code, out, err = self.run_cli("example.md")
                self.assertEqual((code, err), (1, ""))
                with self.assertRaises(AssertionError):
                    self.assertEqual(out, expected)
        checker.write_text(original, encoding="utf-8")

    def test_removed_model_guard_fails_the_exact_recovery_control(self) -> None:
        """Control first: remove only the copied model, then disable its diagnostic guard."""
        self.assertEqual(self.run_cli(), (1, "", USAGE))
        self.write("```text\n")
        (self.scripts / MODEL).unlink()
        self.assertEqual(self.run_cli("example.md"), (1, "", MODEL_ERROR))
        checker = self.scripts / CHECKER
        original = checker.read_text(encoding="utf-8")
        guard = 'if __name__ != "__main__" or error.name != "instruction_contract_support":'
        self.assertEqual(original.count(guard), 1)
        checker.write_text(original.replace(guard, "if True:"), encoding="utf-8")
        result = self.run_cli("example.md")
        self.assertIn("ModuleNotFoundError", result[2])
        with self.assertRaises(AssertionError):
            self.assertEqual(result, (1, "", MODEL_ERROR))

    def test_each_startup_guard_main_discriminator_has_its_own_negative_control(self) -> None:
        """Control first: preserve normal imports before removing one main-name discriminator."""
        checker = self.scripts / CHECKER
        original = checker.read_text(encoding="utf-8")
        for missing, flags in (("yaml", ("-S",)), ("instruction_contract_support", ())):
            with self.subTest(missing=missing):
                checker.write_text(original, encoding="utf-8")
                if missing == "instruction_contract_support":
                    (self.scripts / MODEL).unlink()
                failure = self.normal_import_failure(interpreter_flags=flags)
                self.assertEqual(
                    (failure["type"], failure["name"]), ("ModuleNotFoundError", missing)
                )
                guard = f'if __name__ != "__main__" or error.name != "{missing}":'
                self.assertEqual(original.count(guard), 1)
                checker.write_text(
                    original.replace(guard, f'if error.name != "{missing}":'), encoding="utf-8"
                )
                with self.assertRaises(AssertionError):
                    self.normal_import_failure(interpreter_flags=flags)
        checker.write_text(original, encoding="utf-8")

    def test_each_startup_guard_missing_name_discriminator_has_a_negative_control(self) -> None:
        """Control first: preserve transitive errors before removing one missing-name discriminator."""
        checker = self.scripts / CHECKER
        original = checker.read_text(encoding="utf-8")
        self.write("```text\n``\n")
        for imported, missing in (
            ("yaml", "package_component"),
            ("instruction_contract_support", "yaml"),
        ):
            with self.subTest(imported=imported):
                checker.write_text(original, encoding="utf-8")
                stub = self.scripts / f"{imported}.py"
                saved = stub.read_bytes() if stub.is_file() else None
                try:
                    stub.write_text(
                        f"raise ModuleNotFoundError('transitive component', name='{missing}')\n",
                        encoding="utf-8",
                    )
                    baseline = self.run_cli("example.md")
                    self.assertEqual((baseline[0], baseline[1]), (1, ""))
                    self.assertIn("Traceback", baseline[2])
                    failure = self.normal_import_failure()
                    self.assertEqual(
                        (failure["type"], failure["name"]), ("ModuleNotFoundError", missing)
                    )
                    guard = f'if __name__ != "__main__" or error.name != "{imported}":'
                    self.assertEqual(original.count(guard), 1)
                    checker.write_text(
                        original.replace(guard, 'if __name__ != "__main__":'), encoding="utf-8"
                    )
                    mutated = self.run_cli("example.md")
                    self.assertEqual((mutated[0], mutated[1]), (1, ""))
                    self.assertNotIn("Traceback", mutated[2])
                    with self.assertRaises(AssertionError):
                        self.assertEqual(mutated, baseline)
                finally:
                    if saved is None:
                        stub.unlink()
                    else:
                        stub.write_bytes(saved)
        checker.write_text(original, encoding="utf-8")

    def test_package_version_and_command_drift_fail_independent_recovery_assertions(self) -> None:
        """Control first: require the exact versioned recovery before each isolated drift."""
        checker = self.scripts / CHECKER
        original = checker.read_text(encoding="utf-8")
        mutations = (
            (
                'MANUAL_PYYAML_REQUIREMENT = "PyYAML>=6.0.3"',
                'MANUAL_PYYAML_REQUIREMENT = "PyYAML>=6.0.2"',
            ),
            (
                'f"The code fence check needs {MANUAL_PYYAML_REQUIREMENT} (import name yaml). "',
                '"The code fence check needs PyYAML (import name yaml). "',
            ),
            (
                "install_command = yaml_install_command()",
                "install_command = 'python -m pip install PyYAML'",
            ),
        )
        self.write("```text\n")
        for before, after in mutations:
            with self.subTest(mutation=after):
                checker.write_text(original, encoding="utf-8")
                self.assertEqual(
                    self.run_cli("example.md", interpreter_flags=("-S",)),
                    (1, "", self.package_error()),
                )
                self.assertEqual(original.count(before), 1)
                checker.write_text(original.replace(before, after), encoding="utf-8")
                result = self.run_cli("example.md", interpreter_flags=("-S",))
                self.assertEqual((result[0], result[1]), (1, ""))
                self.assertNotIn("Traceback", result[2])
                with self.assertRaises(AssertionError):
                    self.assertEqual(result[2], self.package_error())
        checker.write_text(original, encoding="utf-8")

    def installation_command(self, executable: str) -> str:
        """Render a command in a child without changing this test runner's interpreter."""
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "import sys,check_code_fences as checker; sys.executable=sys.argv[1]; print(checker.yaml_install_command())",
                executable,
            ],
            cwd=self.scripts,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertTrue(result.stdout.isascii())
        return result.stdout.removesuffix("\n")

    def windows_recorder(self, shell: str) -> Path:
        """Compile an owned argv-only executable without an installer or extra package."""
        source = self.root / "recorder.cs"
        source.write_text(
            "using System; using System.Text;\n"
            "public static class FenceRecorder {\n"
            " public static int Main() {\n"
            "  string[] arguments = Environment.GetCommandLineArgs();\n"
            '  StringBuilder output = new StringBuilder("[");\n'
            "  for (int i = 0; i < arguments.Length; i++) {\n"
            "   if (i != 0) output.Append(','); output.Append('[');\n"
            "   for (int j = 0; j < arguments[i].Length; j++) {\n"
            "    if (j != 0) output.Append(','); output.Append((int)arguments[i][j]);\n"
            "   } output.Append(']');\n"
            "  } output.Append(']'); Console.WriteLine(output.ToString());\n"
            '  Console.Error.WriteLine("FENCE-RECORDER-STDERR");\n'
            '  return Environment.GetEnvironmentVariable("FENCE_RECORDER_EXIT") == "7" ? 7 : 0;\n'
            " }\n}\n",
            encoding="utf-8",
        )
        executable = self.root / "recorder.exe"
        source_literal = str(source).replace("'", "''")
        executable_literal = str(executable).replace("'", "''")
        program = (
            f"$ErrorActionPreference='Stop'; Add-Type -Path '{source_literal}' "
            f"-OutputAssembly '{executable_literal}' -OutputType ConsoleApplication"
        )
        result = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", program],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(executable.is_file())
        return executable

    def run_windows_install_command(
        self, shell: str, selected: Path, exit_code: int = 0
    ) -> subprocess.CompletedProcess[str]:
        """Run the copied remedy and expose its actual child status to this harness."""
        command = self.installation_command(str(selected))
        environment = self.env | {"FENCE_RECORDER_EXIT": str(exit_code)}
        program = (
            "$ErrorActionPreference='Stop'; $global:LASTEXITCODE=97; try { "
            + command
            + " } catch { exit $global:LASTEXITCODE }; exit $global:LASTEXITCODE"
        )
        return subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", program],
            cwd=self.root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )

    def assert_windows_recorder(
        self, result: subprocess.CompletedProcess[str], selected: Path, exit_code: int
    ) -> None:
        """Check the exact binary, fixed argv, two inherited streams and child status."""
        self.assertEqual(result.returncode, exit_code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "FENCE-RECORDER-STDERR\n")
        encoded: list[list[int]] = json.loads(result.stdout)
        actual = [
            b"".join(unit.to_bytes(2, "little") for unit in value).decode(
                "utf-16-le", "surrogatepass"
            )
            for value in encoded
        ]
        self.assertEqual(actual, [str(selected), "-m", "pip", "install", "PyYAML>=6.0.3"])

    def windows_installation_controls(self, shell: str, *, mutation: bool) -> None:
        """Control first: ordinary selection precedes native confusable-path contrasts."""
        # Windows PowerShell's compiler emits an executable usable by both engines.
        compiler = shutil.which("powershell.exe")
        self.assertIsNotNone(compiler, "Windows PowerShell is required for the native fixture")
        recorder = self.windows_recorder(str(compiler))
        names = (
            "ordinary.exe",
            "[abc].exe",
            "tick`plain.exe",
            "selected-\U0001f642-[abc].exe",
            "selected-'$`;.exe",
            "[dir]/selected.exe",
        )
        for name in (
            "a.exe",
            "tickplain.exe",
            "selected-\U0001f642-a.exe",
            "d.exe",
            "d/selected.exe",
        ):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(recorder, target)
        for name in names:
            selected = self.root / name
            selected.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(recorder, selected)
            for exit_code in (0, 7):
                with self.subTest(shell=shell, name=ascii(name), exit_code=exit_code):
                    result = self.run_windows_install_command(shell, selected, exit_code)
                    self.assert_windows_recorder(result, selected, exit_code)
                    self.assertFalse((self.root / "injected").exists())
        missing = self.root / "[de].exe"
        result = self.run_windows_install_command(shell, missing)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("FENCE-RECORDER-STDERR", result.stderr)
        if mutation:
            checker = self.scripts / CHECKER
            original = checker.read_text(encoding="utf-8")
            predicate = (
                'if os.name == "nt" and any(character in "*?[]`" for character in sys.executable):'
            )
            self.assertEqual(original.count(predicate), 1)
            try:
                checker.write_text(original.replace(predicate, "if False:"), encoding="utf-8")
                selected = self.root / "[abc].exe"
                result = self.run_windows_install_command(shell, selected)
                self.assertEqual(result.returncode, 0, result.stderr)
                with self.assertRaises(AssertionError):
                    self.assert_windows_recorder(result, selected, 0)
            finally:
                checker.write_text(original, encoding="utf-8")

    @unittest.skipUnless(os.name == "nt", "Requires native Windows executable lookup")
    def test_windows_powershell_selects_exact_native_executable(self) -> None:
        """Require the built-in Windows engine, including the lookup-bypass counterexample."""
        shell = shutil.which("powershell.exe")
        self.assertIsNotNone(shell, "Windows PowerShell is required for its command contract")
        self.windows_installation_controls(str(shell), mutation=True)

    @unittest.skipUnless(os.name == "nt", "Requires native Windows executable lookup")
    def test_powershell_core_selects_exact_native_executable(self) -> None:
        """Qualify Core separately when that optional engine is installed."""
        shell = shutil.which("pwsh.exe")
        if shell is None:
            self.skipTest("Optional PowerShell Core is unavailable")
        self.windows_installation_controls(shell, mutation=False)

    @unittest.skipIf(os.name == "nt", "Requires native POSIX executable lookup")
    def test_installation_command_preserves_native_executable_and_arguments(self) -> None:
        """Control first: execute ordinary selection before unusual native pathname controls."""
        shell = shutil.which("sh")
        self.assertIsNotNone(shell, "A native POSIX shell is required for its command contract")
        (self.root / "pip.py").write_text(
            "import json,sys\nprint(json.dumps({'executable':sys.executable,'argv':sys.argv[1:]}))\n",
            encoding="utf-8",
        )
        for name in (
            "ordinary-python",
            "python\nname",
            "python-\U0001f642\n",
            "python-$(touch injected)",
        ):
            with self.subTest(name=ascii(name)):
                selected = self.root / name
                selected.symlink_to(sys.executable)
                command = self.installation_command(str(selected))
                result = subprocess.run(
                    [str(shell), "-c", command],
                    cwd=self.root,
                    env=self.env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                    check=False,
                )
                self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
                self.assertEqual(
                    json.loads(result.stdout),
                    {"executable": str(selected), "argv": ["install", "PyYAML>=6.0.3"]},
                )
                self.assertFalse((self.root / "injected").exists())

    def unknown_executable_error(self) -> str:
        """State the full independent recovery oracle for documented unknown path values."""
        arguments = (
            "'-m' 'pip' 'install' 'PyYAML>=6.0.3'"
            if os.name == "nt"
            else "-m pip install 'PyYAML>=6.0.3'"
        )
        shell = "PowerShell" if os.name == "nt" else "POSIX shell"
        return (
            f"The code fence check needs PyYAML>=6.0.3 (import name yaml). "
            f"Python did not report its executable path (sys.executable is unavailable). "
            f"Select the verified absolute Python path for this environment and relaunch "
            f"the checker to obtain a complete command. "
            f"Pass these {shell} arguments to that path: {arguments}. "
            f"For an externally managed interpreter, use a virtual environment and its Python "
            f"for installation and checking. If retained, the check-code-fences hook installs "
            f"its configured version through pre-commit.\n"
        )

    def unknown_executable_cli(self, value: str | None) -> tuple[int, str, str]:
        """Use the actual startup guard and independently check the original exception cause."""
        program = (
            "import json,runpy,sys\n"
            "sys.executable=json.loads(sys.argv[1])\n"
            "try:\n runpy.run_path(sys.argv[2],run_name='__main__')\n"
            "except SystemExit as error:\n"
            " assert error.code == 1\n"
            " assert type(error.__cause__) is ModuleNotFoundError\n"
            " assert error.__cause__.name == 'yaml'\n"
            " raise\n"
        )
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-S",
                "-c",
                program,
                json.dumps(value),
                str(self.scripts / CHECKER),
            ],
            cwd=self.scripts,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        return result.returncode, result.stdout, result.stderr

    def test_documented_unknown_executable_preserves_recovery_and_import_boundary(self) -> None:
        """Control first: normal missing-yaml recovery precedes empty and None runtime values."""
        self.assertEqual(
            self.run_cli("example.md", interpreter_flags=("-S",)), (1, "", self.package_error())
        )
        for value in ("", None):
            with self.subTest(value=value):
                self.assertEqual(
                    self.unknown_executable_cli(value), (1, "", self.unknown_executable_error())
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-S",
                        "-c",
                        "import json,sys; sys.executable=json.loads(sys.argv[1]); import check_code_fences",
                        json.dumps(value),
                    ],
                    cwd=self.scripts,
                    env=self.env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                    check=False,
                )
                self.assertEqual((result.returncode, result.stdout), (1, ""))
                self.assertIn("ModuleNotFoundError: No module named 'yaml'", result.stderr)
                self.assertNotIn("The code fence check needs", result.stderr)

    def test_unknown_executable_guard_removal_fails_independent_recovery_oracle(self) -> None:
        """Control first: the exact safe message must pass before its path guard is removed."""
        checker = self.scripts / CHECKER
        original = checker.read_text(encoding="utf-8")
        guard = "if not sys.executable:"
        self.assertEqual(original.count(guard), 1)
        for value in ("", None):
            with self.subTest(value=value):
                checker.write_text(original, encoding="utf-8")
                self.assertEqual(
                    self.unknown_executable_cli(value), (1, "", self.unknown_executable_error())
                )
                try:
                    checker.write_text(original.replace(guard, "if False:"), encoding="utf-8")
                    result = self.unknown_executable_cli(value)
                    self.assertEqual((result[0], result[1]), (1, ""))
                    with self.assertRaises(AssertionError):
                        self.assertEqual(result[2], self.unknown_executable_error())
                finally:
                    checker.write_text(original, encoding="utf-8")

    def test_missing_yaml_with_unusual_interpreter_has_one_visible_stderr_line(self) -> None:
        """Control first: ordinary missing-package recovery precedes injected pathname representations."""
        self.assertEqual(
            self.run_cli("example.md", interpreter_flags=("-S",)), (1, "", self.package_error())
        )
        for executable in ("/selected/python\nname", "/selected/python-\U0001f642\n"):
            with self.subTest(executable=ascii(executable)):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-S",
                        "-c",
                        "import runpy,sys; sys.executable=sys.argv[1]; runpy.run_path(sys.argv[2],run_name='__main__')",
                        executable,
                        str(self.scripts / CHECKER),
                    ],
                    cwd=self.scripts,
                    env=self.env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                    check=False,
                )
                self.assertEqual((result.returncode, result.stdout), (1, ""))
                self.assertEqual(len(result.stderr.splitlines()), 1)
                self.assertTrue(result.stderr.isascii())
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn("PyYAML>=6.0.3 (import name yaml)", result.stderr)

    def test_transitive_and_initialization_failures_stay_at_the_model_boundary(self) -> None:
        self.assertEqual(self.run_cli(), (1, "", USAGE))
        self.write("```text\n")
        model = self.scripts / MODEL
        failures = (
            ("raise ModuleNotFoundError('transitive yaml', name='yaml')\n", "transitive yaml"),
            ("import absent_model_component_for_test\n", "absent_model_component_for_test"),
            ("raise ImportError('plain import failure')\n", "ImportError: plain import failure"),
            (
                "raise RuntimeError('model initialization failure')\n",
                "RuntimeError: model initialization failure",
            ),
        )
        for source, error in failures:
            with self.subTest(error=error):
                model.write_text(source, encoding="utf-8")
                code, out, err = self.run_cli("example.md")
                self.assertEqual((code, out), (1, ""))
                self.assertIn("Traceback", err)
                self.assertIn(error, err)
                self.assertNotIn(MODEL_ERROR, err)
                self.assertNotIn("The code fence check needs PyYAML", err)


if __name__ == "__main__":
    print(f"Runtime Python: {sys.version.split()[0]}")
    print(f"Runtime PyYAML: {yaml.__version__}")
    unittest.main()
