import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import validate_manual_links_refs as validator


REPOSITORY = Path(__file__).resolve().parents[2]
DICTA = "DictaToOtzaria/ערוך/links"


def config():
    return {
        "schema_version": 1,
        "seforim_tool_ref": "refs/heads/otzaria",
        "links_roots": [
            {"path": "Regular/links", "expected_state": "present"},
            {"path": "MoreBooks/links", "expected_state": "present"},
            {"path": DICTA, "expected_state": "present"},
            {"path": "Absent/links", "expected_state": "absent"},
        ],
        "bootstrap_adapters": {"MoreBooks/links": "morebooks_heref_v1"},
    }


def workspace_with(temporary):
    workspace = Path(temporary)
    (workspace / validator.CONFIG_NAME).write_text(
        json.dumps(config(), ensure_ascii=False), encoding="utf-8"
    )
    return workspace


def write_records(workspace, relative, records):
    # indent=2 is how the committed link files are formatted; git's rename
    # similarity is line-based, so the fixture must match to behave like one.
    path = workspace / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return relative


def git(workspace, *args):
    return subprocess.run(
        ["git", *args], cwd=workspace, check=True, capture_output=True
    ).stdout.decode("utf-8")


def git_fixture(workspace):
    """A repository whose rename detection does not depend on the caller's config."""
    git(workspace, "init", "-q", "-b", "main")
    git(workspace, "config", "user.email", "gate@example.invalid")
    git(workspace, "config", "user.name", "gate")
    git(workspace, "config", "commit.gpgsign", "false")
    git(workspace, "config", "diff.renames", "true")


NOACH = "15(118-121),16(122-150)"
SNAPSHOT = "\n".join([
    "# comment",
    "#sefaria_tag\texport-1",
    # A default schema node next to named ones: comma and two spaces.
    "B\tשמלה חדשה\tSimlah Chadashah",
    "N\tSimlah Chadashah, Introduction,  \t1-4",
    "N\tSimlah Chadashah,  \t1(1-14),2(1-9,11)",
    # A complex schema: the node loop appends ", " and processNode one more space.
    "B\tזוהר חדש\tZohar Chadash",
    "N\tZohar Chadash, Vaetchanan,  \t1-9",
    "B\tספר הזהר\tZohar",
    f"N\tZohar, Noach,  \t{NOACH}",
    # A simple schema whose *title* happens to contain a comma: single space.
    "B\tשולחן ערוך, אורח חיים\tShulchan Arukh, Orach Chayim",
    "N\tShulchan Arukh, Orach Chayim \t50(1)",
    "B\tכתובות\tKetubot",
    "N\tKetubot \t2a(1-9),2b(1-3)",
    'B\tרש"י על שבת\tRashi on Shabbat',
    "N\tRashi on Shabbat \t2a(1(1-3),2(1))",
    # A node stored as one string: its ref is the bare prefix.
    "B\tפתיחה\tOpening",
    "N\tOpening, Preface,  \t.",
    "B\tפסקי הסידור\tPiskei HaSiddur",
    "N\tPiskei HaSiddur, Arvit,  \t1-5",
    "N\tPiskei HaSiddur, Arvit,  \t1-5",
    "X\tאוצר מדרשים\tOtzar Midrashim",
]) + "\n"


def snapshot():
    return validator.Snapshot(SNAPSHOT)


class RefResolutionTest(unittest.TestCase):
    """A ref resolves only as an exact address of the book its record names."""

    def problem(self, he_title, ref):
        return snapshot().books[he_title].problem(ref)

    def test_generator_form_is_accepted(self):
        for title, ref in (
            ("שמלה חדשה", "Simlah Chadashah,  1:2"),
            ("שמלה חדשה", "Simlah Chadashah,  2:11"),
            ("שמלה חדשה", "Simlah Chadashah, Introduction,  4"),
            ("זוהר חדש", "Zohar Chadash, Vaetchanan,  1"),
            ("ספר הזהר", "Zohar, Noach,  16:122"),
            ("כתובות", "Ketubot 2b:3"),
            ('רש"י על שבת', "Rashi on Shabbat 2a:1:3"),
            ("שולחן ערוך, אורח חיים", "Shulchan Arukh, Orach Chayim 50:1"),
            ("פתיחה", "Opening, Preface"),
        ):
            with self.subTest(ref=ref):
                self.assertIsNone(self.problem(title, ref))

    def test_a_misspelled_or_unknown_book_is_rejected_by_its_own_target(self):
        for ref in ("Simlah Chadasha 1:2", "Nonsense 1:2", "Ketubot 2a:1"):
            with self.subTest(ref=ref):
                self.assertIn("'Simlah Chadashah'", self.problem("שמלה חדשה", ref))

    def test_an_address_the_book_does_not_have_is_rejected(self):
        for title, ref in (
            ("שמלה חדשה", "Simlah Chadashah,  999:2"),
            ("שמלה חדשה", "Simlah Chadashah,  1:15"),
            ("שמלה חדשה", "Simlah Chadashah,  2:10"),
            ("שמלה חדשה", "Simlah Chadashah, Introduction,  1:1"),
            ("כתובות", "Ketubot 2:1"),
            ("כתובות", "Ketubot 3a:1"),
        ):
            with self.subTest(ref=ref):
                self.assertIn("has no address", self.problem(title, ref))

    def test_a_whole_section_is_not_a_segment(self):
        self.assertIn("whole section", self.problem("כתובות", "Ketubot 2a"))

    def test_an_address_the_book_has_twice_is_rejected(self):
        self.assertIn("2 nodes", self.problem("פסקי הסידור", "Piskei HaSiddur, Arvit,  2"))

    def test_wrong_separators_are_rejected_with_the_exact_prefix(self):
        for title, ref, prefix in (
            ("שמלה חדשה", "Simlah Chadashah 1:2", "Simlah Chadashah,  "),
            ("שמלה חדשה", "Simlah Chadashah, 1:2", "Simlah Chadashah,  "),
            ("זוהר חדש", "Zohar Chadash, Vaetchanan 1", "Zohar Chadash, Vaetchanan,  "),
            ("שולחן ערוך, אורח חיים", "Shulchan Arukh, Orach Chayim,  50:1", "Shulchan Arukh, Orach Chayim "),
        ):
            with self.subTest(ref=ref):
                self.assertIn(f"Expected {prefix!r} (", self.problem(title, ref))

    def test_local_paragraph_number_under_an_offset_is_rejected_with_the_real_range(self):
        self.assertIn("29 from 122 to 150", self.problem("ספר הזהר", "Zohar, Noach,  16:1"))


class RecordContractTest(unittest.TestCase):
    """Fields the refresh rejects whichever books are involved."""

    LOCAL = {"line_index_1": 1, "line_index_2": 2, "heRef_2": "מקור א", "path_2": "מקור.txt"}

    def fields(self, **changes):
        record = {**self.LOCAL, **changes}
        return validator.check_fields({key: value for key, value in record.items() if value is not ...})

    def test_a_plain_local_record_passes_with_start_and_end(self):
        self.assertEqual([], self.fields())
        self.assertEqual([], self.fields(start=0, end=5, line_index_1=3.0))

    def test_required_fields(self):
        for changes in (
            {"line_index_1": ...}, {"line_index_1": 0}, {"line_index_2": "7"}, {"line_index_2": True},
            {"line_index_2": 1.5}, {"heRef_2": " "}, {"heRef_2": ...}, {"path_2": ...}, {"start": -1},
            {"anchor_context": {"before": "א"}},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(1, len(self.fields(**changes)))

    def test_ranges_and_anchors_on_a_sefaria_link(self):
        self.assertIn("unsupported_sefaria_range", self.fields(ref_2="Ketubot 2a:1", end=4)[0])
        self.assertIn("start is not allowed", self.fields(ref_2="Ketubot 2a:1", start=4)[0])
        self.assertIn("appear together", self.fields(ref_1="Ketubot 2a:1", start=4)[0])
        self.assertIn("appear together", self.fields(ref_1="Ketubot 2a:1", anchor_src_hash="sha256:0")[0])
        self.assertEqual([], self.fields(ref_1="Ketubot 2a:1", start=4, anchor_src_hash="sha256:0"))

    def test_duplicate_keys_are_rejected_like_the_strict_parser(self):
        with self.assertRaises(ValueError):
            validator.strict_json('[{"ref_2": "a", "ref_2": "b"}]')


class ByteContractTest(unittest.TestCase):
    """ManualLinksDocument.read rejects these before JSON parsing even starts."""

    def check(self, payload: bytes):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "a_links.json").write_bytes(payload)
            return validator.check_bytes(workspace, "a_links.json")

    def test_lf_only_is_accepted(self):
        self.assertEqual(self.check(b'[\n  {}\n]\n'), [])

    def test_crlf_is_rejected(self):
        problems = self.check(b'[\r\n  {}\r\n]\r\n')
        self.assertEqual(len(problems), 1)
        self.assertIn("CRLF", problems[0])

    def test_bom_is_rejected(self):
        self.assertTrue(any("BOM" in p for p in self.check(b'\xef\xbb\xbf[]\n')))

    def test_a_second_trailing_newline_is_rejected(self):
        self.assertTrue(any("trailing" in p for p in self.check(b'[]\n\n')))


class CommittedSnapshotTest(unittest.TestCase):
    """The committed snapshot must know what the last weekly refresh resolved."""

    def test_the_cases_that_reached_the_weekly_refresh(self):
        books = validator.Snapshot.load(REPOSITORY).books
        self.assertIsNone(books["שמלה חדשה"].problem("Simlah Chadashah,  1:2"))
        for ref in ("Simlah Chadasha 1:2", "Nonsense 1:2", "Simlah Chadashah,  999:2", "Simlah Chadashah 1:2"):
            self.assertIsNotNone(books["שמלה חדשה"].problem(ref), ref)


class ValidateManualLinksRefsTest(unittest.TestCase):
    def test_adapter_roots_are_checked_after_lineage_exists(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = workspace_with(temporary)

            self.assertEqual(
                ["Regular/links", "MoreBooks/links", DICTA],
                validator.synced_roots(validator.load_config(workspace)),
            )

    def test_invalid_config_is_a_loud_failure_not_a_skip(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            broken = config()
            broken["links_roots"][0]["expected_state"] = "maybe"
            (workspace / validator.CONFIG_NAME).write_text(
                json.dumps(broken, ensure_ascii=False), encoding="utf-8"
            )

            with self.assertRaises(ValueError):
                validator.load_config(workspace)

    def problems(self, record, name="ספר מקומי"):
        """``(certain, by_snapshot)`` for one otherwise valid record of a links file."""
        with tempfile.TemporaryDirectory() as temporary:
            workspace = workspace_with(temporary)
            relative = write_records(
                workspace,
                f"MoreBooks/links/{name}_links.json",
                [{"line_index_1": 1, "line_index_2": 3, "heRef_2": "מקור", **record}],
            )
            return validator.check_file(workspace, relative, snapshot())

    def test_the_side_sefaria_owns_must_carry_a_ref_that_resolves(self):
        cases = (
            ("ספר מקומי", {"path_2": "כתובות.txt"}, "new_target_ref_required"),
            # The comparison is verbatim: no gershayim folding in either direction.
            ("ספר מקומי", {"path_2": 'רש"י על שבת.txt'}, "new_target_ref_required"),
            ("ספר מקומי", {"path_2": 'רש"י על שבת.txt', "ref_2": "Rashi on Shabbat 2a:1:1"}, None),
            ("ספר מקומי", {"path_2": "רשי על שבת.txt", "ref_2": "Rashi on Shabbat 2a:1:1"}, "ref_2 side"),
            ("ספר מקומי", {"path_2": "רשי על שבת.txt"}, None),
            ("ספר מקומי", {"path_2": "שמלה חדשה.txt", "ref_2": "Simlah Chadasha 1:2"}, "does not resolve"),
            # Mirrors targetTitleOrNull: without .txt the value addresses no book at all.
            ("ספר מקומי", {"path_2": 'רש"י על שבת'}, None),
            ("ספר מקומי", {"path_2": "אוצר מדרשים.txt"}, None),
            ("ספר מקומי", {"path_2": "אוצר מדרשים.txt", "ref_2": "Otzar Midrashim 1"}, "blacklisted"),
            ("כתובות", {"path_2": "ספר אחר.txt"}, "new_source_ref_required"),
            ("כתובות", {"path_2": "ספר אחר.txt", "ref_1": "Ketubot 2a:1"}, None),
            ("כתובות", {"path_2": "ספר אחר.txt", "ref_1": "Ketubot 9a:1"}, "does not resolve"),
            ("ספר מקומי", {"path_2": "ספר אחר.txt", "ref_1": "Ketubot 2a:1"}, "ref_1 side"),
            ("כתובות", {"path_2": "שמלה חדשה.txt", "ref_1": "Ketubot 2a:1"}, "both sides"),
        )
        for name, record, expected in cases:
            with self.subTest(name=name, record=record):
                certain, by_snapshot = self.problems(record, name)
                self.assertEqual([], certain)
                self.assertEqual(0 if expected is None else 1, len(by_snapshot), by_snapshot)
                if expected:
                    self.assertIn(expected, by_snapshot[0])

    def test_a_blank_ref_2_fails_without_any_snapshot(self):
        for blank in ("", " ", None):
            with self.subTest(blank=blank):
                certain, by_snapshot = self.problems({"path_2": "כתובות.txt", "ref_2": blank})
                self.assertEqual([], by_snapshot)
                self.assertEqual(1, len(certain))
                self.assertIn("ref_2 is empty", certain[0])

    def run_main(self, *, tag, ref="Simlah Chadashah,  999:2", with_snapshot=True):
        """Exit status and output of ``--all`` over one record that needs the snapshot."""
        with tempfile.TemporaryDirectory() as temporary:
            workspace = workspace_with(temporary)
            for root in validator.synced_roots(validator.load_config(workspace)):
                write_records(workspace, f"{root}/{root.split('/')[0]}_links.json", [])
            write_records(
                workspace,
                "MoreBooks/links/ספר_links.json",
                [{"line_index_1": 1, "line_index_2": 3, "heRef_2": "מקור", "path_2": "שמלה חדשה.txt", "ref_2": ref}],
            )
            (workspace / validator.LINEAGE_NAME).write_text(json.dumps({"sefaria": {"tag": tag}}), encoding="utf-8")
            if with_snapshot:
                path = workspace / validator.SNAPSHOT_PATH
                path.parent.mkdir(parents=True)
                path.write_text(SNAPSHOT, encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                status = validator.main(["--workspace", str(workspace), "--all"])
            return status, output.getvalue()

    def test_a_current_snapshot_fails_the_run(self):
        status, output = self.run_main(tag="export-1")
        self.assertEqual(1, status)
        self.assertIn("::error::MoreBooks/links/ספר_links.json[0]: ref_2", output)
        self.assertEqual(0, self.run_main(tag="export-1", ref="Simlah Chadashah,  1:2")[0])

    def test_a_stale_or_missing_snapshot_only_warns(self):
        status, output = self.run_main(tag="export-2")
        self.assertEqual(0, status)
        self.assertIn("::warning::MoreBooks/links/ספר_links.json[0]: ref_2", output)
        status, output = self.run_main(tag="export-1", with_snapshot=False)
        self.assertEqual(0, status)
        self.assertIn("is missing", output)

    def test_a_blank_ref_fails_whatever_the_snapshot(self):
        self.assertEqual(1, self.run_main(tag="export-2", ref="")[0])
        self.assertEqual(1, self.run_main(tag="export-1", ref="", with_snapshot=False)[0])

    def test_a_renamed_and_rewritten_file_is_still_validated(self):
        # git calls this R, not M: an A/M-only filter waved the rewrite through.
        with tempfile.TemporaryDirectory() as temporary:
            workspace = workspace_with(temporary)
            git_fixture(workspace)
            old = write_records(
                workspace,
                "MoreBooks/links/וזה לשונו - שובבי''ם_links.json",
                [
                    {"path_1": "אורח חיים.txt", "line_index_1": index,
                     "path_2": "רש״י על שבת.txt", "line_index_2": index}
                    for index in range(120)
                ],
            )
            git(workspace, "add", "-A")
            git(workspace, "commit", "-qm", "base")
            base = git(workspace, "rev-parse", "HEAD").strip()

            new = "MoreBooks/links/וזה לשונו - שובבי״ם_links.json"
            git(workspace, "mv", old, new)
            write_records(
                workspace,
                new,
                [
                    {"path_1": "אורח חיים.txt", "line_index_1": index,
                     "path_2": 'רש"י על שבת.txt', "line_index_2": index}
                    for index in range(120)
                ],
            )
            git(workspace, "add", "-A")
            git(workspace, "commit", "-qm", "rename and rewrite")

            # Guard the fixture: the whole point is a change git classifies as R.
            status = git(workspace, "diff", "--name-status", base, "HEAD", "--")
            self.assertTrue(status.startswith("R"), status)

            roots = validator.synced_roots(validator.load_config(workspace))
            self.assertEqual([new], validator.changed_link_files(workspace, base, roots))
            _, by_snapshot = validator.check_file(workspace, new, snapshot())
            self.assertEqual(120, len(by_snapshot))

    def test_a_deleted_required_root_is_caught_though_no_file_is_checked(self):
        # A deletion carries no records, but an absent required root aborts the sync.
        with tempfile.TemporaryDirectory() as temporary:
            workspace = workspace_with(temporary)
            config = validator.load_config(workspace)
            for root in validator.synced_roots(config):
                write_records(workspace, f"{root}/example_links.json", [])
            validator.assert_roots_intact(workspace, config)

            (workspace / "MoreBooks/links/example_links.json").unlink()
            (workspace / "MoreBooks/links").rmdir()

            with self.assertRaises(ValueError):
                validator.assert_roots_intact(workspace, config)


if __name__ == "__main__":
    unittest.main()
