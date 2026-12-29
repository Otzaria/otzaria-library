#!/usr/bin/env python3
"""Fail a PR that adds manual-link records the weekly sync cannot resolve.

The weekly saga refuses to guess a stable Sefaria identifier: a new record whose
target is a Sefaria-owned book but which carries no ``ref_2`` aborts
``refreshManualLinks`` with ``new_target_ref_required`` -- after the Sefaria
export has already been downloaded and long before the DB is built.  That is an
expensive, late, and confusing place to learn about a malformed record.

This check reproduces the *decidable* part of that contract locally, so the same
mistake fails in seconds on the pull request that introduces it.

Snapshot
--------
``.github/data/sefaria_refs.tsv`` lists every book the Sefaria reader accepts, with
both titles and every address it can emit.  ``refresh_sefaria_refs.py`` builds it
from the export and documents the format.  It is checked in because the export is
over a gigabyte.  Without the file the snapshot checks are skipped, never guessed.

The snapshot names the export it was built from.  When that is not the export of
``manual_links_lineage.json`` -- the one the last weekly refresh resolved every
record against -- its verdicts are printed as warnings and do not fail the run: a
missing book or address may simply be new.

Ownership rule
--------------
This mirrors ``targetTitleOrNull`` + ``primaryHeTitleCount`` in SeforimLibrary: the
``path_2`` basename (minus ``.txt``) and the links file's own name are looked up
**verbatim** among the Hebrew titles.  No gershayim folding and no guessing, because
that is what the tool does.  A target spelled as Sefaria spells it is Sefaria-owned
and needs a stable ``ref_2``; any other spelling is a local Otzaria copy that must
not carry one.  A book the reader blacklists is not Sefaria-owned.

Byte contract
-------------
``ManualLinksDocument.read`` rejects a UTF-8 BOM, any CR, and more than one
trailing LF before it even parses the JSON.  Those are reproduced verbatim here:
a file saved with Windows line endings aborts the weekly sync just as late as a
missing ref_2, and the diff that introduces it is invisible in review.

Record contract
---------------
``ManualLinksDocument.validateRecord`` and ``processDocuments`` reject a record for
its fields alone: duplicate JSON keys, a missing or non-positive line index, a blank
``heRef_2``, a range (``end``) or a misplaced ``start`` on a Sefaria link, an anchor
without its hash.  Those need no snapshot.

Ref resolution
--------------
``resolveRef`` looks a ref up inside the one book its record names, as an exact
string.  So a ref is checked against the addresses of that book only: one that
belongs to another book, a misspelled title, a separator Sefaria's site writes
differently (``Zohar Chadash, Vaetchanan 1`` for ``...,  1``) and an address past the
end of its section all resolve to zero rows.

What it cannot see: whether an existing address is the *right* one, and whether next
week's export will still have it.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

CONFIG_NAME = "manual_links_sync.json"
LINEAGE_NAME = "manual_links_lineage.json"
PACKAGING_NAME = "manual_links_packaging.py"
SNAPSHOT_PATH = ".github/data/sefaria_refs.tsv"

MAX_INT = 2**31 - 1
# Separator-insensitive view of a prefix, to name the one the author meant.
SEPARATORS_RE = re.compile(r"[,\s]+")
TOKEN_RE = re.compile(r"(\d+[ab]?)(?:-(\d+))?(\()?|[,)]")


def parse_addresses(encoded: str) -> dict[str, dict | None]:
    """Expand ``1(1-3),2a`` into ``{"1": {"1": None, ...}, "2a": None}``."""
    root: dict[str, dict | None] = {}
    stack = [root]
    for token in TOKEN_RE.finditer(encoded):
        first, last, opens = token.groups()
        if token[0] == ")":
            stack.pop()
        elif opens:
            child: dict[str, dict | None] = {}
            stack[-1][first] = child
            stack.append(child)
        elif last:
            stack[-1].update((str(number), None) for number in range(int(first), int(last) + 1))
        elif first:
            stack[-1][first] = None
    return root


class Book:
    """One Sefaria book: its English title and the addresses of each leaf node."""

    def __init__(self, title: str):
        self.title = title
        # Pairs, not a dict: two books really have two nodes of one name.
        self.nodes: list[tuple[str, str]] = []

    @functools.cached_property
    def addresses(self) -> list[tuple[str, dict[str, dict | None]]]:
        return [(prefix, parse_addresses(encoded)) for prefix, encoded in self.nodes if encoded != "."]

    @functools.cached_property
    def bare(self) -> list[str]:
        """Refs of nodes stored as one string, which have no address."""
        return [prefix.rstrip(": ,") for prefix, encoded in self.nodes if encoded == "."]

    def problem(self, ref: str) -> str | None:
        """Why ``resolveRef`` does not find exactly one row for ``ref`` here, or None."""
        found = self.bare.count(ref)
        reason = None
        for prefix, addresses in self.addresses:
            if not ref.startswith(prefix):
                continue
            level: dict | None = addresses
            for part in ref[len(prefix):].split(":"):
                if level is None or part not in level:
                    reason = f"{prefix!r} has no address {ref[len(prefix):]!r}; it has {describe(level)}"
                    break
                level = level[part]
            else:
                if level is None:
                    found += 1
                else:
                    reason = f"it names a whole section, not a segment; the section has {describe(level)}"
        if found == 1:
            return None
        if found:
            return f"the book has {found} nodes of this name, so the ref is ambiguous and cannot be used"
        if reason:
            return reason
        if not ref.startswith((f"{self.title} ", f"{self.title}, ")):
            return f"it is not a ref of the target book, whose English title is {self.title!r}"
        stem = collapsed(ref[: ref.rfind(" ") + 1])
        names = [prefix for prefix, _ in self.nodes]
        known = [name for name in names if collapsed(name) == stem] or names
        more = f" and {len(known) - 3} more" if len(known) > 3 else ""
        return (
            f"no node of the book has this prefix. Expected {' | '.join(map(repr, known[:3]))}{more} "
            f"(note the exact commas and spaces)"
        )


def describe(level: dict | None) -> str:
    if not level:
        return "nothing below it"
    labels = list(level)
    return labels[0] if len(labels) == 1 else f"{len(labels)} from {labels[0]} to {labels[-1]}"


def collapsed(text: str) -> str:
    return SEPARATORS_RE.sub(" ", text).strip()


class Snapshot:
    """The parsed ``sefaria_refs.tsv``: accepted books by Hebrew title."""

    def __init__(self, text: str):
        self.tag = ""
        self.books: dict[str, Book] = {}
        self.blacklisted: set[str] = set()
        book = None
        for line in text.split("\n"):
            kind, *fields = line.split("\t")
            if kind == "#sefaria_tag":
                self.tag = fields[0]
            elif kind == "B":
                book = self.books[fields[0]] = Book(fields[1])
            elif kind == "X":
                self.blacklisted.add(fields[0])
            elif kind == "N" and book is not None:
                book.nodes.append((fields[0], fields[1]))

    @classmethod
    def load(cls, workspace: Path) -> Snapshot | None:
        path = workspace / SNAPSHOT_PATH
        return cls(path.read_text(encoding="utf-8")) if path.is_file() else None

    def is_current(self, workspace: Path) -> bool:
        """Built from the export the committed links were last refreshed against."""
        lineage = json.loads((workspace / LINEAGE_NAME).read_text(encoding="utf-8"))
        return self.tag == lineage["sefaria"]["tag"]


def check_bytes(workspace: Path, path: str) -> list[str]:
    """Mirror ``ManualLinksDocument.read``'s pre-parse gate, byte for byte."""
    try:
        raw = (workspace / path).read_bytes()
    except OSError as exc:
        return [f"{path}: cannot read ({exc})"]
    problems: list[str] = []
    if raw.startswith(b"\xef\xbb\xbf"):
        problems.append(f"{path}: UTF-8 BOM is forbidden")
    if b"\r" in raw:
        lines = raw.count(b"\r")
        problems.append(
            f"{path}: CRLF/CR is forbidden ({lines} line(s)); save with LF endings"
        )
    trailing = len(raw) - len(raw.rstrip(b"\n"))
    if trailing > 1:
        problems.append(f"{path}: more than one trailing LF ({trailing})")
    return problems


@functools.cache
def packaging_module():
    """The single committed implementation of the config and title contracts.

    Reusing it keeps this gate from drifting into a private idea of a valid
    config or of a target title -- that drift is where the ownership bug was born.
    """
    path = Path(__file__).resolve().parents[2] / PACKAGING_NAME
    spec = importlib.util.spec_from_file_location("manual_links_packaging", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load the config validator from {path}")
    packaging = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packaging)
    return packaging


def load_config(workspace: Path) -> dict:
    """Parse ``manual_links_sync.json``; an invalid config raises instead of guessing."""
    packaging = packaging_module()
    return packaging.validate_config(packaging.load_json(workspace / CONFIG_NAME))


def assert_roots_intact(workspace: Path, config: dict) -> None:
    """Reuse the packaging scan, which is the same structural contract the sync runs.

    Deletions carry no records to validate, but deleting a required root's last
    file (or renaming the root away) aborts ``refreshManualLinks`` just as late as
    a missing ref_2 does, and no per-file check can see it.
    """
    packaging_module().scan_roots(workspace, config)


def synced_roots(config: dict) -> list[str]:
    """Return every root consumed by the recurring manual-link refresh.

    Bootstrap adapters may derive ``ref_2`` only during an explicit, lineage-free
    bootstrap. The weekly refresh is intentionally not allowed to bootstrap new
    records after lineage exists, so a newly added Sefaria target in an adapter
    root still needs a committed stable ``ref_2``.
    """
    return [
        entry["path"]
        for entry in config["links_roots"]
        if entry["expected_state"] == "present"
    ]


def changed_link_files(workspace: Path, base: str, roots: list[str]) -> list[str]:
    """Link files that exist at head and differ from ``base``.

    Only new/edited files are inspected: records already on main are the
    lineage's problem, not this pull request's.
    """
    # Lowercase ``d`` selects every change except a deletion. Enumerating A/M is
    # what let a renamed-and-rewritten file (git says R) through unvalidated;
    # ``--name-only`` reports the destination path, so the decoding is unchanged.
    result = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=d", "-z", base, "--"],
        cwd=workspace,
        capture_output=True,
        check=True,
    )
    changed = [item for item in result.stdout.decode("utf-8").split("\0") if item]
    prefixes = tuple(root + "/" for root in roots)
    return [
        path
        for path in changed
        if path.startswith(prefixes) and path.endswith("_links.json")
    ]


def is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_int(value: object, minimum: int) -> bool:
    """Mirror ``exactInt``: 3.0 is integral, a boolean or a numeric string is not."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return minimum <= value <= MAX_INT and value == int(value)


def check_fields(record: dict) -> list[str]:
    """What the refresh rejects without knowing either book."""
    problems = [f"{name} must be a positive integer" for name in ("line_index_1", "line_index_2")
                if not is_int(record.get(name), 1)]
    problems += [f"{name} must be non-blank text" for name in ("heRef_2", "path_2")
                 if not is_text(record.get(name))]
    # A blank ref is still "present" to the tool, and resolves to nothing.
    problems += [f"{name} is empty" for name in ("ref_1", "ref_2")
                 if name in record and not is_text(record[name])]
    if "ref_1" in record and "ref_2" in record:
        problems.append("has both ref_1 and ref_2")
    if "start" in record and not is_int(record["start"], 0):
        problems.append("start must be a non-negative integer")
    context = record.get("anchor_context", {"before": "", "after": ""})
    if not (isinstance(context, dict) and set(context) == {"before", "after"}
            and all(isinstance(value, str) for value in context.values())):
        problems.append("anchor_context must hold exactly the texts before and after")
    if "ref_1" in record and ("start" in record) != ("anchor_src_hash" in record):
        problems.append("start and anchor_src_hash must appear together on a Sefaria source")
    managed = "ref_1" in record or "ref_2" in record
    if managed and "end" in record:
        problems.append("unsupported_sefaria_range -- a Sefaria link cannot carry end")
    if "ref_2" in record and "ref_1" not in record and "start" in record:
        problems.append("start is not allowed on a link whose target is a Sefaria book")
    return problems


def check_ownership(record: dict, source: str, snapshot: Snapshot) -> list[str]:
    """Which side Sefaria owns, and whether that side's ref resolves in its book."""
    # An extensionless path_2 names no book at all, so the tool never owns it.
    target = packaging_module().target_title_or_none(record["path_2"])
    source_book, target_book = snapshot.books.get(source), snapshot.books.get(target)
    if source_book and target_book:
        return ["both sides are Sefaria books; Sefaria supplies that link itself"]
    problems = []
    for field, title, book, required in (
        ("ref_1", source, source_book, "new_source_ref_required"),
        ("ref_2", target, target_book, "new_target_ref_required"),
    ):
        if field not in record:
            if book:
                problems.append(f"{required} -- {title!r} is Sefaria-owned, so the record must carry a stable {field}")
        elif not book:
            # The mirror image, and just as fatal.
            why = "is blacklisted, so it is" if title in snapshot.blacklisted else "is"
            problems.append(f"{field} side classification changed -- {title!r} {why} not a Sefaria book, "
                            f"so the record must not carry {field}")
        elif is_text(record[field]):
            reason = book.problem(record[field])
            if reason:
                problems.append(f"{field} {record[field]!r} does not resolve in {title!r}: {reason}")
    return problems


def strict_json(text: str) -> object:
    """Mirror Jackson's STRICT_DUPLICATE_DETECTION, which plain ``json`` lacks."""

    def unique(pairs: list[tuple[str, object]]) -> dict:
        record = dict(pairs)
        if len(record) != len(pairs):
            raise ValueError("duplicate key in a record")
        return record

    def no_constant(name: str) -> object:
        raise ValueError(f"{name} is not JSON")

    return json.loads(text, object_pairs_hook=unique, parse_constant=no_constant)


def check_file(workspace: Path, path: str, snapshot: Snapshot | None = None) -> tuple[list[str], list[str]]:
    """Return ``(certain problems, problems only the snapshot sees)``."""
    # The byte gate runs before parsing, exactly as the tool does: a CR makes the
    # document illegal even though json.loads is perfectly happy with it.
    certain = check_bytes(workspace, path)
    try:
        records = strict_json((workspace / path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [*certain, f"{path}: cannot parse ({exc})"], []
    if not isinstance(records, list):
        return [*certain, f"{path}: top level must be an array"], []

    source = Path(path).name.removesuffix("_links.json")
    by_snapshot: list[str] = []
    for index, record in enumerate(records):
        where = f"{path}[{index}]"
        if not isinstance(record, dict):
            certain.append(f"{where}: record must be an object")
            continue
        certain += [f"{where}: {problem}" for problem in check_fields(record)]
        if snapshot is not None and is_text(record.get("path_2")):
            by_snapshot += [f"{where}: {problem}" for problem in check_ownership(record, source, snapshot)]
    return certain, by_snapshot


def all_link_files(workspace: Path, roots: list[str]) -> list[str]:
    return [
        path.relative_to(workspace).as_posix()
        for root in roots
        for path in sorted((workspace / root).glob("*_links.json"))
    ]


def report(level: str, problems: list[str], limit: int) -> None:
    for problem in problems[:limit]:
        print(f"::{level}::{problem}")
    if len(problems) > limit:
        print(f"::{level}::... and {len(problems) - limit} more problem(s).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--workspace", default=".")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--base", help="check files that differ from this commit (usually the PR base)")
    scope.add_argument("--all", action="store_true", help="check every packaged links file")
    parser.add_argument("--max-report", type=int, default=25, help="maximum individual problems to print")
    args = parser.parse_args(argv)

    workspace = Path(args.workspace).resolve()
    config = load_config(workspace)
    assert_roots_intact(workspace, config)
    roots = synced_roots(config)
    files = all_link_files(workspace, roots) if args.all else changed_link_files(workspace, args.base, roots)
    if not files:
        print("No added or modified manual-link files; nothing to validate.")
        return 0

    snapshot = Snapshot.load(workspace)
    certain: list[str] = []
    by_snapshot: list[str] = []
    for path in files:
        found = check_file(workspace, path, snapshot)
        certain += found[0]
        by_snapshot += found[1]

    if snapshot is None:
        print(f"::warning::{SNAPSHOT_PATH} is missing; Sefaria titles and refs were not checked.")
    elif snapshot.is_current(workspace):
        certain += by_snapshot
    else:
        print(f"::warning::{SNAPSHOT_PATH} is of export {snapshot.tag}, not the one in {LINEAGE_NAME}: "
              f"what only the snapshot sees is a warning until refresh-sefaria-refs.yml runs.")
        report("warning", by_snapshot, args.max_report)

    books = len(snapshot.books) if snapshot else 0
    print(f"Validated {len(files)} manual-link file(s) against {books} Sefaria books: {len(certain)} problem(s).")
    if not certain:
        return 0
    report("error", certain, args.max_report)
    print(
        "\nThe weekly sync refuses to guess stable Sefaria identifiers. "
        "See docs/קישורים-וכותרות.md chapter 9 for the required ref_2 format.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
