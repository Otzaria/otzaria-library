#!/usr/bin/env python3
"""Bring the released seforim.db up to the columns the ForDB validator reads.

validateForDbInputs runs from the head of SeforimLibrary's ``otzaria`` branch, but
it validates against the *last released* DB. When the tool moves to a new schema
before a DB with that schema has been released, the validator queries a column the
old DB does not have (``no such column: b.leadsShelf``), the publish gate fails,
and ``fordb_latest_pointer.json`` stops advancing, so the next library build
silently uses stale ForDB.

The delta from schema 6/7 to 8 is a plain ``ALTER TABLE ADD COLUMN`` (the fixed_page
tables are created by ``SeforimDb.Schema.create`` on every repository init), so the
downloaded copy is upgraded here, in place. The copy is disposable (the validator
works on a further copy and rolls back); the released asset is never touched.

Add a column to COLUMNS only together with the SeforimLibrary commit that
introduces it. The script is idempotent: a DB that already has the column (schema
8 and later) is left as it is.

The released DB also predates every line added to ``books_blacklist.txt`` since it
was built. A Sefaria book that the next build skips (typically because its full text
returns as an Otzaria copy under a gershayim spelling, e.g. «חידושי רמב"ן על כתובות»)
is still in it, and ForDB rows that already name only the new book then fail the
runtime gate as "names a book by its former title". With ``--books-blacklist`` the
copy drops the Sefaria books that blacklist blocks, so the dry-run sees the book set
the next build will have. ``book`` rows cascade to their lines, links and TOC.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from check_sefaria_shadowed_books import load_sefaria_books_blacklist, normalize_title_key

# (table, column, column definition) - the schema 8 delta, from SeforimLibrary
# 0104560b "book.leadsShelf" and the commit that adds "book.unlisted".
COLUMNS = (
    ("book", "leadsShelf", "INTEGER NOT NULL DEFAULT 0"),
    ("book", "unlisted", "INTEGER NOT NULL DEFAULT 0"),
)


def upgrade(db_path: Path) -> list[str]:
    """Add the missing columns; return a description of every change made."""
    if not db_path.is_file():
        raise SystemExit(f"database not found: {db_path}")
    changes: list[str] = []
    conn = sqlite3.connect(str(db_path))
    try:
        for table, column, definition in COLUMNS:
            existing = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
            if not existing:
                raise SystemExit(f"table {table!r} is missing from {db_path}: not a seforim.db")
            if column in existing:
                continue
            conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {definition}')
            changes.append(f"{table}.{column}")
        conn.commit()
    finally:
        conn.close()
    return changes


def drop_blacklisted_sefaria_books(db_path: Path, blacklist_path: Path) -> list[str]:
    """Delete the Sefaria books that ``books_blacklist.txt`` blocks; return their titles.

    Mirrors SefariaBlacklists.isBookBlacklisted for the heTitle half: the key of
    ``book.heRef`` (the export's Hebrew title, never rewritten) against the
    blacklist's title keys. An English-title or ``category/title`` entry is not
    modelled, so such a book stays, which can only make the dry-run stricter.
    Only Sefaria books are touched: a blacklist line never blocks an Otzaria file.
    """
    if not blacklist_path.is_file():
        raise SystemExit(f"books blacklist not found: {blacklist_path}")
    keys = load_sefaria_books_blacklist(blacklist_path)
    if not keys:
        raise SystemExit(f"{blacklist_path}: no blacklist entries (wrong file?)")
    conn = sqlite3.connect(str(db_path))
    try:
        # book.* children (lines, links, toc, ...) are ON DELETE CASCADE.
        conn.execute("PRAGMA foreign_keys = ON")
        rows = conn.execute(
            "SELECT b.id, b.title, b.heRef FROM book b JOIN source s ON s.id = b.sourceId "
            "WHERE s.name = 'Sefaria' AND b.heRef IS NOT NULL"
        ).fetchall()
        doomed = [(book_id, title) for book_id, title, he_ref in rows if normalize_title_key(he_ref) in keys]
        conn.executemany("DELETE FROM book WHERE id = ?", [(book_id,) for book_id, _ in doomed])
        conn.commit()
    finally:
        conn.close()
    return sorted(title for _, title in doomed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("db", type=Path, help="downloaded seforim.db (modified in place)")
    parser.add_argument(
        "--books-blacklist", type=Path,
        help="books_blacklist.txt of the next build (SeforimLibrary generator/sefariasqlite resources): "
             "Sefaria books it blocks are removed from the copy",
    )
    args = parser.parse_args(argv)
    changes = upgrade(args.db)
    if changes:
        print("Upgraded the released DB copy for validation: added " + ", ".join(changes))
    else:
        print("Released DB already has every column the validator reads")
    if args.books_blacklist is not None:
        dropped = drop_blacklisted_sefaria_books(args.db, args.books_blacklist)
        print(f"Dropped {len(dropped)} Sefaria book(s) that the next build's blacklist blocks:")
        for title in dropped:
            print(f"  {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
