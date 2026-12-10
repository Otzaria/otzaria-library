"""Synthetic tests for footnotes_to_sidecar.py (no real books)."""
import json
import tempfile
import unittest
from pathlib import Path

import footnotes_to_sidecar as fs


def run(text: str, **kw):
    """build על טקסט סינתטי; מחזיר (שורות גוף, שורות הערות, קישורים, דוח)."""
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "ספר - טקסט.txt"
        src.write_text(text, encoding="utf-8")
        out = Path(d) / "out"
        captured = {}
        orig = fs.Report.render

        def spy(self, title):
            captured["r"] = self
            return orig(self, title)

        fs.Report.render = spy
        try:
            import contextlib
            import io
            with contextlib.redirect_stdout(io.StringIO()):
                fs.build(src, "ספר", out, kw.get("join", True), kw.get("insert", True), 250, kw.get("bare", False))
        finally:
            fs.Report.render = orig
        base = (out / "ספר.txt").read_text(encoding="utf-8").split("\n")[:-1]
        notes = (out / "הערות על ספר.txt").read_text(encoding="utf-8").split("\n")[:-1]
        links = json.loads((out / "ספר_links.json").read_text(encoding="utf-8"))
        return base, notes, links, captured["r"]


BASIC = """<b>כותרת</b>
פסקה אחת עם הפניה1) ועוד הפניה2) וסוף.
פסקה שניה עם הפניה3).
<h2>הערות</h2>
1) מקור א. 2) מקור ב. 3) מקור ג.

"""


class Build(unittest.TestCase):
    def test_basic_links_and_markers(self):
        base, notes, links, rep = run(BASIC)
        self.assertEqual(len(base), 3)
        self.assertIn("הפניה<sup>1</sup> ועוד", base[1])
        self.assertEqual(notes, ["<sup>1</sup> מקור א.", "<sup>2</sup> מקור ב.", "<sup>3</sup> מקור ג."])
        self.assertEqual([(l["line_index_1"], l["line_index_2"]) for l in links], [(2, 1), (2, 2), (3, 3)])
        self.assertTrue(all(l["Conection Type"] == "footnotes" and "ref_2" not in l for l in links))
        self.assertEqual(rep.sections["error"], [])

    def test_paragraph_split_by_block_is_joined(self):
        text = "<b>כ</b>\nתחילת משפט עם הפניה1) שנמשך\n<h2>הערות</h2>\n1) מקור.\n\nבעמוד הבא ונגמר.\n"
        base, _, links, _ = run(text)
        self.assertEqual(len(base), 2)
        self.assertIn("שנמשך בעמוד הבא", base[1])
        self.assertEqual(links[0]["line_index_1"], 2)

    def test_misread_digit_is_aligned_and_fixed(self):
        text = "<b>כ</b>\nא1) ב2) ג3) ד14) ה5).\n<h2>הערות</h2>\n1) א. 2) ב. 3) ג. 4) ד. 5) ה.\n\n"
        base, notes, links, rep = run(text)
        self.assertIn("<sup>4</sup>", base[1])
        self.assertNotIn("<sup>14</sup>", base[1])
        self.assertEqual(len(links), 5)
        self.assertTrue(any("הותאם להערה 4" in x for x in rep.sections["fix"]))

    def test_repeated_marker_links_same_note_consecutively(self):
        text = ("<b>כ</b>\nא1) ב2).\nג3) ד.\nה2) ו.\n<h2>הערות</h2>\n1) א. 2) ב. 3) ג.\n\n")
        base, notes, links, _ = run(text)
        pairs = [(l["line_index_1"], l["line_index_2"]) for l in links]
        self.assertEqual(pairs, [(2, 1), (2, 2), (4, 2), (3, 3)])   # 2 חוזרת משורה 4
        self.assertEqual(len(notes), 3)

    def test_missing_marker_is_inserted_and_reported(self):
        text = "<b>כ</b>\nא1) ב ג3) ד.\n<h2>הערות</h2>\n1) א. 2) ב. 3) ג.\n\n"
        base, notes, links, rep = run(text)
        self.assertEqual(len(links), 3)
        self.assertIn("<sup>2</sup>", base[1])
        self.assertTrue(any("הוכנס סמן" in x for x in rep.sections["warn"]))

    def test_note_with_lost_number_is_split(self):
        text = "<b>כ</b>\nא1) ב2) ג3).\n<h2>הערות</h2>\n1) א. צ) ב. 3) ג.\n\n"
        _, notes, links, rep = run(text)
        self.assertEqual(len(notes), 3)
        self.assertEqual(len(links), 3)
        self.assertTrue(any("שוחזרה" in x for x in rep.sections["fix"]))

    def test_note_continuing_to_next_block_is_merged(self):
        text = ("<b>כ</b>\nא1) ב2).\n<h2>הערות</h2>\n1) תחילת\n\nגג.\n<h2>הערות</h2>\nסוף הערה. 2) ב.\n\n")
        _, notes, _, _ = run(text)
        self.assertEqual(len(notes), 2)
        self.assertIn("סוף הערה", notes[0])

    def test_junk_tags_are_cleaned(self):
        text = ('<b>כ</b>\nא<sup class="footnote-marker">1)</sup> ב<sup class="footnote-marker">2):</sup>\n'
                '<h2>הערות</h2>\n1) א.</sup><i class="footnote"> ב. 2) ג.</i>\n\n')
        base, notes, links, _ = run(text)
        self.assertEqual(len(links), 2)
        self.assertNotIn("class=", "\n".join(base))
        self.assertFalse(any("<i" in n or "</sup><" in n for n in notes))

    def test_bare_numbers_mode(self):
        text = "<b>כ</b>\nטקסט א 1 וטקסט ב 2. וטקסט ג 3.\n<h2>הערות</h2>\n1 מקור. 2 מקור. 3 מקור.\n\n"
        base, notes, links, _ = run(text, bare=True)
        self.assertEqual(len(links), 3)
        self.assertIn("א<sup>1</sup>", base[1])


class Check(unittest.TestCase):
    def _files(self, d, base, notes, links):
        (d / "b.txt").write_text(base, encoding="utf-8")
        (d / "n.txt").write_text(notes, encoding="utf-8")
        (d / "l.json").write_text(json.dumps(links), encoding="utf-8")
        return d / "b.txt", d / "n.txt", d / "l.json"

    def link(self, a, b):
        return {"line_index_1": a, "line_index_2": b, "heRef_2": "הערות", "path_2": "הערות על ב.txt",
                "Conection Type": "footnotes"}

    def test_clean_triplet(self):
        with tempfile.TemporaryDirectory() as d:
            f = self._files(Path(d), "<h1>ב</h1>\nא<sup>1</sup> ב<sup>2</sup>\n", "<sup>1</sup> x\n<sup>2</sup> y\n",
                            [self.link(2, 1), self.link(2, 2)])
            self.assertEqual([i for i in fs.check_files(*f) if i[0] != "info"], [])

    def test_unlinked_and_blank_note_are_errors(self):
        with tempfile.TemporaryDirectory() as d:
            f = self._files(Path(d), "<h1>ב</h1>\nא<sup>1</sup>\n", "<sup>1</sup> x\n<sup>2</sup> y\n<sup>3</sup>\n",
                            [self.link(2, 1)])
            errs = [m for lvl, m in fs.check_files(*f) if lvl == "error"]
            self.assertTrue(any("בלי קישור" in m for m in errs))
            self.assertTrue(any("בלי טקסט" in m for m in errs))

    def test_missing_marker_in_linked_line_warns(self):
        with tempfile.TemporaryDirectory() as d:
            f = self._files(Path(d), "<h1>ב</h1>\nאין סמן\n", "<sup>1</sup> x\n", [self.link(2, 1)])
            self.assertTrue(any("אין סמן" in m for lvl, m in fs.check_files(*f) if lvl == "warn"))


if __name__ == "__main__":
    unittest.main()
