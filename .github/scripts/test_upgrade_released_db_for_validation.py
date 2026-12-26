import sqlite3
import tempfile
import unittest
from pathlib import Path

import upgrade_released_db_for_validation as upgrade


def make_db(path: Path, *, with_column: bool) -> None:
    conn = sqlite3.connect(str(path))
    extra = ", leadsShelf INTEGER NOT NULL DEFAULT 0, unlisted INTEGER NOT NULL DEFAULT 0" if with_column else ""
    conn.execute(f"CREATE TABLE book (id INTEGER PRIMARY KEY, title TEXT{extra})")
    conn.execute("INSERT INTO book (id, title) VALUES (1, 'a'), (2, 'b')")
    conn.commit()
    conn.close()


def columns(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [row[1] for row in conn.execute("PRAGMA table_info(book)")]
    finally:
        conn.close()


class UpgradeReleasedDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "seforim.db"

    def test_old_schema_gets_the_columns_with_default_zero(self):
        make_db(self.db, with_column=False)
        self.assertEqual(upgrade.upgrade(self.db), ["book.leadsShelf", "book.unlisted"])
        self.assertEqual(columns(self.db)[-2:], ["leadsShelf", "unlisted"])
        conn = sqlite3.connect(str(self.db))
        values = conn.execute("SELECT leadsShelf, unlisted FROM book").fetchall()
        conn.close()
        self.assertEqual(values, [(0, 0), (0, 0)])

    def test_schema8_db_is_left_untouched(self):
        make_db(self.db, with_column=True)
        before = self.db.read_bytes()
        self.assertEqual(upgrade.upgrade(self.db), [])
        self.assertEqual(self.db.read_bytes(), before)

    def test_second_run_is_a_noop(self):
        make_db(self.db, with_column=False)
        upgrade.upgrade(self.db)
        self.assertEqual(upgrade.upgrade(self.db), [])

    def test_missing_file_and_foreign_database_fail(self):
        with self.assertRaises(SystemExit):
            upgrade.upgrade(Path(self.tmp.name) / "absent.db")
        conn = sqlite3.connect(str(self.db))
        conn.execute("CREATE TABLE other (x)")
        conn.commit()
        conn.close()
        with self.assertRaises(SystemExit):
            upgrade.upgrade(self.db)


def make_library_db(path: Path) -> None:
    """A schema-faithful miniature: source, book (with heRef) and a cascading child table."""
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE source (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE book (
            id INTEGER PRIMARY KEY, sourceId INTEGER NOT NULL, title TEXT NOT NULL, heRef TEXT
        );
        CREATE TABLE line (
            id INTEGER PRIMARY KEY,
            bookId INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE
        );
        INSERT INTO source VALUES (1, 'Sefaria'), (2, 'MoreBooks');
        -- the Sefaria copy, renamed to the display title but keeping its export heRef
        INSERT INTO book VALUES (1, 1, 'חידושי הרמב"ן על כתובות', 'חידושי רמב"ן על כתובות');
        -- a Sefaria book the blacklist does not name
        INSERT INTO book VALUES (2, 1, 'חידושי הרמב"ן על חולין', 'חידושי רמב"ן על חולין');
        -- an Otzaria book whose heRef happens to equal a blacklisted title: never dropped
        INSERT INTO book VALUES (3, 2, 'חידושי רמב״ן על כתובות', 'חידושי רמב"ן על כתובות');
        -- a Sefaria book with no heRef
        INSERT INTO book VALUES (4, 1, 'ללא הפניה', NULL);
        INSERT INTO line VALUES (10, 1), (11, 1), (20, 2), (30, 3);
        """
    )
    conn.commit()
    conn.close()


class DropBlacklistedSefariaBooksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "seforim.db"
        self.blacklist = Path(self.tmp.name) / "books_blacklist.txt"
        make_library_db(self.db)

    def books(self) -> list[int]:
        conn = sqlite3.connect(str(self.db))
        try:
            return [row[0] for row in conn.execute("SELECT id FROM book ORDER BY id")]
        finally:
            conn.close()

    def lines(self) -> list[int]:
        conn = sqlite3.connect(str(self.db))
        try:
            return [row[0] for row in conn.execute("SELECT id FROM line ORDER BY id")]
        finally:
            conn.close()

    def test_blocked_sefaria_book_is_dropped_with_its_lines(self):
        # The blacklist spells the title with an ASCII quote, as Sefaria does.
        self.blacklist.write_text('# ספריא\nחידושי רמב"ן על כתובות\n', encoding="utf-8")
        dropped = upgrade.drop_blacklisted_sefaria_books(self.db, self.blacklist)
        self.assertEqual(dropped, ['חידושי הרמב"ן על כתובות'])
        self.assertEqual(self.books(), [2, 3, 4])
        self.assertEqual(self.lines(), [20, 30])

    def test_quote_style_of_the_blacklist_line_does_not_matter(self):
        self.blacklist.write_text("חידושי רמב״ן על כתובות\n", encoding="utf-8")
        self.assertEqual(
            upgrade.drop_blacklisted_sefaria_books(self.db, self.blacklist), ['חידושי הרמב"ן על כתובות']
        )

    def test_an_otzaria_book_is_never_dropped(self):
        self.blacklist.write_text('חידושי רמב"ן על כתובות\n', encoding="utf-8")
        upgrade.drop_blacklisted_sefaria_books(self.db, self.blacklist)
        self.assertIn(3, self.books())

    def test_unrelated_blacklist_drops_nothing_and_is_idempotent(self):
        self.blacklist.write_text("ספר אחר לגמרי\n", encoding="utf-8")
        self.assertEqual(upgrade.drop_blacklisted_sefaria_books(self.db, self.blacklist), [])
        self.assertEqual(self.books(), [1, 2, 3, 4])
        self.blacklist.write_text('חידושי רמב"ן על כתובות\n', encoding="utf-8")
        upgrade.drop_blacklisted_sefaria_books(self.db, self.blacklist)
        self.assertEqual(upgrade.drop_blacklisted_sefaria_books(self.db, self.blacklist), [])

    def test_missing_or_empty_blacklist_fails_instead_of_validating_stale_books(self):
        with self.assertRaises(SystemExit):
            upgrade.drop_blacklisted_sefaria_books(self.db, self.blacklist)
        self.blacklist.write_text("# only a comment\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            upgrade.drop_blacklisted_sefaria_books(self.db, self.blacklist)
        self.assertEqual(self.books(), [1, 2, 3, 4])

    def test_main_reports_the_dropped_books(self):
        self.blacklist.write_text('חידושי רמב"ן על כתובות\n', encoding="utf-8")
        # make_library_db has no leadsShelf column, so main adds it first.
        self.assertEqual(upgrade.main([str(self.db), "--books-blacklist", str(self.blacklist)]), 0)
        self.assertEqual(self.books(), [2, 3, 4])
        self.assertIn("leadsShelf", columns(self.db))


if __name__ == "__main__":
    unittest.main()
