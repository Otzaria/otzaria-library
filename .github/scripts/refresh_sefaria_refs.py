#!/usr/bin/env python3
"""Regenerate ``.github/data/sefaria_refs.tsv`` from a Sefaria export.

``validate_manual_links_refs.py`` must know, without the gigabyte export, every
ref ``refreshManualLinks`` can resolve.  This script walks the same files as
SeforimLibrary's ``SefariaBookPayloadReader`` and writes, for each book, its two
titles and the addresses of each addressable leaf node.

Format (tab separated, books sorted by Hebrew title)::

    #sefaria_tag  <tag>                 the export the snapshot was built from
    B  <heTitle>  <enTitle>             a book the reader accepts
    X  <heTitle>  <enTitle>             a book it does not import: not Sefaria-owned
    N  <ref prefix>  <addresses>        one leaf node of the B line above

The prefix is the literal text in front of the address, trailing spaces
included: ``"Genesis "`` for a simple schema, ``"Zohar, Noach,  "`` (comma, two
spaces) for a node.  The node loop appends ``", "`` and ``processNode`` one more
space, so the double space is not a typo.

Addresses are nested: ``1(1-31),2(1-25)`` holds 1:1 to 1:31 and 2:1 to 2:25, and
``2a(1-9)`` a Talmud daf.  ``.`` is a node whose text is a single string: its ref
is the bare prefix.  Numbers already include ``index_offsets_by_depth``, which
moves the English ref and never heRef: ``Zohar, Noach,  16:122`` is the first
paragraph of section 16.

Whatever is not certain is written as present.  A segment that only the reader's
clean-up would empty is therefore listed, so the snapshot may accept a ref that
does not resolve but never rejects one that does.

Usage::

    refresh_sefaria_refs.py <export-root> --seforim-library <checkout> --tag <tag>

``<export-root>`` holds the export's ``json/`` and ``schemas/``.  The checkout decides
which books are imported and from which version files: its ``scripts/sefaria_selection.py``
or, before that script existed, its blacklists.  Use the ``seforim_tool_commit`` of
``manual_links_lineage.json``.
"""

from __future__ import annotations

import argparse
import csv
import functools
import itertools
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

OUT_DEFAULT = ".github/data/sefaria_refs.tsv"
AUTHOR_CHANGES = "ForDB/sefaria_author_changes.csv"
RESOURCES = "generator/sefariasqlite/src/jvmMain/resources"
SELECTION = "scripts/sefaria_selection.py"
HEADER = [
    "# Every ref the Sefaria reader can emit. Format: .github/scripts/refresh_sefaria_refs.py",
    "# Trailing spaces in a prefix are significant.",
]

QUOTES_RE = re.compile("[\"'\u05f3\u05f4]")
NIKUD_RE = re.compile("[\u0591-\u05bd\u05bf-\u05c7]")
BIDI_RE = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


class ExportError(ValueError):
    pass


def title_key(value: object) -> str | None:
    """Mirror ``normalizeTitleKey``."""
    if not isinstance(value, str) or not value.strip():
        return None
    return re.sub(r"\s+", " ", QUOTES_RE.sub("", value).lower()).replace("_", " ").strip()


def author_key(value: str) -> str | None:
    return title_key(BIDI_RE.sub("", NIKUD_RE.sub("", value)))


def is_empty(value: object) -> bool:
    """Mirror ``isTriviallyEmpty``."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return all(is_empty(item) for item in value)
    if isinstance(value, dict):
        return all(is_empty(item) for item in value.values())
    return False


def english_daf(number: int) -> str:
    number += 1
    return f"{number // 2}{'b' if number % 2 else 'a'}"


def node_depth(node: dict) -> int:
    depth = node.get("depth")
    if isinstance(depth, int) and not isinstance(depth, bool):
        return depth
    return max(len(node.get("sectionNames") or []), len(node.get("heSectionNames") or []))


def section_addresses(
    text: object, depth: int, types: list, offset: int = 0, child_offsets: list | None = None
) -> str:
    """Mirror ``recursiveSections``: the encoded addresses below one node, or ''."""
    if depth == 0 or isinstance(text, str):
        return "." if isinstance(text, str) and text.strip() else ""
    if not isinstance(text, list):
        return ""
    level = len(types) - depth
    talmud = 0 <= level < len(types) and types[level] == "Talmud"
    parts: list[str] = []
    run: list[int] = []

    def flush() -> None:
        if run:
            parts.append(str(run[0]) if run[0] == run[-1] else f"{run[0]}-{run[-1]}")
            run.clear()

    for index, item in enumerate(text):
        if is_empty(item):
            continue
        number = index + 1 + offset
        below = section_addresses(
            item, depth - 1, types,
            child_offsets[index] if child_offsets and index < len(child_offsets) else 0,
        )
        if not below:
            continue
        if below == "." and not talmud:
            if run and run[-1] != number - 1:
                flush()
            run.append(number)
            continue
        flush()
        label = english_daf(number) if talmud else str(number)
        parts.append(label if below == "." else f"{label}({below})")
    flush()
    return ",".join(parts)


def node_text(node: dict, text: object) -> object:
    """Mirror ``selectNodeText``."""
    if not isinstance(text, dict):
        return None
    title = node.get("title") or ""
    if str(node.get("key")).lower() != "default" and title.strip():
        return text.get(title)
    return text[""] if text.get("") is not None else text.get(title)


def leaves(node: dict, text: object, prefix: str) -> list[tuple[str, str]]:
    """Mirror ``processNode``; ``prefix`` is its ``refPrefix``."""
    if text is None:
        return []
    if "nodes" in node:
        found = []
        for child in node["nodes"] or []:
            found += leaves(child, node_text(child, text), child_prefix(child, prefix))
        return found
    return leaf(node, text, prefix + " ")


def child_prefix(node: dict, prefix: str) -> str:
    title = node.get("title") or ""
    named = str(node.get("key")).lower() != "default" and title.strip()
    return f"{prefix}{title}, " if named else prefix


def leaf(node: dict, text: object, prefix: str) -> list[tuple[str, str]]:
    offsets = node.get("index_offsets_by_depth") or {}
    addresses = section_addresses(
        text, node_depth(node), node.get("addressTypes") or [], offsets.get("1") or 0, offsets.get("2")
    )
    return [(prefix, addresses)] if addresses else []


def book_leaves(schema: dict, text: object) -> list[tuple[str, str]]:
    title = schema["title"]
    if "nodes" not in schema:
        return leaf(schema, text, f"{title} ")
    found = []
    for node in schema["nodes"] or []:
        found += leaves(node, node_text(node, text), child_prefix(node, f"{title}, "))
    return found


def merge_texts(primary: object, fill: object) -> object:
    """Mirror ``mergeVersionTexts``: ``fill`` only supplies what ``primary`` lacks."""
    if is_empty(primary):
        return primary if fill is None else fill
    if is_empty(fill):
        return primary
    if isinstance(primary, list) and isinstance(fill, list):
        return [merge_texts(a, b) for a, b in itertools.zip_longest(primary, fill)]
    if isinstance(primary, dict) and isinstance(fill, dict):
        return {key: merge_texts(primary.get(key), fill.get(key)) for key in {**primary, **fill}}
    return primary


def read_book(job: tuple[list[str], dict]) -> list[tuple[str, str]]:
    paths, schema = job
    texts = [json.loads(Path(path).read_text(encoding="utf-8")).get("text") for path in paths]
    return book_leaves(schema, functools.reduce(merge_texts, texts))


def read_list(path: Path) -> list[str]:
    lines = (line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines())
    return [line.replace('\\"', '"').replace("\\'", "'") for line in lines if line and line[0] != "#"]


class Blacklists:
    """The books ``filterBlacklistedPayloads`` drops, by title or by any author name."""

    def __init__(self, library: Path, export: Path, workspace: Path):
        resources = library / RESOURCES
        books = read_list(resources / "books_blacklist.txt")
        if any("/" in entry or "\\" in entry for entry in books):
            raise ExportError("books_blacklist.txt has a category path, which this script does not mirror")
        self.books = {title_key(entry) for entry in books}
        self.authors = {title_key(entry) for entry in read_list(resources / "authors_blacklist.txt")}
        if not self.books or not self.authors:
            raise ExportError(f"empty blacklists under {resources}")
        self.forms: dict[str, list[str]] = {}
        authors = export / "authors.json"
        for record in json.loads(authors.read_text(encoding="utf-8")) if authors.is_file() else []:
            self.forms[(record.get("slug") or "").strip()] = [
                item["text"] for item in record.get("titles") or [] if item.get("lang") == "he" and item.get("text")
            ]
        with (workspace / AUTHOR_CHANGES).open(encoding="utf-8-sig", newline="") as handle:
            rows = [row for row in csv.reader(handle) if len(row) >= 2][1:]
        self.canonical = {author_key(old): new for old, new in (row[:2] for row in rows)}

    def drops(self, index: dict) -> bool:
        schema = index["schema"]
        if {title_key(schema.get("title")), title_key(schema.get("heTitle"))} & self.books:
            return True
        for author in index.get("authors") or []:
            names = [author.get("he") or author.get("en") or ""]
            names += self.forms.get((author.get("slug") or "").strip(), [])
            names += [self.canonical[key] for key in map(author_key, names) if key in self.canonical]
            if any(author_key(name) in self.authors or title_key(name) in self.authors for name in names):
                return True
        return False


class Selection:
    """The decisions the reader enforces: only an approved book is imported."""

    def __init__(self, library: Path, export: Path, workspace: Path):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary) / "selection.json"
            command = [sys.executable, library / SELECTION, "decide", "--report-only", "--export", export,
                       "--otzaria-library", workspace, "--out", out]
            if subprocess.run(command).returncode:
                raise ExportError(f"{SELECTION} made no decisions; see its output above")
            decisions = json.loads(out.read_text(encoding="utf-8"))
        if decisions["format"] != 1:
            raise ExportError(f"unknown format {decisions['format']} of {SELECTION}")
        self.books = {book["en"]: book for book in decisions["books"]}

    def book(self, index: dict) -> dict:
        title = index["schema"]["title"]
        if title not in self.books:
            raise ExportError(f"{SELECTION} has no decision for {title!r}")
        return self.books[title]

    def drops(self, index: dict) -> bool:
        return self.book(index)["decision"] != "allow"


def preferred_versions(library: Path) -> dict[str | None, list[str]]:
    """``preferred_versions.txt``: the version files read instead of merged.json."""
    entries = (entry.split("|") for entry in read_list(library / RESOURCES / "preferred_versions.txt"))
    return {title_key(title): [name.strip() for name in names] for title, *names in entries}


def collect_books(export: Path, preferred: dict[str | None, list[str]]) -> list[tuple[dict, list[str]]]:
    """Pair each schema with its text files, the way ``resolveSchemaPath`` does."""
    schemas: dict[str, dict] = {}
    for path in sorted((export / "schemas").glob("*.json")):
        try:
            index = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:  # Sheet.json is empty; the reader skips it too
            continue
        schema = index.get("schema")
        if not isinstance(schema, dict) or not schema.get("title"):
            continue
        for title in (schema.get("title"), schema.get("heTitle")):
            if title_key(title):
                schemas.setdefault(title_key(title), index)
    books: dict[str, tuple[dict, list[str]]] = {}
    for path in sorted((export / "json").rglob("merged.json")):
        index = schemas.get(title_key(path.parent.name))
        with path.open(encoding="utf-8") as handle:
            head = re.search(r'"title"\s*:\s*("(?:[^"\\]|\\.)*")', handle.read(4096))
        if head:
            index = schemas.get(title_key(json.loads(head.group(1))), index)
        if index is None:
            raise ExportError(f"no schema for {path}")
        schema = index["schema"]
        if schema["title"] in books:
            raise ExportError(f"two merged.json files for {schema['title']!r}")
        names = preferred.get(title_key(schema.get("heTitle"))) or preferred.get(title_key(schema["title"]))
        books[schema["title"]] = (index, [str(path.with_name(name)) for name in names or [path.name]])
    return list(books.values())


def render(tag: str, rows: list[tuple[str, str, str, list[tuple[str, str]]]]) -> str:
    lines = [*HEADER, f"#sefaria_tag\t{tag}"]
    for he_title, en_title, kind, nodes in sorted(rows):
        lines.append(f"{kind}\t{he_title}\t{en_title}")
        lines += [f"N\t{prefix}\t{addresses}" for prefix, addresses in nodes]
    return "\n".join(lines) + "\n"


def build(export: Path, library: Path, workspace: Path, tag: str) -> str:
    selection = Selection(library, export, workspace) if (library / SELECTION).is_file() else None
    rules = selection or Blacklists(library, export, workspace)
    kept, rows = [], []
    for index, paths in collect_books(export, preferred_versions(library)):
        schema = index["schema"]
        titles = (schema.get("heTitle") or schema["title"], schema["title"])
        if any("\t" in title or "\n" in title for title in titles):
            raise ExportError(f"unsupported character in title {titles!r}")
        if rules.drops(index):
            rows.append((*titles, "X", []))
            continue
        # Text of an edition that is not approved is not in the book: it is merged from these files instead.
        if selection and (files := selection.book(index)["text_from"]):
            paths = [str(Path(paths[0]).with_name(name)) for name in files]
        kept.append((titles, (paths, schema)))
    with ProcessPoolExecutor() as pool:
        for (titles, _), nodes in zip(kept, pool.map(read_book, [job for _, job in kept], chunksize=8)):
            rows.append((*titles, "B", nodes))
    if not kept:
        raise ExportError("no books found; refusing to write an empty snapshot")
    return render(tag, rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("export_root", type=Path, help="directory containing json/ and schemas/")
    parser.add_argument("--seforim-library", type=Path, required=True)
    parser.add_argument("--tag", required=True, help="release tag of the export")
    parser.add_argument("--workspace", type=Path, default=Path("."))
    parser.add_argument("-o", "--output", type=Path, default=Path(OUT_DEFAULT))
    args = parser.parse_args(argv)
    try:
        content = build(args.export_root, args.seforim_library, args.workspace, args.tag)
    except (ExportError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content, encoding="utf-8", newline="\n")
    counts = {kind: content.count(f"\n{kind}\t") for kind in "BXN"}
    print(f"wrote {args.output}: {counts['B']} books, {counts['X']} not imported, {counts['N']} nodes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
