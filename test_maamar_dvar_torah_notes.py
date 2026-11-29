"""Source regression for otzaria#3775: companion-note markers must be usable.

These tests read the packaged MoreBooks files, not copied note fixtures. They
validate source markup and link/marker identity; they do not build seforim.db or
replace the Kotlin importer tests.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / ".claude/skills/otzaria-book-format/scripts"
BOOK_DIR = ROOT / "MoreBooks/ספרים/אוצריא/ספרי מוסר/אחרונים"
BOOK = BOOK_DIR / "מאמר דבר תורה.txt"
NOTES = BOOK_DIR / "הערות על מאמר דבר תורה.txt"
LINKS = ROOT / "MoreBooks/links/מאמר דבר תורה_links.json"


def _load(name):
    spec = importlib.util.spec_from_file_location(
        f"maamar_dvar_torah_{name}", SCRIPTS / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validate_book = _load("validate_book")
validate_sidecars = _load("validate_sidecars")

# HearotCompanionMerge.NOTE_SMALL_SUP recognizes this nesting and unwraps the
# final </small>. Inverting the opening tags prevented anchoring all 39 notes.
NOTE = re.compile(r"<small><sup>(\d+)</sup>\s*(.+)</small>")
MARKER = re.compile(r"<sup>(\d+)</sup>")


class MaamarDvarTorahNotesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.note_text = NOTES.read_text(encoding="utf-8")
        cls.note_lines = cls.note_text.splitlines()
        cls.base_lines = BOOK.read_text(encoding="utf-8").splitlines()
        cls.links = json.loads(LINKS.read_text(encoding="utf-8"))

    def note_number(self, line_number):
        match = NOTE.fullmatch(self.note_lines[line_number - 1])
        self.assertIsNotNone(match, f"Unrecognized note prefix at line {line_number}")
        return int(match.group(1))

    def test_note_file_has_balanced_markup(self):
        report = validate_book.validate_file(NOTES)
        self.assertEqual(report.errors, [])

    def test_all_note_lines_are_linked_once_and_keep_their_numbers(self):
        self.assertEqual(len(self.note_lines), 41)
        self.assertEqual(self.note_lines[:2], ["<h1>הערות על מאמר דבר תורה</h1>", ""])
        self.assertEqual(len(self.links), 39)
        self.assertEqual(
            [link["line_index_2"] for link in self.links], list(range(3, 42))
        )
        self.assertEqual(
            [self.note_number(link["line_index_2"]) for link in self.links],
            list(range(1, 40)),
        )
        for link in self.links:
            with self.subTest(note_line=link["line_index_2"]):
                self.assertEqual(link["path_2"], NOTES.name)
                self.assertEqual(link["Conection Type"], "footnotes")

    def test_each_base_marker_matches_its_linked_note_in_reading_order(self):
        linked = defaultdict(list)
        for link in self.links:
            linked[link["line_index_1"]].append(
                self.note_number(link["line_index_2"])
            )
        markers = {
            line_number: [int(token) for token in MARKER.findall(line)]
            for line_number, line in enumerate(self.base_lines, start=1)
            if MARKER.search(line)
        }
        # Checks the whole book: missing, duplicated, moved and swapped markers
        # are failures, including multiple notes sharing one paragraph.
        self.assertEqual(dict(linked), markers)

    def test_reported_notes_10_11_12_keep_their_original_source_lines(self):
        mapping = [
            (
                self.note_number(link["line_index_2"]),
                link["line_index_1"],
                link["line_index_2"],
            )
            for link in self.links
            if link["line_index_2"] in (12, 13, 14)
        ]
        # Source files/links use 1-based lines. In the DB these base paragraphs
        # are indices 24 and 25; 11 must remain before 12 in the same paragraph.
        self.assertEqual(mapping, [(10, 25, 12), (11, 26, 13), (12, 26, 14)])

    def test_existing_companion_merge_source_contract_still_passes(self):
        validate_sidecars.errors.clear()
        validate_sidecars.warnings.clear()
        with redirect_stdout(io.StringIO()):
            validate_sidecars.check_links(LINKS, BOOK, NOTES, None)
        self.assertEqual(validate_sidecars.errors, [])
        self.assertEqual(validate_sidecars.warnings, [])

    def test_existing_validator_rejects_the_original_malformed_nesting(self):
        original, changes = re.subn(
            r"^<small><sup>(\d+)</sup>",
            r"<sup><small>\1</sup>",
            self.note_text,
            flags=re.MULTILINE,
        )
        self.assertEqual(changes, 39)
        # Recreate only the old opening-tag order. No network or old checkout
        # is needed for this negative control, and note text is not duplicated.
        with tempfile.TemporaryDirectory() as directory:
            bad_notes = Path(directory) / NOTES.name
            bad_notes.write_text(original, encoding="utf-8")
            report = validate_book.validate_file(bad_notes)
        self.assertEqual({line for line, _ in report.errors}, set(range(3, 42)))


if __name__ == "__main__":
    unittest.main()
