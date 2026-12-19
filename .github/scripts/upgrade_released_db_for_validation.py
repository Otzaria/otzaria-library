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
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

# (table, column, column definition) - the schema 8 delta, from SeforimLibrary
# 0104560b "book.leadsShelf".
COLUMNS = (
    ("book", "leadsShelf", "INTEGER NOT NULL DEFAULT 0"),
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("db", type=Path, help="downloaded seforim.db (modified in place)")
    args = parser.parse_args(argv)
    changes = upgrade(args.db)
    if changes:
        print("Upgraded the released DB copy for validation: added " + ", ".join(changes))
    else:
        print("Released DB already has every column the validator reads")
    return 0


if __name__ == "__main__":
    sys.exit(main())
