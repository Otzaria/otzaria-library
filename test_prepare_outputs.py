"""The prepare step's committed lists (#1947 T31/T32).

sync_and_merge_folders.py writes SourcesBooks.csv and the raw Dicta list.txt;
.github/scripts/write_prepare_manifests.py writes the two files manifests.  The
rewrite must keep what the old code decided (line counts, which rows, when the
CSV counts as changed) while making the order explicit and skipping writes of
unchanged bytes.  The ``legacy_*`` helpers below are the pre-#1947 code, kept
here as the reference it is compared against.
"""

import csv
import importlib.util
import itertools
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sync_and_merge_folders as prepare

REPO = Path(__file__).resolve().parent


def legacy_count_lines(path: Path) -> int:
    with path.open("r", encoding="utf-8") as f:
        return len(f.read().split("\n"))


def legacy_same_rows(old_rows, new_rows) -> bool:
    return all(row in old_rows for row in new_rows) and all(row in new_rows for row in old_rows)


def legacy_rows(folders) -> list[list[str]]:
    rows = [["שם הקובץ", "נתיב הקובץ", "תיקיית המקור", "מספר שורות"]]
    for folder in folders:
        folder_path = Path(folder)
        source_key = folder_path.parts[0]
        original_folder = prepare.mapping.get(source_key, source_key)
        for root, _, files in folder_path.walk():
            for file in files:
                file_path = root / file
                if not file.lower().endswith(".txt"):
                    continue
                target = Path("אוצריא") / file_path.relative_to(folder_path)
                rows.append([file, str(target), original_folder, str(legacy_count_lines(file_path))])
    return rows


class InDirectory:
    def __init__(self, path: Path):
        self.path, self.previous = path, None

    def __enter__(self):
        self.previous = os.getcwd()
        os.chdir(self.path)

    def __exit__(self, *_):
        os.chdir(self.previous)


class CountLinesTest(unittest.TestCase):
    SAMPLES = [
        b"", b"a", b"\n", b"a\n", b"a\n\n", b"\r", b"a\r", b"\r\n", b"a\r\n", b"\r\r\n\n",
        b"a\rb\nc\r\nd", b"\n\r", "שורה ראשונה\r\nשנייה\rשלישית\n".encode("utf-8"),
        "﻿עם BOM\n".encode("utf-8"), b"x" * 50 + b"\r" + b"\n" * 3,
    ]

    def test_matches_the_whole_file_split_on_every_newline_style_and_chunk_boundary(self):
        rng = random.Random(31)
        samples = list(self.SAMPLES) + [
            bytes(rng.choice(b"ab\r\n") for _ in range(rng.randrange(0, 40))) for _ in range(300)
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.txt"
            for chunk in (1, 2, 3, 5, 8, 1024 * 1024):
                with mock.patch.object(prepare, "LINE_COUNT_CHUNK", chunk):
                    for sample in samples:
                        path.write_bytes(sample)
                        self.assertEqual(legacy_count_lines(path), prepare.count_lines(path), (chunk, sample))

    def test_invalid_utf8_still_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.txt"
            path.write_bytes(b"ok\n\xff\n")
            with self.assertRaises(UnicodeDecodeError):
                legacy_count_lines(path)
            with self.assertRaises(UnicodeDecodeError):
                prepare.count_lines(path)


class SameRowsTest(unittest.TestCase):
    def test_equals_the_two_way_membership_check_including_repeats_and_order(self):
        rows = [["a", "1"], ["a", "2"], ["b", "1"], [], ["a"]]
        cases = []
        for left_size, right_size in itertools.product(range(4), repeat=2):
            for left in itertools.product(rows, repeat=left_size):
                for right in itertools.product(rows[:3], repeat=right_size):
                    cases.append((list(left), list(right)))
        self.assertGreater(len(cases), 1000)
        for left, right in cases:
            self.assertEqual(legacy_same_rows(left, right), prepare.same_rows(left, right), (left, right))

    def test_documented_corner_a_repeated_row_is_not_a_change(self):
        # Pinned, not endorsed: the old membership check ignored multiplicity.
        self.assertTrue(prepare.same_rows([["h"], ["x"]], [["h"], ["x"], ["x"]]))


class SourcesBooksTest(unittest.TestCase):
    FOLDERS = ("DictaToOtzaria/ערוך/ספרים/אוצריא", "MoreBooks/ספרים/אוצריא", "KSK/ספרים/אוצריא")

    def build(self, root: Path) -> None:
        dicta = root / self.FOLDERS[0]
        more = root / self.FOLDERS[1]
        (dicta / "תנך" / "תורה").mkdir(parents=True)
        (more / "אודות התוכנה").mkdir(parents=True)
        (more / "a b").mkdir()
        (more / "a").mkdir()
        (dicta / "תנך" / "תורה" / "בראשית.txt").write_bytes("א\r\nב\r\n".encode("utf-8"))
        (dicta / "תנך" / "תורה" / "שמות.TXT").write_bytes(b"")
        (dicta / "תנך" / "תורה" / "image.png").write_bytes(b"\x89PNG")
        (more / "תנך").mkdir()
        (more / "תנך" / "בראשית.txt").write_bytes(b"one\rtwo")
        (more / "a b" / "x.txt").write_bytes(b"x\n")
        (more / "a" / "x.txt").write_bytes(b"x")
        (more / "z.txt").write_bytes(b"z\n\n")

    def run_prepare(self, root: Path) -> bytes:
        with InDirectory(root), mock.patch.object(prepare, "folders", self.FOLDERS):
            prepare.update_sources_books()
        return (root / prepare.SOURCES_BOOKS_PATH).read_bytes()

    def rows_of(self, data: bytes) -> list[list[str]]:
        return list(csv.reader(data.decode("utf-8").splitlines(keepends=True)))

    def test_rows_equal_the_legacy_rows_in_explicit_path_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.build(root)
            (root / prepare.SOURCES_BOOKS_PATH).parent.mkdir(parents=True, exist_ok=True)
            data = self.run_prepare(root)
            with InDirectory(root):
                legacy = legacy_rows(self.FOLDERS)
            rows = self.rows_of(data)
            self.assertEqual(sorted(map(tuple, legacy)), sorted(map(tuple, rows)))
            self.assertEqual(len(legacy), len(rows))
            self.assertEqual(
                [
                    ["שם הקובץ", "נתיב הקובץ", "תיקיית המקור", "מספר שורות"],
                    ["בראשית.txt", "אוצריא/תנך/תורה/בראשית.txt", "Dicta", "3"],
                    ["שמות.TXT", "אוצריא/תנך/תורה/שמות.TXT", "Dicta", "1"],
                    ["x.txt", "אוצריא/a b/x.txt", "MoreBooks", "2"],
                    ["x.txt", "אוצריא/a/x.txt", "MoreBooks", "1"],
                    ["z.txt", "אוצריא/z.txt", "MoreBooks", "3"],
                    ["בראשית.txt", "אוצריא/תנך/בראשית.txt", "MoreBooks", "2"],
                ],
                rows,
            )
            self.assertTrue(data.endswith(b"\r\n"))
            self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))

    def test_directory_order_does_not_change_the_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.build(root)
            (root / prepare.SOURCES_BOOKS_PATH).parent.mkdir(parents=True, exist_ok=True)
            first = self.run_prepare(root)
            (root / prepare.SOURCES_BOOKS_PATH).unlink()
            original_walk = Path.walk

            def reversed_walk(self, *args, **kwargs):
                for dirpath, dirnames, filenames in original_walk(self, *args, **kwargs):
                    dirnames.reverse()
                    yield dirpath, dirnames, list(reversed(filenames))

            with mock.patch.object(Path, "walk", reversed_walk):
                second = self.run_prepare(root)
            self.assertEqual(first, second)

    def test_unchanged_or_only_reordered_csv_is_not_rewritten_but_real_changes_are(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.build(root)
            csv_path = root / prepare.SOURCES_BOOKS_PATH
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            canonical = self.run_prepare(root)
            # A committed file in another (legacy, directory-order) row order.
            lines = canonical.split(b"\r\n")
            reordered = b"\r\n".join([lines[0]] + list(reversed(lines[1:-1])) + [b""])
            self.assertNotEqual(canonical, reordered)
            csv_path.write_bytes(reordered)
            with mock.patch.object(Path, "write_bytes", autospec=True) as written:
                self.run_prepare(root)
            written.assert_not_called()
            self.assertEqual(reordered, csv_path.read_bytes())

            # Text fix (line count), rename and deletion are real changes.
            (root / self.FOLDERS[1] / "z.txt").write_bytes(b"z")
            (root / self.FOLDERS[1] / "a" / "x.txt").rename(root / self.FOLDERS[1] / "a" / "y.txt")
            (root / self.FOLDERS[0] / "תנך" / "תורה" / "שמות.TXT").unlink()
            data = self.run_prepare(root)
            with InDirectory(root):
                legacy = legacy_rows(self.FOLDERS)
            self.assertEqual(sorted(map(tuple, legacy)), sorted(map(tuple, self.rows_of(data))))
            self.assertIn(["z.txt", "אוצריא/z.txt", "MoreBooks", "1"], self.rows_of(data))
            self.assertIn(["y.txt", "אוצריא/a/y.txt", "MoreBooks", "1"], self.rows_of(data))
            self.assertNotIn("שמות.TXT", data.decode("utf-8"))


class DictaListTest(unittest.TestCase):
    def test_sorted_written_once_and_updated_on_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / prepare.DICTA_FOLDER
            (folder / "ב").mkdir(parents=True)
            (folder / "א").mkdir()
            (folder / "ב" / "ספר.txt").write_text("x", encoding="utf-8")
            (folder / "א" / "ספר.TXT").write_text("x", encoding="utf-8")
            (folder / "א" / "notes.json").write_text("{}", encoding="utf-8")
            with InDirectory(root):
                self.assertTrue(prepare.update_dicta_list())
                self.assertEqual("א/ספר.TXT\nב/ספר.txt", prepare.DICTA_LIST_PATH.read_text(encoding="utf-8"))
                with mock.patch.object(Path, "write_bytes", autospec=True) as written:
                    self.assertFalse(prepare.update_dicta_list())
                written.assert_not_called()
                (folder / "ב" / "ספר.txt").unlink()
                self.assertTrue(prepare.update_dicta_list())
                self.assertEqual("א/ספר.TXT", prepare.DICTA_LIST_PATH.read_text(encoding="utf-8"))

    def test_empty_folder_writes_an_empty_list_like_before(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / prepare.DICTA_FOLDER).mkdir(parents=True)
            with InDirectory(root):
                prepare.update_dicta_list()
                self.assertEqual(b"", prepare.DICTA_LIST_PATH.read_bytes())


class WritePrepareManifestsTest(unittest.TestCase):
    def load(self):
        spec = importlib.util.spec_from_file_location(
            "write_prepare_manifests_under_test", REPO / ".github" / "scripts" / "write_prepare_manifests.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_unchanged_manifests_are_not_rewritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            books = root / "MoreBooks" / "ספרים" / "אוצריא"
            books.mkdir(parents=True)
            (books / "ספר.txt").write_text("x", encoding="utf-8")
            (root / "DictaToOtzaria" / "לא ערוך" / "ספרים" / "אוצריא").mkdir(parents=True)
            (root / "DictaToOtzaria" / "לא ערוך" / "ספרים" / "אוצריא" / "ד.txt").write_text("d", encoding="utf-8")
            (root / "manual_links_sync.json").write_text(json.dumps({
                "schema_version": 1,
                "seforim_tool_ref": "refs/heads/otzaria",
                "links_roots": [{"path": "KSK/links", "expected_state": "absent"}],
            }), encoding="utf-8")
            with InDirectory(root):
                module = self.load()
                module.main()
                first = (root / "files_manifest.json").read_bytes()
                self.assertIn("MoreBooks/ספרים/אוצריא/ספר.txt".encode("utf-8"), first)
                with mock.patch.object(Path, "write_bytes", autospec=True) as written:
                    module.main()
                written.assert_not_called()
                (books / "ספר.txt").write_text("changed", encoding="utf-8")
                module.main()
                self.assertNotEqual(first, (root / "files_manifest.json").read_bytes())


if __name__ == "__main__":
    unittest.main()
