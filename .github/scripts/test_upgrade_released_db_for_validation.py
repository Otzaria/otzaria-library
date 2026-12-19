import sqlite3
import tempfile
import unittest
from pathlib import Path

import upgrade_released_db_for_validation as upgrade


def make_db(path: Path, *, with_column: bool) -> None:
    conn = sqlite3.connect(str(path))
    extra = ", leadsShelf INTEGER NOT NULL DEFAULT 0" if with_column else ""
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

    def test_old_schema_gets_the_column_with_default_zero(self):
        make_db(self.db, with_column=False)
        self.assertEqual(upgrade.upgrade(self.db), ["book.leadsShelf"])
        self.assertIn("leadsShelf", columns(self.db))
        conn = sqlite3.connect(str(self.db))
        values = [row[0] for row in conn.execute("SELECT leadsShelf FROM book")]
        conn.close()
        self.assertEqual(values, [0, 0])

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


if __name__ == "__main__":
    unittest.main()
