"""post_convert_fixes: החלה מעוגנת, אידמפוטנטית ונכשלת בקול, וקובצי התיקונים של המקורות תקינים."""

import glob
import os
import re
import subprocess
import tempfile
import unicodedata
import unittest

import post_convert_fixes as P

REPO = os.path.dirname(os.path.abspath(__file__))


def fix(old, new, book="ספר"):
    return P.Fix(book, old, new, "", "t:1")


class ApplyText(unittest.TestCase):
    def test_replaces_unique_anchor(self):
        self.assertEqual(P.apply_text("נותן לךאלא יאמר", [fix("לךאלא", "לך אלא")]), "נותן לך אלא יאמר")

    def test_idempotent(self):
        fixes = [fix("לךאלא", "לך אלא")]
        once = P.apply_text("נותן לךאלא יאמר", fixes)
        self.assertEqual(P.apply_text(once, fixes), once)

    def test_old_contained_in_new_is_idempotent(self):
        fixes = [fix("הולנדר", "הולנדר זצ\"ל")]
        once = P.apply_text("ישעיהו הולנדר.", fixes)
        self.assertEqual(once, "ישעיהו הולנדר זצ\"ל.")
        self.assertEqual(P.apply_text(once, fixes), once)

    def test_missing_anchor_fails(self):
        with self.assertRaisesRegex(P.PostConvertFixError, "חסר"):
            P.apply_text("טקסט אחר", [fix("לךאלא", "לך אלא")])

    def test_ambiguous_anchor_fails(self):
        with self.assertRaisesRegex(P.PostConvertFixError, "2 פעמים"):
            P.apply_text("לךאלא ושוב לךאלא", [fix("לךאלא", "לך אלא")])

    def test_multiline_fix(self):
        self.assertEqual(P.apply_text("א\nב\nב\nג", [fix("ב\nב\n", "ב\n")]), "א\nב\nג")


class LoadAndFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.src = self.dir.name
        P._cache.clear()

    def tearDown(self):
        self.dir.cleanup()
        P._cache.clear()

    def write_tsv(self, body):
        with open(os.path.join(self.src, P.FILE_NAME), "w", encoding="utf-8", newline="\n") as f:
            f.write("book\told\tnew\tnote\n" + body)

    def test_escapes_and_comments(self):
        self.write_tsv("# הערה\nספר\tא\\nב\tא ב\tקומיט\n")
        self.assertEqual(P.apply_book(self.src, "ספר.txt", "א\nב"), "א ב")
        self.assertEqual(P.apply_book(self.src, "ספר אחר", "א\nב"), "א\nב")

    def test_bad_rows_fail(self):
        for body in ("ספר\tא\n", "ספר\tא\tא\t\n", "ספר\tא\\x\tב\t\n"):
            P._cache.clear()
            self.write_tsv(body)
            with self.assertRaises(P.PostConvertFixError):
                P.fixes_for_source(self.src)

    def test_no_file_is_no_fixes(self):
        self.assertEqual(P.apply_book(self.src, "ספר", "טקסט"), "טקסט")

    def test_apply_file_and_check(self):
        self.write_tsv("ספר\tלךאלא\tלך אלא\t\n")
        books = os.path.join(self.src, "ספרים", "אוצריא", "הלכה")
        os.makedirs(books)
        path = os.path.join(books, "ספר.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("נותן לךאלא יאמר")
        self.assertEqual(P.check(self.src), ["%s:2: התיקון לא מוחל בספר שבמאגר" % os.path.join(self.src, P.FILE_NAME)])
        self.assertTrue(P.apply_file(self.src, path))
        self.assertFalse(P.apply_file(self.src, path))
        self.assertEqual(P.check(self.src), [])

    def write_book(self, root, text, category="מקרא"):
        path = os.path.join(self.src, *root, category, "ספר.txt")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return path

    def test_check_uses_unique_unclassified_book_when_not_packaged(self):
        self.write_tsv("ספר\tלךאלא\tלך אלא\t\n")
        path = self.write_book(("ספרים", "לא ממויין"), "נותן לךאלא יאמר")
        self.assertEqual(P.check(self.src), [
            f"{os.path.join(self.src, P.FILE_NAME)}:2: התיקון לא מוחל בספר שבמאגר",
        ])
        self.assertTrue(P.apply_file(self.src, path))
        self.assertEqual(P.check(self.src), [])

    def test_check_supports_edited_unclassified_books(self):
        self.write_tsv("ספר\tלךאלא\tלך אלא\t\n")
        self.write_book(("ערוך", "ספרים", "לא ממויין"), "נותן לך אלא יאמר")
        self.assertEqual(P.check(self.src), [])

    def test_check_packaged_book_takes_precedence_over_unclassified_copy(self):
        self.write_tsv("ספר\tלךאלא\tלך אלא\t\n")
        self.write_book(("ספרים", "אוצריא"), "נותן לך אלא יאמר")
        self.write_book(("ספרים", "לא ממויין"), "עותק אחר שאינו נארז")
        self.assertEqual(P.check(self.src), [])

    def test_check_does_not_hide_an_unfixed_packaged_book(self):
        self.write_tsv("ספר\tלךאלא\tלך אלא\t\n")
        self.write_book(("ספרים", "אוצריא"), "נותן לךאלא יאמר")
        self.write_book(("ספרים", "לא ממויין"), "נותן לך אלא יאמר")
        self.assertEqual(P.check(self.src), [
            f"{os.path.join(self.src, P.FILE_NAME)}:2: התיקון לא מוחל בספר שבמאגר",
        ])

    def test_check_rejects_ambiguous_unclassified_books(self):
        self.write_tsv("ספר\tלךאלא\tלך אלא\t\n")
        self.write_book(("ספרים", "לא ממויין"), "נותן לך אלא יאמר")
        self.write_book(("ערוך", "ספרים", "לא ממויין"), "נותן לך אלא יאמר")
        self.assertEqual(P.check(self.src), [
            f"{os.path.join(self.src, P.FILE_NAME)}:2: הספר 'ספר' נמצא 2 פעמים במקור",
        ])

    def test_check_does_not_hide_ambiguous_packaged_books(self):
        self.write_tsv("ספר\tלךאלא\tלך אלא\t\n")
        self.write_book(("ספרים", "אוצריא"), "נותן לך אלא יאמר")
        self.write_book(("ערוך", "ספרים", "אוצריא"), "נותן לך אלא יאמר")
        self.write_book(("ספרים", "לא ממויין"), "נותן לך אלא יאמר")
        self.assertEqual(P.check(self.src), [
            f"{os.path.join(self.src, P.FILE_NAME)}:2: הספר 'ספר' נמצא 2 פעמים במקור",
        ])

    def test_check_keeps_irrelevant_books_excluded(self):
        self.write_tsv("ספר\tלךאלא\tלך אלא\t\n")
        self.write_book(("ספרים", "לא רלוונטי"), "נותן לך אלא יאמר")
        self.assertEqual(P.check(self.src), [
            f"{os.path.join(self.src, P.FILE_NAME)}:2: הספר 'ספר' נמצא 0 פעמים במקור",
        ])

    def test_books_root_remains_packaged_only(self):
        for root in (("ספרים", "אוצריא"), ("ערוך", "ספרים", "אוצריא"),
                     ("ספרים", "לא ממויין"), ("ערוך", "ספרים", "לא ממויין")):
            self.write_book(root, "טקסט")
        self.assertEqual(P.books_root(self.src), [
            os.path.join(self.src, "ספרים", "אוצריא"),
            os.path.join(self.src, "ערוך", "ספרים", "אוצריא"),
        ])


class OraytaJeremiah(unittest.TestCase):
    source = os.path.join(REPO, "OraytaToOtzaria")
    relative_book = "OraytaToOtzaria/ספרים/לא ממויין/מקרא/נביאים/ירמיה.txt"
    verse_labels = "א ב ג ד ה ו ז ח ט י יא יב יג יד טו טז יז יח יט כ כא כב כג כד כה כו כז כח כט ל לא לב לג לד לה לו לז לח לט".split()

    def setUp(self):
        P._cache.clear()
        self.addCleanup(P._cache.clear)
        with open(os.path.join(REPO, self.relative_book), encoding="utf-8") as f:
            self.book = f.read()

    def chapter(self, label):
        heading = f"<h2>ירמיה פרק-{label}</h2>\n"
        self.assertEqual(self.book.count(heading), 1)
        section = self.book.split(heading, 1)[1].split("\n<h2>", 1)[0]
        return re.findall(r"<h3>\{([^}]+)\}</h3>\n([^\n]+)", section)

    def plain(self, text):
        return "".join(c for c in text if unicodedata.category(c) != "Mn").replace("־", " ")

    def test_numbering_matches_the_orayta_commentaries(self):
        thirty = self.chapter("ל")
        thirty_one = self.chapter("לא")
        self.assertEqual([label for label, _ in thirty], self.verse_labels[:25])
        self.assertEqual([label for label, _ in thirty_one], self.verse_labels)
        self.assertTrue(self.plain(thirty[-2][1]).startswith("לא ישוב"))
        self.assertTrue(self.plain(thirty[-1][1]).startswith("בעת ההיא"))
        self.assertIn("מצא חן במדבר", self.plain(thirty_one[0][1]))
        self.assertTrue(self.plain(thirty_one[-1][1]).startswith("וכל העמק"))

    def test_rule_is_idempotent_and_preserves_all_verse_text(self):
        rules = P.fixes_for_source(self.source).get("ירמיה", [])
        self.assertEqual(len(rules), 2)
        before = self.book
        for rule in reversed(rules):
            self.assertEqual(before.count(rule.new), 1)
            self.assertNotIn(rule.old, before)
            before = before.replace(rule.new, rule.old)
        self.assertEqual(P.apply_book(self.source, "ירמיה", before), self.book)
        self.assertEqual(P.apply_book(self.source, "ירמיה.txt", self.book), self.book)
        self.assertTrue(self.book.startswith("<h1>ירמיהו</h1>\n"))
        self.assertEqual(before.count("\n"), self.book.count("\n"))
        body = lambda text: [line for line in text.splitlines() if not line.startswith("<h")]
        self.assertEqual(body(before), body(self.book))
        self.assertEqual(before.split("<h2>ירמיה פרק-לב</h2>", 1)[1],
                         self.book.split("<h2>ירמיה פרק-לב</h2>", 1)[1])
        boundary = next(rule for rule in rules if "ירמיה פרק-לא" in rule.old)
        with self.assertRaisesRegex(P.PostConvertFixError, "2 פעמים"):
            P.apply_book(self.source, "ירמיה", before + "\n" + boundary.old)
        with self.assertRaisesRegex(P.PostConvertFixError, "חסר"):
            P.apply_book(self.source, "ירמיה", before.replace(boundary.old, "מקור שהשתנה"))

    def test_jeremiah_and_its_commentaries_remain_unclassified(self):
        from manual_links_packaging import BOOK_ROOTS

        paths = subprocess.run(
            ["git", "-C", REPO, "ls-files", "-z", "--", "OraytaToOtzaria/ספרים"],
            check=True, capture_output=True,
        ).stdout.decode("utf-8").split("\0")
        jeremiah = [path for path in paths if os.path.basename(path).startswith("ירמיה")]
        self.assertEqual(len(jeremiah), 5)
        self.assertIn(self.relative_book, jeremiah)
        for path in jeremiah:
            with self.subTest(path=path):
                self.assertIn("/לא ממויין/", path)
                self.assertFalse(any(path.startswith(root + "/") for root in BOOK_ROOTS))


class SourceFiles(unittest.TestCase):
    def test_every_source_file_loads(self):
        files = glob.glob(os.path.join(REPO, "*", P.FILE_NAME))
        for path in files:
            with self.subTest(path=path):
                fixes = P.load(path)
                self.assertTrue(fixes)


if __name__ == "__main__":
    unittest.main()
