"""The snapshot builder against a tiny export whose refs were worked out by hand."""

import json
import tempfile
import unittest
from pathlib import Path

import refresh_sefaria_refs as refresh
import validate_manual_links_refs as validator


def leaf(title, he_title, types, **extra):
    return {"title": title, "heTitle": he_title, "key": title, "depth": len(types), "addressTypes": types, **extra}


BOOKS = [
    # (schema, authors, text of merged.json)
    (leaf("Genesis", "בראשית", ["Perek", "Pasuk"]), [], [["א", "ב", "ג"], [], ["א", "", "ג"]]),
    (leaf("Ketubot", "כתובות", ["Talmud", "Integer"]), [], [[], [], ["א", "ב"], ["ג"]]),
    (leaf("Keter", "כתר", ["Integer", "Integer"]), [], ["פרק שלם", ["א"]]),
    (
        {
            "title": "Zohar", "heTitle": "ספר הזהר", "key": "Zohar",
            "nodes": [
                leaf("Preface", "הקדמה", ["Integer"]),
                leaf("", "", ["Integer", "Integer"], key="default", index_offsets_by_depth={"2": [0, 2]}),
                {"title": "Part", "heTitle": "חלק", "key": "Part", "nodes": [leaf("A", "א", ["Integer"])]},
            ],
        },
        [],
        {"Preface": "מחרוזת אחת", "": [["א", "ב"], ["ג"]], "Part": {"A": ["א"]}},
    ),
    (leaf("Blocked", 'ספר "חסום"', ["Integer"]), [], ["א"]),
    (leaf("By Author", "ספר של מחבר", ["Integer"]), [{"he": "פלוני", "slug": "ploni"}], ["א"]),
]


class RefreshTest(unittest.TestCase):
    def build(self, temporary, **resources):
        root = Path(temporary)
        for schema, authors, text in BOOKS:
            name = schema["title"].replace(" ", "_")
            write(root / f"export/schemas/{name}.json", {"title": schema["title"], "authors": authors, "schema": schema})
            write(root / f"export/json/{schema['title']}/merged.json", {"title": schema["title"], "text": text})
        write(root / "export/json/Keter/Declared.json", {"title": "Keter", "text": [["א", "ב"]]})
        write(root / "export/authors.json", [{"slug": "ploni", "titles": [{"lang": "he", "text": "הרב פלוני"}]}])
        lists = {
            "books_blacklist.txt": "# הערה\nספר חסום\n",
            "authors_blacklist.txt": "הרב פלוני\n",
            "preferred_versions.txt": "",
            **resources,
        }
        for name, content in lists.items():
            path = root / "library" / refresh.RESOURCES / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        write(root / refresh.AUTHOR_CHANGES, None)
        (root / refresh.AUTHOR_CHANGES).write_text("שם בספריא,שם קנוני\n", encoding="utf-8")
        return validator.Snapshot(refresh.build(root / "export", root / "library", root, "tag-1"))

    def test_the_snapshot_holds_exactly_the_refs_the_reader_emits(self):
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.build(temporary)
        self.assertEqual("tag-1", snapshot.tag)
        self.assertEqual({'ספר "חסום"', "ספר של מחבר"}, snapshot.blacklisted)
        self.assertEqual(
            {
                "Genesis": {"Genesis ": "1(1-3),3(1,3)"},
                "Ketubot": {"Ketubot ": "2a(1-2),2b(1)"},
                "Keter": {"Keter ": "1,2(1)"},
                "Zohar": {"Zohar, Preface,  ": ".", "Zohar,  ": "1(1-2),2(3)", "Zohar, Part, A,  ": "1"},
            },
            {book.title: dict(book.nodes) for book in snapshot.books.values()},
        )
        self.assertIsNone(snapshot.books["ספר הזהר"].problem("Zohar, Preface"))
        self.assertIsNone(snapshot.books["כתר"].problem("Keter 1"))

    def test_a_preferred_version_replaces_merged(self):
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.build(temporary, **{"preferred_versions.txt": "כתר | Declared.json\n"})
        self.assertEqual([("Keter ", "1(1-2)")], snapshot.books["כתר"].nodes)

    def test_the_selection_of_seforim_library_replaces_the_blacklists(self):
        """An allowlist: `Genesis` is on no blacklist, but nobody approved it."""
        approved = {"Ketubot": None, "Keter": ["Declared.json"], "Zohar": None, "Blocked": None, "By Author": None}
        decisions = {"format": 1, "books": [
            {"en": schema["title"], "decision": "allow" if schema["title"] in approved else "undecided",
             "text_from": approved.get(schema["title"])} for schema, _, _ in BOOKS]}
        with tempfile.TemporaryDirectory() as temporary:
            self.engine(temporary, decisions)
            snapshot = self.build(temporary)
            self.assertEqual({"בראשית"}, snapshot.blacklisted)
            self.assertEqual([("Keter ", "1(1-2)")], snapshot.books["כתר"].nodes)
            arguments = (Path(temporary) / "arguments.txt").read_text(encoding="utf-8")
            self.assertIn(f"--otzaria-library {temporary} ", arguments)

    def test_a_selection_that_fails_or_misses_a_book_stops_the_build(self):
        for decisions in (None, {"format": 2, "books": []}, {"format": 1, "books": []}):
            with self.subTest(decisions=decisions), tempfile.TemporaryDirectory() as temporary:
                self.engine(temporary, decisions)
                with self.assertRaises(refresh.ExportError):
                    self.build(temporary)

    @staticmethod
    def engine(temporary, decisions):
        """A stand-in for scripts/sefaria_selection.py; its own tests are in SeforimLibrary."""
        script = Path(temporary) / "library" / refresh.SELECTION
        script.parent.mkdir(parents=True)
        script.write_text(
            "import json, pathlib, sys\n"
            f"decisions = {decisions!r}\n"
            "if decisions is None: sys.exit(2)\n"
            f"pathlib.Path({temporary!r}, 'arguments.txt').write_text(' '.join(sys.argv), encoding='utf-8')\n"
            "pathlib.Path(sys.argv[-1]).write_text(json.dumps(decisions), encoding='utf-8')\n",
            encoding="utf-8")

    def test_missing_or_unsupported_blacklists_stop_the_build(self):
        for content in ("# ריק\n", "תיקייה/ספר\n"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as temporary:
                with self.assertRaises(refresh.ExportError):
                    self.build(temporary, **{"books_blacklist.txt": content})


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
