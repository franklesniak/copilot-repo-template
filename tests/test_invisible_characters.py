"""Portable checks for the Markdown invisible-character detector."""

from __future__ import annotations

import ast
import errno
import hashlib
import io
import ntpath
import os
import shutil
import subprocess
import sys
import unicodedata
import unittest
from collections.abc import Callable, Iterator
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from check_invisible_characters import (  # noqa: E402
    UnicodePolicy,
    escape_filename,
    iter_findings,
    load_unicode_policy,
    scan_bytes,
)
from markdown_checked_files import (  # noqa: E402
    InputPathError,
    open_checked_file,
    resolve_input,
    same_checked_entry,
)
from markdown_explicit_files import check_files  # noqa: E402
from markdown_git_query import (  # noqa: E402
    find_git_program,
    git_environment,
    run_git_query,
    safe_index_prefix,
)
from markdown_git_records import (  # noqa: E402
    IndexEntry,
    IndexEntryCollector,
    MarkdownGitError,
    parse_worktree_status,
)
from markdown_git_worktree import (  # noqa: E402
    choose_inherited_index,
    decode_git_absolute_path,
)


def _parse_index_entries(output: bytes) -> dict[bytes, list[IndexEntry]]:
    collector = IndexEntryCollector(lambda _: True)
    collector.receive(output)
    return collector.finish()


class ContentPolicyTests(unittest.TestCase):
    """Verify character classes, exceptions, coordinates, and diagnostics."""

    policy: ClassVar[UnicodePolicy]

    @classmethod
    def setUpClass(cls) -> None:
        cls.policy = load_unicode_policy()

    def test_pinned_tables_have_exact_membership(self) -> None:
        tree = ast.parse((SCRIPTS / "invisible_unicode_data.py").read_text(encoding="utf-8"))
        table = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        }
        expected = {
            point
            for lower, upper in table["DEFAULT_IGNORABLE_RANGES"]
            for point in range(lower, upper + 1)
        }
        self.assertEqual(table["UNICODE_VERSION"], "17.0.0")
        self.assertEqual(table["EMOJI_VERSION"], "17.0")
        self.assertEqual(len(expected), 4174)
        for point in expected:
            self.assertTrue(self.policy.is_default_ignorable(point), f"U+{point:04X}")
        for lower, upper in table["DEFAULT_IGNORABLE_RANGES"]:
            self.assertEqual(self.policy.is_default_ignorable(lower - 1), lower - 1 in expected)
            self.assertEqual(self.policy.is_default_ignorable(upper + 1), upper + 1 in expected)
        self.assertEqual(len(self.policy.emoji_bases), 207)
        self.assertEqual(self.policy.emoji_bases, frozenset(table["BASIC_EMOJI_FE0F_BASES"]))
        # This digest comes from an independent extraction of the two pinned
        # official source files, not from the production policy or generator.
        canonical = (
            "".join(
                f"{first:04X}..{last:04X}\n" for first, last in table["DEFAULT_IGNORABLE_RANGES"]
            )
            + "FE0F\n"
            + "".join(f"{point:04X}\n" for point in table["BASIC_EMOJI_FE0F_BASES"])
        )
        self.assertEqual(
            hashlib.sha256(canonical.encode("ascii")).hexdigest(),
            "8cf3f6b6acc91607816fb845d8787c61b32e80733bc3ad987bf6dbaee3ad2062",
        )

    def test_prohibited_category_and_property_controls(self) -> None:
        points = (
            0x202E,
            0x200B,
            0x0007,
            0xE000,
            0xF0000,
            0x2028,
            0x2029,
            0x0000,
            0x001B,
            0x0085,
            0x009B,
            0x200D,
            0xE0067,
            0xFEFF,
            0xFE0E,
            0xE0100,
            0x3164,
            0x2065,
        )
        for point in points:
            with self.subTest(point=f"U+{point:04X}"):
                char = chr(point)
                [finding] = iter_findings("X" + char + "Y", self.policy)
                self.assertEqual((finding.character, finding.line, finding.column), (char, 1, 2))
                self.assertEqual(finding.category, unicodedata.category(char))
        # Cf outside Default_Ignorable_Code_Point and a property-only unassigned
        # point distinguish the two independent rejection rules.
        category_findings = list(iter_findings("\u0600", self.policy))
        property_findings = list(iter_findings("\u2065", self.policy))
        self.assertEqual(len(category_findings), 1)
        self.assertEqual(len(property_findings), 1)
        category_only = category_findings[0]
        property_only = property_findings[0]
        self.assertFalse(category_only.property_only)
        self.assertTrue(property_only.property_only)

    def test_selectors_and_ordinary_markdown(self) -> None:
        accepted = (
            "",
            "\t\n\r",
            "caf\u00e9\u00a0e\u0301",
            "\U0001f600",
            "\u26a0\ufe0f",
            r"\u202E",
            "U+202E RIGHT-TO-LEFT OVERRIDE",
        )
        for value in accepted:
            with self.subTest(value=repr(value)):
                self.assertEqual(list(iter_findings(value, self.policy)), [])
        for value, column in (("\ufe0f", 1), ("\u26a0\ufe0f\ufe0f", 3), ("A\ufe0f", 2)):
            with self.subTest(value=repr(value)):
                observed = [(f.character, f.column) for f in iter_findings(value, self.policy)]
                self.assertEqual(observed, [("\ufe0f", column)])
        for base in self.policy.emoji_bases:
            self.assertEqual(list(iter_findings(chr(base) + "\ufe0f", self.policy)), [])

    def test_line_endings_and_code_point_columns(self) -> None:
        text = "X\r\n\U0001f600\u2028\u200b\u0085\u200b\v\u200b\rZ\n\u200b"
        observed = [(f.line, f.column) for f in iter_findings(text, self.policy)]
        self.assertEqual(observed, [(2, 2), (2, 3), (2, 4), (2, 5), (2, 6), (2, 7), (4, 1)])

    def test_diagnostic_display_and_bom_location(self) -> None:
        lines = list(
            scan_bytes("\ufeffX\ufeff\u2065".encode("utf-8"), "A\n\u0600\u2065.md", self.policy)
        )
        self.assertEqual(len(lines), 3)
        self.assertTrue(
            lines[0].startswith(
                r"A\u000A\u0600\u2065.md:1:1: invisible character U+FEFF ZERO WIDTH NO-BREAK SPACE (Unicode category Cf);"
            )
        )
        self.assertIn("UTF-8 without a byte order mark", lines[0])
        self.assertNotIn("UTF-8 without a byte order mark", lines[1])
        self.assertIn(
            "U+2065 (Unicode category Cn, no character name); Rejected by Default_Ignorable_Code_Point.",
            lines[2],
        )
        self.assertTrue(all(line.endswith("see that rule for details.") for line in lines))
        self.assertEqual(escape_filename("A\\B\U000e0100.md", self.policy), r"A\\B\U000E0100.md")

    def test_utf8_decoder_reports_first_zero_based_byte(self) -> None:
        for sample in (b"AB\xffX", b"AB\xed\xa0\x80X"):
            self.assertEqual(
                list(scan_bytes(sample, "A.md", self.policy)),
                (
                    ["A.md: invalid UTF-8 at byte offset 2: invalid continuation byte"]
                    if sample[2] == 0xED
                    else ["A.md: invalid UTF-8 at byte offset 2: invalid start byte"]
                ),
            )


class InitialResolutionTests(unittest.TestCase):
    """Check lexical and initial-status rules independently of file acquisition."""

    def test_literal_input_keeps_leading_hyphen(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            file = root / "-readme.md"
            file.write_bytes(b"ordinary text\n")
            checked = resolve_input("-readme.md", root)
            self.assertEqual(checked.parts, ("-readme.md",))
            self.assertEqual(checked.resolved, file)
            self.assertEqual(checked.status.st_size, len(b"ordinary text\n"))

    def test_lexical_refusal_precedes_filesystem_status(self) -> None:
        cases = {"": "empty filename", "../note.md": "parent traversal", "note.md/": "regular file"}
        if os.name == "nt":
            cases.update(
                {
                    r"\note.md": "rooted paths",
                    "C:docs/note.md": "drive-qualified paths",
                    "docs/D:/note.md": "drive-qualified components",
                    "notes/outline.md:alternate": "Windows-reserved name",
                    "docs/NUL.md": "Windows-reserved name",
                    "docs/spelling.": "Windows-reserved name",
                }
            )
        else:
            cases["/note.md"] = "absolute paths"
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            note = root / "note.md"
            note.write_bytes(b"ordinary text\n")
            with patch("markdown_checked_files.os.lstat", wraps=os.lstat) as lstat:
                self.assertEqual(resolve_input(note.name, root).resolved, note)
                lstat.assert_any_call(note)
                lstat.reset_mock()
                for argument, reason in cases.items():
                    with (
                        self.subTest(argument=argument),
                        self.assertRaisesRegex(InputPathError, reason),
                    ):
                        resolve_input(argument, root)
                lstat.assert_not_called()

    @unittest.skipIf(os.name == "nt", "these literal filenames require POSIX path syntax")
    def test_posix_addressable_names(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            for name in ("report:archive.md", "report.", "report "):
                with self.subTest(name=name):
                    (root / name).write_bytes(b"ordinary text\n")
                    self.assertEqual(resolve_input(name, root).resolved.name, name)

    def test_status_classification_is_confined_to_lstat(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            file = root / "ordinary.md"
            file.write_bytes(b"ordinary text\n")
            for reason in (
                FileNotFoundError(),
                NotADirectoryError(),
                ValueError(),
                OSError(errno.ELOOP, "link loop"),
                OSError(errno.ENAMETOOLONG, "long name"),
            ):
                with (
                    self.subTest(reason=type(reason).__name__),
                    patch("markdown_checked_files.os.lstat", side_effect=reason),
                    self.assertRaisesRegex(InputPathError, "no filesystem entry"),
                ):
                    resolve_input(file.name, root)
            access_refused = PermissionError(errno.EACCES, "access not available")
            with patch("markdown_checked_files.os.lstat", side_effect=access_refused):
                with self.assertRaises(PermissionError) as exc:
                    resolve_input(file.name, root)
                self.assertIs(exc.exception, access_refused)
            with (
                patch.object(Path, "resolve", side_effect=ValueError("post-status failure")),
                self.assertRaisesRegex(ValueError, "post-status failure"),
            ):
                resolve_input(file.name, root)

            class InvalidWindowsNameError(OSError):
                winerror = 123

            invalid_windows_name = InvalidWindowsNameError(errno.EINVAL, "invalid native name")
            with (
                patch("markdown_checked_files.os.lstat", side_effect=invalid_windows_name),
                self.assertRaisesRegex(InputPathError, "no filesystem entry"),
            ):
                resolve_input(file.name, root)
            for later in (
                FileNotFoundError("later lookup"),
                PermissionError(errno.EACCES, "later"),
            ):
                with (
                    self.subTest(later=type(later).__name__),
                    patch.object(Path, "is_junction", side_effect=later),
                    self.assertRaises(type(later)) as raised,
                ):
                    resolve_input(file.name, root)
                self.assertIs(raised.exception, later)

    def test_resolved_containment_is_checked_separately(self) -> None:
        with TemporaryDirectory() as temp:
            parent = Path(temp).resolve()
            root = parent / "checkout"
            root.mkdir()
            (root / "ordinary.md").write_bytes(b"ordinary text\n")
            resolved_elsewhere = parent / "separate.md"
            with (
                patch.object(Path, "resolve", return_value=resolved_elsewhere),
                self.assertRaisesRegex(InputPathError, "outside the trusted repository root"),
            ):
                resolve_input("ordinary.md", root)

    def test_windows_name_families_fail_before_any_status_lookup(self) -> None:
        # Controlled Windows lexical checks run on every host; native file and
        # junction acquisition is qualified separately on Windows.
        cases = (
            ("C:docs/a.md", "drive-qualified paths"),
            (r"C:\docs\a.md", "drive-qualified paths"),
            (r"\\server\share\a.md", "drive-qualified paths"),
            ("docs/D:/a.md", "drive-qualified components"),
            ("docs/D:a.md", "drive-qualified components"),
            (r"\docs\a.md", "rooted paths"),
            ("docs/a.md:stream", "Windows-reserved name"),
            ("docs/name:part.md", "Windows-reserved name"),
            ("docs/COM1.md", "Windows-reserved name"),
            ("docs/NUL.md", "Windows-reserved name"),
            ("docs/name.", "Windows-reserved name"),
            ("docs/name ", "Windows-reserved name"),
        )
        root = Path.cwd()
        with patch("markdown_checked_files.os") as controlled:
            controlled.name = "nt"
            for argument, reason in cases:
                with (
                    self.subTest(argument=argument),
                    self.assertRaisesRegex(InputPathError, reason),
                ):
                    resolve_input(argument, root)
            controlled.lstat.assert_not_called()
        with (
            patch("markdown_checked_files.os") as controlled,
            patch("markdown_checked_files.ntpath.isreserved", return_value=False),
        ):
            controlled.name = "nt"
            with self.assertRaisesRegex(InputPathError, "Windows-reserved name"):
                resolve_input("docs/name:stream.md", root)
            controlled.lstat.assert_not_called()

    @unittest.skipIf(os.name == "nt", "native FIFO inputs require POSIX")
    def test_fifo_refused_before_acquisition(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            make_fifo = getattr(os, "mkfifo", None)
            if not callable(make_fifo):
                self.skipTest("Native FIFO creation is unavailable")
            make_fifo(root / "pipe.md")
            with self.assertRaisesRegex(InputPathError, "regular file"):
                resolve_input("pipe.md", root)


class OpenedFileTests(unittest.TestCase):
    """Exercise the actual no-follow regular-file reader on the receiving platform."""

    def test_open_checked_nested_file(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            directory = root / "docs"
            directory.mkdir()
            content = b"ordinary Markdown\n"
            file = directory / "note-\U0001f600.md"
            file.write_bytes(content)
            checked = resolve_input(f"docs/{file.name}", root)
            with open_checked_file(root, checked) as reader:
                self.assertEqual(reader.read(), content)
            self.assertTrue(reader.closed)

    def test_acquisition_rejects_another_regular_file(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            addressed = root / "note.md"
            addressed.write_bytes(b"first ordinary note\n")
            checked = resolve_input(addressed.name, root)
            addressed.rename(root / "earlier.md")
            addressed.write_bytes(b"other ordinary note\n")
            with (
                self.assertRaisesRegex(InputPathError, "file changed"),
                open_checked_file(root, checked),
            ):
                self.fail("replacement was returned as the selected file")

    def test_native_file_and_directory_symlinks_are_refused_without_target_reads(self) -> None:
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            root = parent / "checkout"
            root.mkdir()
            for outside in (False, True):
                target = (parent if outside else root) / ("external" if outside else "internal")
                target.mkdir()
                content = b"unchanged target bytes\n"
                (target / "note.md").write_bytes(content)
                for directory in (False, True):
                    name = f"link-{outside}-{directory}"
                    link = root / name
                    try:
                        link.symlink_to(
                            target if directory else target / "note.md",
                            target_is_directory=directory,
                        )
                    except OSError as error:
                        if getattr(error, "winerror", None) == 1314 or error.errno in {
                            errno.EPERM,
                            errno.EACCES,
                            errno.ENOTSUP,
                        }:
                            self.skipTest(
                                f"Native symlink creation unavailable ({type(error).__name__})"
                            )
                        raise
                    self.assertTrue(link.is_symlink())
                    try:
                        with (
                            self.subTest(outside=outside, directory=directory),
                            self.assertRaisesRegex(
                                InputPathError, "symbolic links and junctions"
                            ) as raised,
                        ):
                            resolve_input(name + ("/note.md" if directory else ""), root)
                        self.assertEqual(raised.exception.component, name)
                    finally:
                        link.unlink()
                    self.assertEqual((target / "note.md").read_bytes(), content)

    @unittest.skipUnless(os.name == "nt", "native junctions require Windows")
    def test_native_junctions_are_verified_and_removed_without_touching_targets(self) -> None:
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            root = parent / "checkout"
            root.mkdir()
            for outside in (False, True):
                target = (parent if outside else root) / ("external" if outside else "internal")
                target.mkdir()
                content = b"unchanged junction target\n"
                (target / "note.md").write_bytes(content)
                junction = root / "junction"
                result = subprocess.run(
                    [
                        str(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"),
                        "/d",
                        "/c",
                        "mklink",
                        "/J",
                        str(junction),
                        str(target),
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(junction.is_junction(), "fixture must be a real native junction")
                try:
                    with (
                        self.subTest(outside=outside),
                        self.assertRaisesRegex(
                            InputPathError, "symbolic links and junctions"
                        ) as raised,
                    ):
                        resolve_input("junction/note.md", root)
                    self.assertEqual(raised.exception.component, "junction")
                finally:
                    junction.rmdir()
                self.assertTrue(target.is_dir())
                self.assertEqual((target / "note.md").read_bytes(), content)

    @unittest.skipIf(os.name == "nt", "descriptor-relative POSIX flags require POSIX")
    def test_missing_no_follow_flags_fail_before_any_open(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "note.md").write_bytes(b"ordinary\n")
            checked = resolve_input("note.md", root)
            with open_checked_file(root, checked) as reader:
                self.assertEqual(reader.read(), b"ordinary\n")
            for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"):
                with (
                    self.subTest(flag=flag),
                    patch.object(os, flag, None),
                    patch("markdown_checked_files.os.open") as opened,
                    self.assertRaisesRegex(
                        InputPathError, "no-follow file acquisition is unavailable"
                    ),
                    open_checked_file(root, checked),
                ):
                    self.fail("a missing required flag returned a content reader")
                opened.assert_not_called()


class GitRecordTests(unittest.TestCase):
    """Check complete typed inventories without normalizing the recorded names."""

    def test_staged_records_retain_names_and_all_stages(self) -> None:
        oid = b"1" * 40
        name = b"notes/ordinary\tline\nname.md"
        data = (
            b"120000 "
            + oid
            + b" 2\t"
            + name
            + b"\0"
            + b"100644 "
            + oid
            + b" 1\t"
            + name
            + b"\0"
            + b"100755 "
            + b"2" * 64
            + b" 0\tother.md\0"
        )
        result = _parse_index_entries(data)
        self.assertEqual(list(result), [name, b"other.md"])
        self.assertEqual([entry.stage for entry in result[name]], [2, 1])
        self.assertEqual([entry.is_symlink for entry in result[name]], [True, False])
        self.assertEqual(result[b"other.md"][0].object_id, b"2" * 64)

    def test_index_rejects_partial_and_invalid_records(self) -> None:
        oid = b"1" * 40
        records = (
            b"100644 " + oid + b" 0\tfile.md",
            b"100644 " + oid + b" 0\t\0",
            b"100644 " + oid + b" 4\tfile.md\0",
            b"100644 " + b"z" * 40 + b" 0\tfile.md\0",
        )
        for record in records:
            with self.subTest(record=record), self.assertRaises(MarkdownGitError):
                _parse_index_entries(record)
        self.assertEqual(_parse_index_entries(b""), {})

    def test_streamed_index_keeps_matching_stages_and_validates_unselected_records(self) -> None:
        oid = b"1" * 40
        first = b"120000 " + oid + b" 1\tmatch.md\0"
        second = b"100644 " + oid + b" 2\tmatch.md\0"
        unrelated = b"100644 " + oid + b" 0\tother.md\0"

        collector = IndexEntryCollector(lambda name: name == b"match.md")
        collector.receive(first[:-1])
        collector.receive(first[-1:] + unrelated + second[:5])
        collector.receive(second[5:])
        self.assertEqual(
            collector.finish(),
            {b"match.md": [IndexEntry(b"120000", oid, 1), IndexEntry(b"100644", oid, 2)]},
        )
        for suffix in (b"invalid\tother.md\0", unrelated[:-1]):
            with self.subTest(suffix=suffix):
                collector = IndexEntryCollector(lambda name: name == b"match.md")
                collector.receive(first + second)
                with self.assertRaisesRegex(MarkdownGitError, "malformed|unterminated"):
                    collector.receive(suffix)
                    collector.finish()

    def test_streamed_index_enforces_record_and_retained_selection_limits(self) -> None:
        record = b"100644 " + b"1" * 40 + b" 0\tfile.md\0"
        with patch("markdown_git_records.INDEX_RECORD_LIMIT", len(record) - 1):
            accepted = IndexEntryCollector(lambda _: True)
            accepted.receive(record)
            self.assertEqual(list(accepted.finish()), [b"file.md"])
            for extra in (b"", b"\0"):
                with self.subTest(extra=extra):
                    rejected = IndexEntryCollector(lambda _: False)
                    with self.assertRaisesRegex(MarkdownGitError, "record limit"):
                        rejected.receive(record[:-1] + b"x" + extra)
        with patch("markdown_git_records.INDEX_SELECTION_LIMIT", len(record)):
            selected = IndexEntryCollector(lambda _: True)
            selected.receive(record)
            self.assertEqual(len(selected.finish()[b"file.md"]), 1)
            with self.assertRaisesRegex(MarkdownGitError, "selection limit"):
                selected.receive(record)
            unselected = IndexEntryCollector(lambda _: False)
            unselected.receive(record + record)
            self.assertEqual(unselected.finish(), {})

    def test_type_changes_remain_visible_after_unmerged_status(self) -> None:
        self.assertEqual(
            parse_worktree_status(b"U\0file.md\0T\0file.md\0M\0other.md\0"),
            {b"file.md": [b"U", b"T"], b"other.md": [b"M"]},
        )
        for record in (b"T\0", b"T\0\0", b"M\0file.md", b"R100\0old.md\0new.md\0"):
            with self.subTest(record=record), self.assertRaises(MarkdownGitError):
                parse_worktree_status(record)
        self.assertEqual(parse_worktree_status(b""), {})

    def test_top_level_decode_preserves_one_delimiter_and_real_causes(self) -> None:
        for raw, fragment, advice in (
            (b"", "empty path", False),
            (b"relative/root\n", "relative path", True),
            (b"/root\0extra\n", "NUL", True),
        ):
            with self.subTest(raw=raw), self.assertRaises(MarkdownGitError) as raised:
                decode_git_absolute_path(raw, purpose="top-level discovery", top_level=True)
            self.assertIn(fragment, str(raised.exception))
            self.assertEqual("so check the git program on PATH" in str(raised.exception), advice)
        if os.name == "nt":
            with self.assertRaisesRegex(
                MarkdownGitError, "byte offset 3.*so check the git program"
            ):
                decode_git_absolute_path(
                    b"C:/\xff\n", purpose="top-level discovery", top_level=True
                )
        else:
            self.assertEqual(
                str(decode_git_absolute_path(b"/root\r\n\n", purpose="top-level discovery")),
                "/root\r\n",
            )

    def test_fsmonitor_override_has_an_independent_exact_value_control(self) -> None:
        root, program = Path.cwd(), Path(sys.executable)
        for version, selected in (
            (b"git version 2.56.1.windows.2\n", "false"),
            (b"git version 2.35.9\n", ""),
            (b"unrecognized version\n", ""),
            (b"git version 2.56.1\nextra output\n", ""),
        ):
            with self.subTest(version=version):
                with patch(
                    "markdown_git_query.run_git_query",
                    side_effect=[version, selected.encode() + b"\0"],
                ) as query:
                    expected = ["-c", f"core.fsmonitor={selected}"]
                    self.assertEqual(safe_index_prefix(program, root), expected)
                self.assertEqual(
                    query.call_args_list[1].args[2],
                    [*expected, "config", "-z", "--get", "core.fsmonitor"],
                )
                with (
                    patch("markdown_git_query.run_git_query", side_effect=[version, b"wrong\0"]),
                    self.assertRaisesRegex(MarkdownGitError, "verify.*fsmonitor"),
                ):
                    safe_index_prefix(program, root)

    def test_query_environment_discards_foreign_selectors_and_keeps_checked_index(self) -> None:
        with patch.dict(
            os.environ,
            {
                "GIT_DIR": "foreign",
                "GIT_WORK_TREE": "foreign",
                "GIT_INDEX_FILE": "foreign",
                "GIT_CONFIG_COUNT": "1",
                "GIT_ICASE_PATHSPECS": "1",
            },
        ):
            selected = Path.cwd() / "index"
            env = git_environment(selected)
        self.assertEqual(env["GIT_INDEX_FILE"], str(selected))
        self.assertEqual(env["GIT_LITERAL_PATHSPECS"], "1")
        self.assertEqual(env["GIT_OPTIONAL_LOCKS"], "0")
        self.assertNotIn("GIT_DIR", env)
        self.assertNotIn("GIT_WORK_TREE", env)
        self.assertNotIn("GIT_CONFIG_COUNT", env)
        self.assertNotIn("GIT_ICASE_PATHSPECS", env)

    def test_checked_index_names_types_and_direct_directory_identity(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            git_directory = root / "git-directory"
            git_directory.mkdir()
            for name in ("index", "index.lock", "next-index-123.lock"):
                selected = git_directory / name
                selected.write_bytes(b"fixture bytes")
                with self.subTest(name=name), patch.object(Path, "open") as reader:
                    self.assertEqual(
                        choose_inherited_index(f"git-directory/{name}", root, git_directory),
                        selected,
                    )
                reader.assert_not_called()
            for name in ("arbitrary-index", "next-index-x.lock"):
                (git_directory / name).write_bytes(b"fixture bytes")
                self.assertIsNone(
                    choose_inherited_index(str(git_directory / name), root, git_directory)
                )
            (git_directory / "next-index-124.lock").mkdir()
            self.assertIsNone(
                choose_inherited_index(
                    str(git_directory / "next-index-124.lock"), root, git_directory
                )
            )
            (root / "index").write_bytes(b"foreign index bytes")
            self.assertIsNone(choose_inherited_index(str(root / "index"), root, git_directory))

    def test_native_query_stream_status_and_time_bounds(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        self.assertEqual(
            run_git_query(
                program,
                root,
                ["-S", "-c", "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read()+b'ok')"],
            ),
            b"ok",
        )
        for stream in (1, 2):
            with (
                self.subTest(stream=stream),
                patch("markdown_git_query.GIT_OUTPUT_LIMIT", 1024),
                self.assertRaisesRegex(MarkdownGitError, "per-stream limit"),
            ):
                run_git_query(
                    program, root, ["-S", "-c", f"import os;os.write({stream},b'x'*4096)"]
                )
        with (
            patch("markdown_git_query.GIT_TIMEOUT_SECONDS", 0.2),
            self.assertRaisesRegex(MarkdownGitError, "timed out"),
        ):
            run_git_query(program, root, ["-S", "-c", "import time;time.sleep(2)"])
        with self.assertRaisesRegex(MarkdownGitError, "status 7.*native reason"):
            run_git_query(
                program,
                root,
                ["-S", "-c", "import sys;sys.stderr.write('native reason');sys.exit(7)"],
            )
        with self.assertRaisesRegex(MarkdownGitError, "diagnostic: warning"):
            run_git_query(
                program,
                root,
                ["-S", "-c", "import sys;sys.stderr.write('warning')"],
                reject_stderr=True,
            )

    def test_streamed_query_rejects_receiver_failures_and_failed_git(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        command = ["-S", "-c", "import sys;sys.stdout.buffer.write(b'output')"]
        received: list[bytes] = []
        result = run_git_query(program, root, command, receive_stdout=received.append)
        self.assertEqual((result, b"".join(received)), (b"", b"output"))

        def fail_receiver(_: bytes) -> None:
            raise ValueError("controlled receiver failure")

        with (
            patch("markdown_git_query.GIT_TIMEOUT_SECONDS", 5),
            self.assertRaisesRegex(MarkdownGitError, "receiver failed") as failure,
        ):
            run_git_query(
                program,
                root,
                [
                    "-S",
                    "-c",
                    (
                        "import sys,time;sys.stdout.buffer.write(b'x'*65536);"
                        "sys.stdout.flush();time.sleep(10)"
                    ),
                ],
                receive_stdout=fail_receiver,
            )
        self.assertIsInstance(failure.exception.__cause__, ValueError)
        with (
            patch("markdown_git_query.GIT_INDEX_OUTPUT_LIMIT", 5),
            self.assertRaisesRegex(MarkdownGitError, "ls-files exceeded"),
        ):
            run_git_query(program, root, command, receive_stdout=received.append)
        for suffix, message in (
            (";sys.exit(7)", "status 7"),
            (";sys.stderr.write('warning')", "diagnostic: warning"),
        ):
            with self.subTest(suffix=suffix), self.assertRaisesRegex(MarkdownGitError, message):
                run_git_query(
                    program,
                    root,
                    [*command[:-1], command[-1] + suffix],
                    receive_stdout=received.append,
                    reject_stderr=True,
                )

    def test_git_ownership_failure_reports_recovery_under_isolated_configuration(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        message = (
            "fatal: detected dubious ownership in repository at 'local-checkout'\n"
            "To add an exception, call:\n"
            "    git config --global --add safe.directory local-checkout\n"
        )
        with self.assertRaisesRegex(
            MarkdownGitError, "status 128 because of dubious ownership"
        ) as failure:
            run_git_query(
                program,
                root,
                ["-S", "-c", f"import sys;sys.stderr.write({message!r});sys.exit(128)"],
            )
        self.assertIn("disables global and system Git configuration", str(failure.exception))
        self.assertIn(
            "checkout Git accepts without a safe.directory exception", str(failure.exception)
        )
        self.assertNotIn("git config --global", str(failure.exception))


class ExplicitDispatchTests(unittest.TestCase):
    """Exercise literal argument order, native Git decisions, and archive behavior."""

    def _run(self, root: Path, arguments: list[str]) -> tuple[int, str, str]:
        policy = load_unicode_policy()
        stdout, stderr = io.StringIO(), io.StringIO()
        code = check_files(
            arguments,
            root,
            scan=lambda stream, path: scan_bytes(stream.read(), path, policy),
            display=lambda path: escape_filename(path, policy),
            stdout=stdout,
            stderr=stderr,
        )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_archive_checks_later_and_repeated_literal_arguments(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            (root / "-literal.md").write_bytes("\u200b\u200b".encode())
            (root / "later.md").write_bytes("\u200b".encode())
            with patch("markdown_git_worktree.find_git_program") as git:
                code, out, err = self._run(
                    root, ["-literal.md", "missing.md", "later.md", "-literal.md"]
                )
            git.assert_not_called()
            self.assertEqual(code, 1)
            self.assertEqual(
                [entry.split(": invisible character")[0] for entry in out.splitlines()],
                [
                    "-literal.md:1:1",
                    "-literal.md:1:2",
                    "later.md:1:1",
                    "-literal.md:1:1",
                    "-literal.md:1:2",
                ],
            )
            self.assertIn("missing.md: no filesystem entry", err)

    def test_native_cli_preserves_combined_output_order(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            target_scripts = root / ".github" / "scripts"
            target_scripts.mkdir(parents=True)
            for source in (
                SCRIPTS / "check_invisible_characters.py",
                SCRIPTS / "invisible_unicode_data.py",
                *SCRIPTS.glob("markdown_*.py"),
            ):
                shutil.copyfile(source, target_scripts / source.name)
            for filename in ("-first.md", "last.md"):
                (root / filename).write_bytes("\u200b".encode())
            result = subprocess.run(
                [
                    sys.executable,
                    "-S",
                    str(target_scripts / "check_invisible_characters.py"),
                    "-first.md",
                    "missing.md",
                    "last.md",
                ],
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            self.assertEqual(result.returncode, 1, result.stdout)
            lines = result.stdout.decode("utf-8").splitlines()
            self.assertEqual(
                [line.split(":", 1)[0] for line in lines],
                ["-first.md", "missing.md", "last.md"],
            )

    def test_fatal_git_failure_precedes_all_content_reads(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            (root / "eligible.md").write_bytes("\u200b".encode())
            with (
                patch(
                    "markdown_explicit_files.load_git_inventory",
                    side_effect=MarkdownGitError("test inventory failure"),
                ),
                patch("markdown_explicit_files.open_checked_file") as opened,
            ):
                code, out, err = self._run(root, ["first.md", "eligible.md", "last.md"])
            opened.assert_not_called()
            self.assertEqual((code, out), (1, ""))
            self.assertEqual(
                [line.split(":")[0] for line in err.splitlines()],
                [
                    "first.md",
                    "last.md",
                    "Unable to classify explicit Markdown files",
                ],
            )
            self.assertIn("test inventory failure", err)

    def test_missing_runtime_api_and_no_eligible_paths_do_not_query_git(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            with patch("markdown_explicit_files.load_git_inventory") as inventory:
                code, out, err = self._run(root, [])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("at least one filename", err)
                code, out, err = self._run(root, [""])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("empty filename", err)
                with (
                    patch.object(Path, "is_junction", None),
                    patch("markdown_explicit_files.resolve_input") as resolver,
                ):
                    code, out, err = self._run(root, ["other.md"])
                resolver.assert_not_called()
                self.assertEqual((code, out), (1, ""))
                self.assertIn("Path.is_junction and ntpath.isreserved", err)
            inventory.assert_not_called()

    def test_native_checked_index_placeholder_and_worktree_type_change(self) -> None:
        try:
            git_program = find_git_program()
        except MarkdownGitError:
            self.skipTest("Native Git is unavailable")
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()

            def git(*args: str, content: bytes | None = None) -> bytes:
                return subprocess.check_output(
                    [str(git_program), *args], cwd=root, env=git_environment(), input=content
                )

            git("init", "-q")
            git("config", "core.symlinks", "false")
            fixture = "\u200b.txt".encode()
            (root / "placeholder.md").write_bytes(fixture)
            oid = git("hash-object", "-w", "--stdin", content=fixture).decode().strip()
            git("update-index", "--add", "--cacheinfo", f"120000,{oid},placeholder.md")
            (root / "unrelated.md").write_text("ordinary\n", encoding="utf-8")
            git("add", "unrelated.md")
            with (
                patch("markdown_explicit_files.open_checked_file") as opened,
                patch("markdown_git_worktree.run_git_query", wraps=run_git_query) as query,
            ):
                code, out, err = self._run(root, ["placeholder.md"])
            opened.assert_not_called()
            native = [call for call in query.call_args_list if "diff-files" in call.args[2]]
            self.assertEqual(len(native), 1)
            self.assertFalse(any("core.symlinks=" in token for token in native[0].args[2]))
            self.assertEqual(native[0].kwargs["index"].name, "index")
            self.assertEqual((code, out), (0, ""))
            self.assertIn(
                "placeholder.md: skipped checkout placeholder (Git index symbolic link)", err
            )
            git("config", "core.symlinks", "true")
            with patch("markdown_git_worktree.run_git_query", wraps=run_git_query) as query:
                code, out, err = self._run(root, ["placeholder.md"])
            native = [call for call in query.call_args_list if "diff-files" in call.args[2]]
            self.assertEqual(len(native), 1)
            self.assertEqual(native[0].args[2][-2:], ["--", "placeholder.md"])
            self.assertIn("--no-renames", native[0].args[2])
            self.assertTrue(native[0].kwargs["reject_stderr"])
            self.assertEqual(native[0].kwargs["index"].name, "index")
            self.assertEqual((code, err), (1, ""))
            self.assertIn("placeholder.md:1:1: invisible character U+200B", out)

    def test_distinct_hardlink_has_its_own_directory_entry(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            original = root / "test-\u00df.md"
            alias = root / "test-ss.md"
            original.write_bytes(b"fixture\n")
            try:
                os.link(original, alias)
            except (FileExistsError, NotImplementedError) as error:
                self.skipTest(f"Native hardlink spelling unavailable ({type(error).__name__})")
            left, right = resolve_input(original.name, root), resolve_input(alias.name, root)
            self.assertTrue(os.path.samestat(left.status, right.status))
            self.assertFalse(same_checked_entry(root, left, right))

    def test_case_alias_matches_a_proved_native_entry(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            (root / "Stored").mkdir()
            (root / "Stored" / "Note.md").write_bytes(b"fixture\n")
            alias = "stored/note.md"
            if not (root / alias).is_file():
                self.skipTest("Native filesystem distinguishes these case spellings")
            original = resolve_input("Stored/Note.md", root)
            self.assertTrue(same_checked_entry(root, original, resolve_input(alias, root)))

    def test_all_stage_and_repeated_status_decisions_keep_independent_outcomes(self) -> None:
        oid = b"1" * 40
        cases: tuple[tuple[tuple[bytes, ...], dict[bytes, list[bytes]], bool], ...] = (
            ((b"120000", b"120000"), {}, True),
            ((b"120000", b"100644"), {}, False),
            ((b"100644", b"120000"), {}, False),
            ((b"120000", b"120000"), {b"note.md": [b"U", b"T"]}, False),
            ((b"120000", b"120000"), {b"note.md": [b"T", b"U"]}, False),
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "note.md").write_bytes("\u200b".encode())
            for modes, status, skip in cases:
                records = b"".join(
                    mode + b" " + oid + f" {stage}\tnote.md\0".encode()
                    for stage, mode in enumerate(modes, 1)
                )
                inventory = SimpleNamespace(
                    entries=_parse_index_entries(records),
                    worktree_status=lambda _, result=status: result,
                )
                with (
                    self.subTest(modes=modes, status=status),
                    patch("markdown_explicit_files.load_git_inventory", return_value=inventory),
                ):
                    code, out, err = self._run(root, ["note.md"])
                self.assertEqual(code, 0 if skip else 1)
                self.assertEqual("Git index symbolic link" in err, skip)
                self.assertEqual("invisible character U+200B" in out, not skip)

    def test_both_missing_api_controls_prevent_resolution_and_reading(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "note.md").write_bytes(b"ordinary text\n")
            self.assertEqual(self._run(root, ["note.md"]), (0, "", ""))
            for attribute in ("Path.is_junction", "ntpath.isreserved"):
                module, name = attribute.split(".")
                owner = Path if module == "Path" else ntpath
                with (
                    self.subTest(attribute=attribute),
                    patch.object(owner, name, None),
                    patch("markdown_explicit_files.resolve_input") as resolver,
                    patch("markdown_explicit_files.open_checked_file") as reader,
                ):
                    code, out, err = self._run(root, ["note.md"])
                resolver.assert_not_called()
                reader.assert_not_called()
                self.assertEqual((code, out), (1, ""))
                self.assertIn("Path.is_junction and ntpath.isreserved", err)

    def test_failed_root_queries_preserve_causes_and_prevent_content_reads(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / ".git").mkdir()
            (root / "eligible.md").write_bytes("\u200b".encode())
            for returned, fragment in (
                (b"", "empty path"),
                (b"relative\n", "relative path"),
                (b"/root\0extra\n", "NUL"),
            ):
                with (
                    self.subTest(returned=returned),
                    patch(
                        "markdown_git_worktree.find_git_program", return_value=Path(sys.executable)
                    ),
                    patch("markdown_git_worktree.run_git_query", return_value=returned),
                    patch("markdown_explicit_files.open_checked_file") as opened,
                ):
                    code, out, err = self._run(root, ["missing.md", "eligible.md"])
                opened.assert_not_called()
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.startswith("missing.md: no filesystem entry"))
                self.assertIn(fragment, err)

    def _git(
        self, root: Path, *arguments: str, content: bytes | None = None, index: Path | None = None
    ) -> bytes:
        try:
            program = find_git_program()
        except MarkdownGitError:
            self.skipTest("Native Git is unavailable")
        result = subprocess.run(
            [str(program), *arguments],
            cwd=root,
            env=git_environment(index),
            input=content,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_native_explicit_tracked_untracked_ignored_and_force_added_files(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            (root / ".gitignore").write_bytes(b"ignored.md\nforce.md\n")
            names = ["tracked.md", "untracked.md", "ignored.md", "force.md"]
            for name in names:
                (root / name).write_bytes("\u200b".encode())
            self._git(root, "add", "tracked.md")
            self._git(root, "add", "-f", "force.md")
            code, out, err = self._run(root, names)
            self.assertEqual((code, err), (1, ""))
            self.assertEqual([line.split(":", 1)[0] for line in out.splitlines()], names)
            archive = root / "archive"
            archive.mkdir()
            (archive / "note.md").write_bytes("\u200b".encode())
            with patch("markdown_git_worktree.find_git_program") as query:
                code, out, err = self._run(archive, ["note.md"])
            query.assert_not_called()
            self.assertEqual((code, err), (1, ""))
            self.assertIn("invisible character U+200B", out)

    def test_native_large_index_checks_selected_content_and_skips_placeholder(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            content = "\u200b".encode()
            (root / "ordinary.md").write_bytes(content)
            (root / "placeholder.md").write_bytes(content)
            self._git(root, "add", "ordinary.md")
            oid = self._git(root, "hash-object", "-w", "--stdin", content=content).strip()
            records = [b"120000 " + oid + b"\tplaceholder.md\n"]
            for number in range(8_000):
                name = f"unrelated-{number:05d}-{'x' * 100}.md".encode("ascii")
                records.append(b"100644 " + oid + b"\t" + name + b"\n")
            self._git(root, "update-index", "--index-info", content=b"".join(records))
            self.assertGreater(len(self._git(root, "ls-files", "--stage", "-z")), 1024 * 1024)

            code, out, err = self._run(root, ["ordinary.md", "placeholder.md"])
            self.assertEqual(code, 1)
            self.assertTrue(out.startswith("ordinary.md:1:1: invisible character U+200B"))
            self.assertEqual(len(out.splitlines()), 1)
            self.assertIn("placeholder.md: skipped checkout placeholder", err)

    def test_native_relative_checked_index_and_ineligible_default_fallback(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            content = "\u200b".encode()
            (root / "note.md").write_bytes(content)
            self._git(root, "add", "note.md")
            alternate = root / ".git" / "next-index-123.lock"
            self._git(root, "read-tree", "--empty", index=alternate)
            oid = self._git(root, "hash-object", "-w", "--stdin", content=content).decode().strip()
            self._git(
                root,
                "update-index",
                "--add",
                "--cacheinfo",
                f"120000,{oid},note.md",
                index=alternate,
            )
            entry_base = root / "caller"
            entry_base.mkdir()
            for inherited, skip in (
                (os.path.relpath(alternate, entry_base), True),
                (str(root / ".git" / "arbitrary-index"), False),
            ):
                with (
                    self.subTest(inherited=inherited),
                    chdir(entry_base),
                    patch.dict(os.environ, {"GIT_INDEX_FILE": inherited}),
                    patch("markdown_git_worktree.run_git_query", wraps=run_git_query) as query,
                ):
                    code, out, err = self._run(root, ["note.md"])
                self.assertEqual(code, 0 if skip else 1)
                self.assertEqual("Git index symbolic link" in err, skip)
                self.assertEqual("invisible character U+200B" in out, not skip)
                associated = [
                    call
                    for call in query.call_args_list
                    if {"ls-files", "diff-files"}.intersection(call.args[2])
                ]
                self.assertEqual(len(associated), 2 if skip else 1)
                self.assertTrue(
                    all(
                        call.kwargs["index"] == (alternate if skip else root / ".git" / "index")
                        for call in associated
                    )
                )

    def test_native_hardlink_is_not_an_index_alias_and_exact_regular_entry_wins(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            original, addressed = root / "stra\u00dfe.md", root / "strasse.md"
            content = "\u200b".encode()
            original.write_bytes(content)
            os.link(original, addressed)
            oid = self._git(root, "hash-object", "-w", "--stdin", content=content).decode().strip()
            self._git(root, "update-index", "--add", "--cacheinfo", f"120000,{oid},{original.name}")
            for exact in (False, True):
                if exact:
                    self._git(root, "add", addressed.name)
                with self.subTest(exact=exact):
                    code, out, err = self._run(root, [addressed.name])
                self.assertEqual((code, err), (1, ""))
                self.assertIn("invisible character U+200B", out)

    def _assert_native_index_alias(self, stored: str, addressed: str) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            content = "\u200b".encode()
            (root / stored).write_bytes(content)
            if not (root / addressed).is_file():
                self.skipTest("Native filesystem distinguishes these alias spellings")
            self.assertTrue(
                same_checked_entry(
                    root, resolve_input(stored, root), resolve_input(addressed, root)
                )
            )
            oid = self._git(root, "hash-object", "-w", "--stdin", content=content).decode().strip()
            self._git(root, "update-index", "--add", "--cacheinfo", f"120000,{oid},{stored}")
            with patch("markdown_explicit_files.open_checked_file") as reader:
                code, out, err = self._run(root, [addressed])
            reader.assert_not_called()
            self.assertEqual((code, out), (0, ""))
            self.assertIn("Git index symbolic link", err)

    def test_native_case_alias_selects_only_its_proved_index_entry(self) -> None:
        self._assert_native_index_alias("Stored.md", "stored.md")

    def test_native_normalization_alias_selects_only_its_proved_index_entry(self) -> None:
        self._assert_native_index_alias("caf\u00e9.md", "cafe\u0301.md")

    def test_unsafe_alias_candidate_does_not_exempt_the_requested_regular_file(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            (root / "strasse.md").write_bytes("\u200b".encode())
            (root / "target.md").write_bytes(b"unchanged\n")
            link = root / "stra\u00dfe.md"
            try:
                link.symlink_to(root / "target.md")
            except OSError as error:
                if getattr(error, "winerror", None) == 1314 or error.errno in {
                    errno.EPERM,
                    errno.EACCES,
                    errno.ENOTSUP,
                }:
                    self.skipTest(f"Native symlink creation unavailable ({type(error).__name__})")
                raise
            try:
                oid = (
                    self._git(root, "hash-object", "-w", "--stdin", content=b"target.md")
                    .decode()
                    .strip()
                )
                self._git(root, "update-index", "--add", "--cacheinfo", f"120000,{oid},{link.name}")
                code, out, err = self._run(root, ["strasse.md"])
                self.assertEqual((code, err), (1, ""))
                self.assertIn("strasse.md:1:1: invisible character U+200B", out)
            finally:
                link.unlink()
            self.assertEqual((root / "target.md").read_bytes(), b"unchanged\n")

    @unittest.skipIf(os.name == "nt", "native POSIX byte filenames are not Windows UTF-8 paths")
    def test_selected_and_unrelated_posix_byte_names_keep_their_distinct_outcomes(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            raw = os.fsencode(root) + b"/selected-\xff.md"
            with open(raw, "wb") as writer:
                writer.write("\u200b".encode())
            selected = os.fsdecode(b"selected-\xff.md")
            self._git(root, "add", selected)
            (root / "ordinary.md").write_bytes(b"ordinary\n")
            code, out, err = self._run(root, ["ordinary.md", selected])
            self.assertEqual((code, err), (1, ""))
            self.assertEqual(len(out.splitlines()), 1)
            self.assertTrue(out.startswith(r"selected-\uDCFF.md:1:1:"))

    @unittest.skipUnless(os.name == "nt", "native alternate data streams require Windows")
    def test_native_alternate_stream_is_addressable_but_refused_before_status(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            ordinary = root / "ordinary.md"
            ordinary.write_bytes(b"ordinary file bytes\n")
            stream = root / "ordinary.md:alternate"
            stream.write_bytes("\u200b".encode())
            self.assertEqual(stream.read_bytes(), "\u200b".encode())
            with patch("markdown_checked_files.os.lstat") as status:
                code, out, err = self._run(root, [stream.name])
            status.assert_not_called()
            self.assertEqual((code, out), (1, ""))
            self.assertIn("Windows-reserved name", err)
            self.assertIn("Windows-safe Git name or a POSIX host", err)
            self.assertEqual(ordinary.read_bytes(), b"ordinary file bytes\n")
            self.assertEqual(stream.read_bytes(), "\u200b".encode())

    def test_native_unmerged_stages_preserve_regular_precedence_and_later_type_change(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            content = "\u200b".encode()
            (root / "note.md").write_bytes(content)
            oid = self._git(root, "hash-object", "-w", "--stdin", content=content).strip()
            for modes, links_enabled, skip in (
                ((b"120000",) * 3, "false", True),
                ((b"120000",) * 3, "true", False),
                ((b"120000", b"100644", b"120000"), "false", False),
            ):
                self._git(root, "update-index", "--force-remove", "--", "note.md")
                self._git(root, "config", "core.symlinks", links_enabled)
                records = b"".join(
                    modes[stage - 1] + b" " + oid + f" {stage}\tnote.md\0".encode()
                    for stage in (3, 1, 2)
                )
                self._git(root, "update-index", "-z", "--index-info", content=records)
                with self.subTest(modes=modes, links_enabled=links_enabled):
                    code, out, err = self._run(root, ["note.md"])
                self.assertEqual(code, 0 if skip else 1)
                self.assertEqual("Git index symbolic link" in err, skip)
                self.assertEqual("invisible character U+200B" in out, not skip)

    def test_native_ambiguous_case_index_names_fail_without_content_reads(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            self._git(root, "config", "core.ignorecase", "false")
            content = "\u200b".encode()
            (root / "Note.md").write_bytes(content)
            if not (root / "NOTE.md").is_file():
                self.skipTest("Native filesystem distinguishes these case spellings")
            oid = self._git(root, "hash-object", "-w", "--stdin", content=content).decode().strip()
            for name in ("Note.md", "note.md"):
                self._git(root, "update-index", "--add", "--cacheinfo", f"120000,{oid},{name}")
            with patch("markdown_explicit_files.open_checked_file") as opened:
                code, out, err = self._run(root, ["NOTE.md"])
            opened.assert_not_called()
            self.assertEqual((code, out), (1, ""))
            self.assertIn("more than one index spelling", err)

    def test_malformed_metadata_is_fatal_after_a_successful_same_fixture_control(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            git_directory = root / ".git"
            git_directory.mkdir()
            (git_directory / "index").write_bytes(b"controlled index metadata fixture")
            (root / "note.md").write_bytes(b"ordinary\n")
            for kind in ("stages", "worktree"):
                mode = b"100644" if kind == "stages" else b"120000"
                valid = mode + b" " + b"1" * 40 + b" 0\tnote.md\0"
                for malformed in (False, True):
                    replies = [os.fsencode(root) + b"\n", os.fsencode(git_directory) + b"\n", valid]
                    if kind == "worktree":
                        replies.append(b"T\0" if malformed else b"")
                    elif malformed:
                        replies[-1] += b"invalid staged record\0"
                    pending = iter(replies)

                    def respond(
                        *_arguments: object,
                        receive_stdout: Callable[[bytes], None] | None = None,
                        remaining: Iterator[bytes] = pending,
                        **_options: object,
                    ) -> bytes:
                        reply = next(remaining)
                        if receive_stdout is not None:
                            receive_stdout(reply)
                            return b""
                        return reply

                    with (
                        self.subTest(kind=kind, malformed=malformed),
                        patch(
                            "markdown_git_worktree.find_git_program",
                            return_value=Path(sys.executable),
                        ),
                        patch(
                            "markdown_git_worktree.safe_index_prefix",
                            return_value=["-c", "core.fsmonitor=false"],
                        ),
                        patch("markdown_git_worktree.run_git_query", side_effect=respond),
                        patch.dict(os.environ, {"GIT_INDEX_FILE": ""}),
                    ):
                        if malformed:
                            with patch("markdown_explicit_files.open_checked_file") as opened:
                                code, out, err = self._run(root, ["missing.md", "note.md"])
                            opened.assert_not_called()
                        else:
                            code, out, err = self._run(root, ["note.md"])
                    self.assertEqual(code, 1 if malformed else 0)
                    self.assertEqual(out, "")
                    if malformed:
                        self.assertTrue(err.startswith("missing.md: no filesystem entry"))
                        self.assertIn("Unable to classify explicit Markdown files", err)
                    elif kind == "worktree":
                        self.assertIn("Git index symbolic link", err)
                    else:
                        self.assertEqual(err, "")


if __name__ == "__main__":
    print(f"Runtime Python: {sys.version.split()[0]}")
    print(f"Runtime Unicode database: {unicodedata.unidata_version}")
    unittest.main()
