# -*- coding: utf-8 -*-
"""Offline contract tests for the ForDB name validator.

The audited cycle (33987355439) shipped seven warning lines every run:
three `book_renames.csv` rows that never matched a book, and thirteen
`generations.csv` titles skipped by `SeedGenerations`.  All of them passed
`validate_fordb_book_names.py` because every check there compares in the
*sanitized* space (`sanitize_title` deletes quotes), while the real consumers
(`applyGenerations`, `renameBookTitle`, `applyMetadata`) compare `book.title`
with an exact string equality.  These tests pin the two checks that close that
gap, and run entirely offline: no Sefaria API, no seforim.db.
"""

import csv
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import validate_fordb_book_names as validator


GERESH = "׳"
GERSHAYIM = "״"


class DbTitleTest(unittest.TestCase):
    """`db_title` must mirror Generator.normalizeHebrewLabel + normalizeBookTitle."""

    def test_quote_forms_fold_to_gershayim(self):
        cases = {
            'הגהות הב"ח על מסכת ברכות': "הגהות הב" + GERSHAYIM + "ח על מסכת ברכות",
            "חידושי ופירושי מהרי''ק": "חידושי ופירושי מהרי" + GERSHAYIM + "ק",
            "נר שמואל ח" + GERESH + GERESH + "א": "נר שמואל ח" + GERSHAYIM + "א",
            "מדרש אלפ''א ביתו''ת": "מדרש אלפ" + GERSHAYIM + "א ביתו" + GERSHAYIM + "ת",
        }
        for raw, expected in cases.items():
            self.assertEqual(validator.db_title(raw), expected, raw)

    def test_curly_quotes_and_backtick_are_normalized(self):
        self.assertEqual(validator.db_title("תוספות רי”ד"), "תוספות רי" + GERSHAYIM + "ד")
        self.assertEqual(validator.db_title("ר’ סעדיה"), "ר' סעדיה")
        self.assertEqual(validator.db_title("ר`ן"), "ר" + GERESH + "ן")

    def test_whitespace_is_collapsed_and_trimmed(self):
        self.assertEqual(validator.db_title("  ראש יוסף על  ברכות "), "ראש יוסף על ברכות")

    def test_non_ascii_whitespace_survives_the_collapse(self):
        """Kotlin's `"\\s+".toRegex()` is java.util.regex without
        UNICODE_CHARACTER_CLASS, so it never matches NBSP.  A Unicode-aware `\\s`
        here would invent a title the generator cannot produce, and
        `find_spelling_drift` would then demand a spelling the DB cannot hold."""
        nbsp = "\u00a0"
        self.assertEqual(validator.db_title("שער" + nbsp + "המלך"), "שער" + nbsp + "המלך")
        # ASCII runs on either side still collapse; the NBSP between them does not.
        self.assertEqual(
            validator.db_title("שער  " + nbsp + "  המלך"), "שער " + nbsp + " המלך"
        )
        # Kotlin's trim() (isWhitespace || isSpaceChar) and Python's strip() both do
        # treat NBSP as an edge space, so the two agree there and nothing is needed.
        self.assertEqual(validator.db_title(nbsp + "שער המלך" + nbsp), "שער המלך")

    def test_tanakh_special_case(self):
        self.assertEqual(validator.db_title("תנך"), "תנ" + GERSHAYIM + "ך")
        self.assertEqual(validator.db_title('תנ"ך'), "תנ" + GERSHAYIM + "ך")

    def test_gershayim_and_geresh_survive_untouched(self):
        # normalizeHebrewLabel does NOT strip Hebrew punctuation - unlike
        # sanitize_title, which builds the file name.
        title = "הגהות הגרי" + GERSHAYIM + "ב על אבות דרבי נתן"
        self.assertEqual(validator.db_title(title), title)
        self.assertNotEqual(validator.sanitize_title(title), title)


class SpellingDriftTest(unittest.TestCase):
    def setUp(self):
        self.packaged = {
            validator.sanitize_title("הגהות הב" + GERSHAYIM + "ח על מסכת ברכות"): {
                "הגהות הב" + GERSHAYIM + "ח על מסכת ברכות"
            },
            validator.sanitize_title("נר שמואל ח" + GERSHAYIM + "א"): {"נר שמואל ח" + GERSHAYIM + "א"},
            "ambiguous": {"א", "ב"},
        }

    def test_ascii_quote_spelling_is_reported_with_the_required_form(self):
        drift = validator.find_spelling_drift(
            [("שורה 1303", 'הגהות הב"ח על מסכת ברכות')], self.packaged
        )
        self.assertEqual(
            drift,
            [("שורה 1303", 'הגהות הב"ח על מסכת ברכות', "הגהות הב" + GERSHAYIM + "ח על מסכת ברכות")],
        )

    def test_exact_spelling_is_accepted(self):
        entries = [("שורה 1", "נר שמואל ח" + GERSHAYIM + "א")]
        self.assertEqual(validator.find_spelling_drift(entries, self.packaged), [])

    def test_unknown_and_empty_names_are_ignored(self):
        entries = [("שורה 1", "ספר שאינו בספרייה"), ("שורה 2", ""), ("שורה 3", None)]
        self.assertEqual(validator.find_spelling_drift(entries, self.packaged), [])

    def test_ambiguous_keys_are_skipped(self):
        # Two packaged files with the same sanitized key: the required spelling is
        # not knowable, and find_packaged_duplicates already reports the collision.
        self.assertEqual(validator.find_spelling_drift([("x", "ambiguous")], self.packaged), [])


class DeadRenameTest(unittest.TestCase):
    # The exact strings from the audited run: the ForDB source lost the gershayim
    # of רד"ק when Sefaria's punctuated heTitle became the book title.
    STALE_SOURCE = "רדק על דברי הימים א" + GERESH
    LIVE_TITLE = 'רד"ק על דברי הימים א' + GERESH

    def test_punctuation_only_variant_is_reported_as_dead(self):
        dead = validator.find_dead_renames(
            [(2, self.STALE_SOURCE, "רדק על דברי הימים א")], {self.LIVE_TITLE}
        )
        self.assertEqual(dead, [(2, self.STALE_SOURCE, "רדק על דברי הימים א", self.LIVE_TITLE)])

    def test_live_source_is_accepted(self):
        pairs = [(5, "חומת אנך על דברי הימים א'", "חומת אנך על דברי הימים א")]
        self.assertEqual(validator.find_dead_renames(pairs, {"חומת אנך על דברי הימים א'"}), [])

    def test_already_applied_rename_is_accepted(self):
        pairs = [(5, "חומת אנך על דברי הימים א'", "חומת אנך על דברי הימים א")]
        self.assertEqual(validator.find_dead_renames(pairs, {"חומת אנך על דברי הימים א"}), [])

    def test_a_partial_title_list_never_accuses(self):
        # No variant to name => stay silent. SEFARIA_FETCH=0 leaves only the
        # packaged Otzaria titles, and a partial list must not invent failures.
        self.assertEqual(validator.find_dead_renames([(2, self.STALE_SOURCE, "x")], set()), [])


class SefariaDisplayTitleTest(unittest.TestCase):
    """`sefaria_display_title` must mirror sefariaDisplayTitle in SefariaBookTitles.kt."""

    def test_maharsha_collections_get_the_author_prefix(self):
        self.assertEqual(
            validator.sefaria_display_title("חידושי אגדות על חולין", "Chidushei Agadot"),
            'מהרש"א - חידושי אגדות על חולין',
        )
        self.assertEqual(
            validator.sefaria_display_title("חדושי הלכות על שבת", "Chidushei Halachot"),
            'מהרש"א - חדושי הלכות על שבת',
        )

    def test_a_title_that_already_names_him_is_kept(self):
        title = 'מהרש"א חידושי אגדות על ברכות'
        self.assertEqual(validator.sefaria_display_title(title, "Chidushei Agadot"), title)

    def test_other_books_keep_their_title(self):
        self.assertEqual(validator.sefaria_display_title('רש"י על ברכות', "Rashi"), 'רש"י על ברכות')
        self.assertEqual(validator.sefaria_display_title("ברכות", None), "ברכות")

    INDEX = [{"contents": [
        {"heTitle": "חידושי אגדות על ברכות", "collectiveTitle": "Chidushei Agadot"},
        {"heTitle": "ברכות"},
    ]}]

    def test_the_index_yields_only_the_db_title(self):
        # heTitle of a prefixed book is not a book.title: a row under it would match nothing.
        self.assertEqual(
            validator.index_titles(self.INDEX),
            {'מהרש"א - חידושי אגדות על ברכות', "ברכות"},
        )

    def test_display_renames_list_only_prefixed_books(self):
        self.assertEqual(
            validator.index_display_renames(self.INDEX),
            {"חידושי אגדות על ברכות": 'מהרש"א - חידושי אגדות על ברכות'},
        )


class PendingRenameMapTest(unittest.TestCase):
    """A PR that renames a book file must be checked as it will be after merge."""

    def resolution(self, old, new):
        rename = validator.book_renames_follow.BookRename(
            old_title=old, new_title=new, old_path=old + ".txt",
            new_path=new + ".txt", commit="0" * 40,
        )
        return validator.book_renames_follow.RenameResolution(renames={old: rename})

    def test_report_only_maps_the_old_name_to_the_new_one(self):
        mapping = validator.pending_rename_map(
            self.resolution("הזוהר המתורגם - בראשית", "הזהר המתורגם - בראשית"), applied=False
        )
        self.assertEqual(mapping["הזוהר המתורגם - בראשית"], "הזהר המתורגם - בראשית")

    def test_the_db_spelling_of_the_old_name_is_mapped_too(self):
        mapping = validator.pending_rename_map(self.resolution('הב"ח', 'ב"ח'), applied=False)
        old_db = validator.sanitize_title(validator.db_title('הב"ח'))
        self.assertEqual(mapping[old_db], validator.sanitize_title(validator.db_title('ב"ח')))

    def test_nothing_is_mapped_once_the_fix_applied_the_renames(self):
        self.assertEqual(validator.pending_rename_map(self.resolution("א", "ב"), applied=True), {})


class SourceScopedNoticeTest(unittest.TestCase):
    # This non-Havrouta notes book also exists standalone in the published DB.
    TITLE = "הערות על שיעורי הגרדש על בבא בתרא"
    ROOT = "MoreBooks/ספרים/אוצריא/"

    def books(self, titles, renames=()):
        paths = [self.ROOT + title + ".txt" for title in titles]
        with patch.object(validator, "list_tracked_paths", return_value=paths):
            return validator.packaged_titles_by_source(renames)

    def check_row(self, source, title, books, value_column=None, value=None):
        column = value_column or "text"
        if value is None:
            value = "1" if value_column else "באנר"
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "notice.csv")
            with open(path, "w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["sourceName", "bookName", column])
                writer.writerow([source, title, value])
            return validator.check_source_scoped_rows(path, books, {}, value_column)

    def test_standalone_notes_are_valid_for_both_notice_tables(self):
        # Even the presence of the base file does not prove that links are complete
        # or content is safe to merge. Only the generator can decide that.
        books = self.books([self.TITLE, self.TITLE.removeprefix("הערות על ")])
        for column in (None, "level"):
            with self.subTest(column=column):
                self.assertEqual(self.check_row("MoreBooks", self.TITLE, books, column), ([], [], []))

    def test_final_title_may_start_with_notes_prefix_after_rename(self):
        books = self.books(["ספר עצמאי"], [(2, "ספר עצמאי", self.TITLE)])
        self.assertEqual(self.check_row("MoreBooks", self.TITLE, books, "level"), ([], [], []))

    def test_private_source_notes_remain_a_warning(self):
        errors, unresolved, foreign = self.check_row("PrivateBooks", self.TITLE, {}, "level")
        self.assertEqual((errors, unresolved), ([], []))
        self.assertEqual(len(foreign), 1)
        self.assertEqual(foreign[0][1], "PrivateBooks")

    def test_missing_wrong_source_and_inexact_notes_titles_are_unresolved(self):
        punctuated = "הערות על פסקי תלמיד הרשב״א"
        books = self.books([self.TITLE, punctuated])
        cases = (
            ("MoreBooks", "הערות על ספר שאינו קיים"),
            ("KSK", self.TITLE),
            ("MoreBooks", punctuated.replace("״", '"')),
        )
        for source, title in cases:
            with self.subTest(source=source, title=title):
                errors, unresolved, foreign = self.check_row(source, title, books, "level")
                self.assertEqual((errors, foreign), ([], []))
                self.assertEqual(len(unresolved), 1)
                self.assertEqual(unresolved[0][1], title)

    def test_standalone_notes_still_require_a_valid_protection_level(self):
        errors, unresolved, foreign = self.check_row(
            "MoreBooks", self.TITLE, self.books([self.TITLE]), "level", "0"
        )
        self.assertEqual((unresolved, foreign), ([], []))
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0][1], "0")


class PartialBooksTest(unittest.TestCase):
    """partial_books.csv: one existing book per row, never a whole source."""

    def check(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "partial_books.csv")
            if text is not None:
                with open(path, "w", encoding="utf-8", newline="") as handle:
                    handle.write(text)
            return validator.check_partial_rows(path)

    def test_a_missing_file_a_bare_header_and_distinct_rows_are_valid(self):
        for text in (None, '"sourceName","bookName"\n', "sourceName,bookName\nMoreBooks,א\nKSK,א\nMoreBooks,ב\n"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), [])

    def test_a_wrong_header_an_empty_name_and_a_repeated_row_fail(self):
        self.assertEqual(self.check("bookName,sourceName\n")[0][0], "כותרת")
        self.assertEqual(self.check("sourceName,bookName,level\n")[0][0], "כותרת")
        for row in ("MoreBooks,", 'MoreBooks," "', ",א"):
            with self.subTest(row=row):
                (error,) = self.check(f"sourceName,bookName\n{row}\n")
                self.assertEqual(error[0], "שורה 2")
                self.assertIn("אי אפשר לסמן מקור שלם", error[2])
        (error,) = self.check("sourceName,bookName\nMoreBooks,א\nKSK,א\nMoreBooks,א\n")
        self.assertEqual(error, ("שורה 4", ["MoreBooks", "א"], "הספר כבר רשום בשורה 2"))

    def test_sefaria_titles_join_the_sources_after_book_renames(self):
        self.assertEqual(validator.with_sefaria_titles({"KSK": {}}, None, []), {"KSK": {}})
        titles = validator.with_sefaria_titles({"KSK": {}}, {'שם "ישן"', "אחר"}, [(1, 'שם "ישן"', "שם חדש")])
        self.assertEqual(titles, {"KSK": {}, "Sefaria": {"שם חדש": {"שם חדש"}, "אחר": {"אחר"}}})

    def test_the_committed_file_is_valid(self):
        self.assertTrue(os.path.exists(validator.PARTIAL_BOOKS))
        self.assertEqual(validator.check_partial_rows(validator.PARTIAL_BOOKS), [])


class OptionalCommentatorTitlesTest(unittest.TestCase):
    PATH = "ForDB/commentator_collective_titles.csv"
    HEADERS = {
        "ForDB/book_info.csv": "bookName,authorName,generationName,subGenerationName,startYear,endYear",
        "ForDB/book_moves.csv": "name,Source path,Destination path",
        "ForDB/sefaria_metadata_changes.csv": "categoryPath,title,author,heShortDesc,heDesc,heDescNew",
    }

    def preflight(self, files):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "ForDB"))
            for name, header in files.items():
                with open(os.path.join(root, name), "w", encoding="utf-8", newline="") as handle:
                    handle.write(header + "\n")
            book_info = os.path.join(root, "ForDB/book_info.csv")
            with patch.object(validator, "REPO_ROOT", root), patch.object(validator, "BOOK_INFO", book_info):
                validator.preflight_csv_inputs()

    def test_the_file_is_an_optional_rename_target(self):
        targets = {t.path: t for t in validator.book_renames_follow.CSV_TARGETS}
        self.assertTrue(targets[self.PATH].optional)
        self.assertFalse(targets["ForDB/book_info.csv"].optional)

    def test_a_missing_file_passes_preflight_but_a_missing_required_one_fails(self):
        self.preflight(self.HEADERS)
        self.preflight({**self.HEADERS, self.PATH: "bookName,collectiveTitleHe,collectiveTitleEn"})
        with self.assertRaises(FileNotFoundError):
            self.preflight({k: v for k, v in self.HEADERS.items() if k != "ForDB/book_moves.csv"})

    def test_book_info_accepts_six_or_eleven_columns_only(self):
        extended = self.HEADERS["ForDB/book_info.csv"] + ",topics,pubDate,pubPlace,description,proofread"
        self.preflight({**self.HEADERS, "ForDB/book_info.csv": extended})
        for header in (extended + ",extra", self.HEADERS["ForDB/book_info.csv"] + ",topics"):
            with self.subTest(header=header), self.assertRaises(ValueError):
                self.preflight({**self.HEADERS, "ForDB/book_info.csv": header})


class CategoryDescriptionPathsTest(unittest.TestCase):
    """A shelf row is read after category_renames.csv: a path that still carries a renamed
    (merged-away) category title, or the same path twice, aborts SeedAllMetadata mid-build."""

    HEADER = ["categoryPath", "heShortDesc", "heDesc", "heShortDescNew", "heDescNew"]

    def check(self, renames, paths):
        with tempfile.TemporaryDirectory() as tmp:
            renames_path = os.path.join(tmp, "category_renames.csv")
            with open(renames_path, "w", encoding="utf-8", newline="") as handle:
                csv.writer(handle, lineterminator="\r\n").writerows(renames)
            descriptions_path = os.path.join(tmp, "sefaria_category_changes.csv")
            with open(descriptions_path, "w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
                writer.writerow(self.HEADER)
                writer.writerows([path, "", "", "קצר", "ארוך"] for path in paths)
            return validator.check_category_description_paths(renames_path, descriptions_path)

    def test_the_committed_rows_follow_the_committed_renames(self):
        self.assertEqual(
            validator.check_category_description_paths(validator.CATEGORY_RENAMES, validator.CATEGORY_DESCRIPTIONS), [])

    def test_the_reference_trees_are_merged_under_sifrut_ezer(self):
        with open(validator.CATEGORY_RENAMES, encoding="utf-8", newline="") as handle:
            rules = {row[0]: row[1] for row in csv.reader(handle) if row}
        self.assertEqual(rules.get("מילונים וספרי יעץ"), "ספרות עזר")

    def test_a_path_under_a_merged_away_category_is_an_error(self):
        errors = self.check([["מילונים וספרי יעץ", "ספרות עזר"]], ["מילונים וספרי יעץ/דקדוק", "ספרות עזר/דקדוק"])
        self.assertEqual([identifier for identifier, _value, _reason in errors], ["רשומה 2"])

    def test_a_deep_segment_is_checked_too(self):
        errors = self.check([["ר' סעדיה גאון", "רבינו סעדיה גאון"]], ["תנ״ך/ראשונים/ר' סעדיה גאון/כתובים"])
        self.assertEqual(len(errors), 1)

    def test_the_same_path_twice_is_an_error(self):
        errors = self.check([], ["ספרות עזר/דקדוק", "ספרות עזר/דקדוק"])
        self.assertEqual([identifier for identifier, _value, _reason in errors], ["רשומה 3"])

    def test_paths_in_the_new_names_pass(self):
        self.assertEqual(self.check([["מילונים וספרי יעץ", "ספרות עזר"]], ["ספרות עזר", "ספרות עזר/מילונים"]), [])

    def test_a_missing_file_is_not_this_checks_business(self):
        self.assertEqual(validator.check_category_description_paths("/nonexistent/a.csv", "/nonexistent/b.csv"), [])


class CategoryPathTablesTest(unittest.TestCase):
    """Optional tables keyed by a final shelf path (book_order, category_order), checked like
    BookCategoryOrder.kt: normalized path, valid value, after category renames and moves."""

    def check(self, label, lines, renames=(), moves=()):
        _label, _path, header, key_cols, value_col, valid = next(
            t for t in validator.CATEGORY_PATH_TABLES if t[0] == label)
        with tempfile.TemporaryDirectory() as tmp:
            renames_path = os.path.join(tmp, "category_renames.csv")
            with open(renames_path, "w", encoding="utf-8", newline="") as handle:
                csv.writer(handle).writerows(renames)
            moves_path = os.path.join(tmp, "category_moves.csv")
            with open(moves_path, "w", encoding="utf-8", newline="") as handle:
                csv.writer(handle).writerows([["Source path", "Destination parent path"], *moves])
            path = os.path.join(tmp, "table.csv")
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write("\n".join(lines) + "\n")
            return validator.check_category_path_table(
                renames_path, path, header, key_cols, value_col, valid, moves_path)

    def test_the_committed_tables_pass(self):
        for label, path, header, key_cols, value_col, valid in validator.CATEGORY_PATH_TABLES:
            with self.subTest(label=label):
                self.assertEqual(validator.check_category_path_table(
                    validator.CATEGORY_RENAMES, path, header, key_cols, value_col, valid), [])

    def test_the_tables_are_shipped_and_book_names_follow_renames(self):
        import fordb_archive
        targets = {t.path: t for t in validator.book_renames_follow.CSV_TARGETS}
        for label, *_rest in validator.CATEGORY_PATH_TABLES:
            self.assertIn(label, fordb_archive.SHIPPED)
        for label in ("ForDB/book_order.csv", "ForDB/shelf_leading_books.csv", "ForDB/unlisted_books.csv"):
            target = targets[label]
            self.assertEqual((target.column, target.drop_superseded, target.category_column),
                             ("name", False, "Category path"))

    def test_book_order_rows(self):
        head = "name,Category path,orderIndex"
        ok = [head, "בראשית רבה,מדרש/אגדה/מדרש רבה,1", "בראשית רבה,מדרש/אגדה/אחר,0"]
        self.assertEqual(self.check("ForDB/book_order.csv", ok), [])
        for lines in (
            ["name,Category path,order", "בראשית רבה,מדרש/אגדה/מדרש רבה,1"],
            [head, "בראשית רבה,מדרש/אגדה/מדרש רבה,ראשון"],
            [head, "בראשית רבה,מדרש/אגדה/מדרש רבה,-1"],
            [head, f"בראשית רבה,מדרש/אגדה/מדרש רבה,{2**31}"],
            [head, " ,מדרש/אגדה/מדרש רבה,1"],
            [head, "בראשית רבה,מדרש//מדרש רבה,1"],
            [head, "בראשית רבה,מדרש/אגדה/מדרש רבה"],
            ok + [" בראשית רבה , מדרש / אגדה/מדרש רבה ,2"],
        ):
            with self.subTest(lines=lines):
                self.assertEqual(len(self.check("ForDB/book_order.csv", lines)), 1)

    def test_shelf_leading_rows(self):
        head = "name,Category path,leads"
        ok = [head, "ספר יראים,הלכה/ספרי מצוות/ספר יראים,1", "פרקי דרבי אליעזר,מדרש/אגדה/פרקי דרבי אליעזר,0"]
        self.assertEqual(self.check("ForDB/shelf_leading_books.csv", ok), [])
        for lines in (
            ["name,Category path,lead", "ספר יראים,הלכה/ספרי מצוות/ספר יראים,1"],
            [head, "ספר יראים,הלכה/ספרי מצוות/ספר יראים,2"],
            [head, " ,הלכה/ספרי מצוות/ספר יראים,1"],
            ok + [" ספר יראים , הלכה / ספרי מצוות/ספר יראים ,0"],
            ok + ['פרקי דרבי אליעזר,מדרש/אגדה/פרקי דרבי אליעזר,1'],
        ):
            with self.subTest(lines=lines):
                self.assertEqual(len(self.check("ForDB/shelf_leading_books.csv", lines)), 1)
        gershayim = [head, 'ספר יצירה,קבלה/ספר יצירה/נוסח הגר"א,1', "ספר יצירה,קבלה/ספר יצירה/נוסח הגר״א,0"]
        self.assertEqual(len(self.check("ForDB/shelf_leading_books.csv", gershayim)), 1)

    def test_unlisted_rows(self):
        label = "ForDB/unlisted_books.csv"
        head = "name,Category path,search"
        ok = [head, "ספר יראים,הלכה/ספרי מצוות/ספר יראים,1", "פרקי דרבי אליעזר,מדרש/אגדה,0"]
        self.assertEqual(self.check(label, [head]), [])
        self.assertEqual(self.check(label, ok), [])
        for lines in (
            ["name,Category path,leads", "ספר יראים,הלכה,1"],
            [head, "ספר יראים,הלכה,2"],
            [head, "ספר יראים,הלכה,"],
            ok + ["פרקי דרבי אליעזר,מדרש / אגדה,1"],
        ):
            with self.subTest(lines=lines):
                self.assertEqual(len(self.check(label, lines)), 1)

    def test_paths_compare_with_gershayim_normalized(self):
        lines = ["Category path,orderIndex", 'תנ"ך/ראשונים,1', "תנ״ך/ראשונים,2"]
        self.assertEqual(len(self.check("ForDB/category_order.csv", lines)), 1)

    def test_a_path_with_a_renamed_category_is_an_error(self):
        rules = [["מילונים וספרי יעץ", "ספרות עזר"], ["ראשונים על", "ראשונים"]]
        for path in ("מילונים וספרי יעץ/דקדוק", "תנ״ך/ראשונים על התנ״ך"):
            with self.subTest(path=path):
                self.assertEqual(len(self.check("ForDB/category_order.csv", ["Category path,orderIndex", f"{path},3"], rules)), 1)
        self.assertEqual(self.check("ForDB/category_order.csv", ["Category path,orderIndex", "ספרות עזר/דקדוק,3",
                                                                  "תנ״ך/ראשונים,4"], rules), [])

    def test_a_path_under_a_moved_category_is_an_error(self):
        moves = [["הלכה/שולחן ערוך הרב", "הלכה/אחרונים"]]
        for path in ("הלכה/שולחן ערוך הרב", "הלכה/שולחן ערוך הרב/מפרשים"):
            with self.subTest(path=path):
                self.assertEqual(len(self.check("ForDB/category_order.csv", ["Category path,orderIndex", f"{path},3"],
                                                moves=moves)), 1)
        self.assertEqual(self.check("ForDB/category_order.csv", ["Category path,orderIndex", "הלכה/אחרונים/שולחן ערוך הרב,3",
                                                                  "הלכה/שולחן ערוך הרבה,4"], moves=moves), [])

    def test_a_missing_file_passes(self):
        self.assertEqual(validator.check_category_path_table(
            "/nonexistent/a.csv", "/nonexistent/b.csv", ["Category path", "orderIndex"],
            ("Category path",), "orderIndex", validator.is_order_index), [])


class DivineNameOverridesTest(unittest.TestCase):
    """divine_name_overrides.csv must be read exactly as DivineNameOverrides.parse reads it:
    one row the generator does not understand makes it drop the whole list."""

    HEADER = ["ref", "kind", "decision", "source", "note"]

    def check(self, rows, header=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "divine_name_overrides.csv")
            with open(path, "w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
                writer.writerow(header or self.HEADER)
                writer.writerows(rows)
            return validator.check_divine_name_overrides(path)

    def reasons(self, rows, header=None):
        return [reason for _identifier, _value, reason in self.check(rows, header)]

    def test_the_committed_list_is_understood(self):
        self.assertTrue(os.path.exists(validator.DIVINE_NAME_OVERRIDES))
        self.assertEqual(validator.check_divine_name_overrides(validator.DIVINE_NAME_OVERRIDES), [])

    def test_a_missing_file_is_an_error(self):
        self.assertEqual(len(validator.check_divine_name_overrides("/nonexistent/divine.csv")), 1)

    def test_valid_rows_of_every_ref_form(self):
        rows = [
            ["שמות 3:14", "EHYEH", "sacred", "", "הערה"],
            ["בראשית 19:18", "adnut", "Sacred", "", "הערה"],
            ["בראשית 19:1-38", "*", "profane", "", "הערה"],
            ["שופטים 17:1-18:31", "*", "profane", "", "הערה"],
            [" דברי הימים א 20:8 ", " EL ", " profane ", "", "הערה"],
            ["תהילים 68:19", "YAH", "sacred", "", "הערה"],
            ["איוב 3:4", "ELOAH", "sacred", "", "הערה"],
            ["עמוס 9:5", "TZEVAOT", "sacred", "", "הערה"],
            ["ישעיהו 44:8", "ELOAH", "profane", "", "הערה"],
        ]
        self.assertEqual(self.check(rows), [])

    def test_ref_must_name_a_tanach_book_and_a_forward_range(self):
        for ref in ("שמות 3", "שמות פרק 3:14", "בבא קמא 3:14", "שמות 0:1",
                    "שמות 3:14-2", "שמות 3:14-2:1", "שמות ٣:١٤"):
            with self.subTest(ref=ref):
                self.assertEqual(len(self.check([[ref, "EL", "profane", "", "הערה"]])), 1)

    def test_kind_and_decision_must_be_known(self):
        cases = (
            (["שמות 3:14", "HVYH", "profane", "", "הערה"], "הרשימה אינה משנה סוג שם זה"),
            (["שמות 3:14", "ELOKIM", "profane", "", "הערה"], "kind אינו מוכר"),
            (["שמות 3:14", "EL", "holy", "", "הערה"], "decision חייב להיות sacred או profane"),
        )
        for row, reason in cases:
            with self.subTest(row=row):
                self.assertEqual(self.reasons([row]), [reason])

    def test_sacred_is_one_verse_and_one_kind(self):
        for ref, kind in (("שמות 3:14-15", "EHYEH"), ("שמות 3:14", "*")):
            with self.subTest(ref=ref, kind=kind):
                self.assertEqual(self.reasons([[ref, kind, "sacred", "", "הערה"]]),
                                 ["שורת sacred היא פסוק אחד וסוג שם אחד"])

    def test_note_and_field_count_are_required(self):
        self.assertEqual(self.reasons([["שמות 32:1", "ELOHIM", "profane", "", " "]]), ["note חובה"])
        self.assertEqual(len(self.check([["שמות 32:1", "ELOHIM", "profane", ""]])), 1)

    def test_header_must_match(self):
        self.assertEqual(len(self.check([], header=["ref", "kind", "decision", "note"])), 1)

    def test_repeated_or_contradicting_sacred_entries(self):
        sacred = ["בראשית 19:18", "ADNUT", "sacred", "", "הערה"]
        self.assertEqual(len(self.check([sacred, sacred])), 1)
        profane = ["בראשית 19:18", "ADNUT", "profane", "", "הערה"]
        self.assertEqual(self.reasons([sacred, profane]), ["אותו פסוק וסוג גם sacred וגם profane"])
        # A sacred verse inside a profane range is the intended exception, not a conflict.
        self.assertEqual(self.check([sacred, ["בראשית 19:1-38", "*", "profane", "", "הערה"]]), [])


class RepositoryForDbTest(unittest.TestCase):
    """The committed ForDB inputs, against the committed book tree."""

    @classmethod
    def setUpClass(cls):
        cls.packaged = validator.packaged_db_titles()

    def test_the_book_tree_is_visible(self):
        # git ls-tree reads the commit, so this holds on a sparse/blobless checkout.
        self.assertGreater(len(self.packaged), 1000)

    def test_book_renames_use_the_packaged_spelling(self):
        pairs = validator.load_rename_pairs()
        entries = [(f"שורה {line} (מקור)", old) for line, old, _new in pairs]
        entries += [(f"שורה {line} (יעד)", new) for line, _old, new in pairs]
        self.assertEqual(validator.find_spelling_drift(entries, self.packaged), [])

    def test_book_info_titles_use_the_packaged_spelling(self):
        header, rows = validator.read_csv_rows(validator.BOOK_INFO, has_header=True)
        index = validator.col_index(header, "bookName")
        entries = [
            (f"שורה {line}", row[index]) for line, row in enumerate(rows, start=2) if len(row) > index
        ]
        self.assertEqual(validator.find_spelling_drift(entries, self.packaged), [])

    def test_book_moves_use_the_packaged_spelling(self):
        header, rows = validator.read_csv_rows(validator.BOOK_MOVES, has_header=True)
        index = validator.col_index(header, "name")
        entries = [
            (f"שורה {line}", row[index]) for line, row in enumerate(rows, start=2) if len(row) > index
        ]
        self.assertEqual(validator.find_spelling_drift(entries, self.packaged), [])

    def test_fordb_metadata_uses_the_packaged_spelling(self):
        records = validator.read_json(validator.FORDB_METADATA)
        entries = [(f"רשומה {idx}", entry.get("title")) for idx, entry in enumerate(records)]
        self.assertEqual(validator.find_spelling_drift(entries, self.packaged), [])

    def test_no_rename_is_dead_against_the_packaged_titles(self):
        # Offline half of check 8: a rename of an *Otzaria* book must name a real
        # packaged title. Sefaria-side rows need the live catalogue and are skipped
        # here by construction (find_dead_renames stays silent without a variant).
        titles = set()
        for candidates in self.packaged.values():
            titles |= candidates
        self.assertEqual(validator.find_dead_renames(validator.load_rename_pairs(), titles), [])


class PackagedRootsContractTest(unittest.TestCase):
    """DB_BOOK_PREFIXES must stay equal to the roots that build otzaria_latest.zip."""

    def test_db_book_prefixes_match_manual_links_packaging(self):
        packaging = os.path.join(validator.REPO_ROOT, "manual_links_packaging.py")
        if not os.path.exists(packaging):
            self.skipTest("manual_links_packaging.py is outside the workflow's sparse checkout")
        namespace = {}
        with open(packaging, encoding="utf-8") as handle:
            source = handle.read()
        start = source.index("BOOK_ROOTS = (")
        end = source.index(")", start) + 1
        exec(compile(source[start:end], packaging, "exec"), namespace)  # noqa: S102
        self.assertEqual(
            tuple(root + "/" for root in namespace["BOOK_ROOTS"]),
            validator.DB_BOOK_PREFIXES,
        )

    def test_the_dicta_side_archive_is_excluded(self):
        # otzaria_dicta_latest.zip (DictaToOtzaria/לא ערוך) is a separate release
        # asset; manual-generate-release downloads only the asset named in
        # otzaria_release_provenance.json, so those books never reach the DB.
        self.assertTrue(any(p.startswith("DictaToOtzaria/לא ערוך/") for p in validator.PACKAGED_PREFIXES))
        self.assertFalse(any(p.startswith("DictaToOtzaria/לא ערוך/") for p in validator.DB_BOOK_PREFIXES))


class SanitizeStillMatchesFileNamesTest(unittest.TestCase):
    """sanitize_title keeps its old job: matching, not spelling."""

    def test_sanitize_is_quote_insensitive_but_db_title_is_not(self):
        ascii_form = 'הגהות הב"ח על מסכת ברכות'
        hebrew_form = "הגהות הב" + GERSHAYIM + "ח על מסכת ברכות"
        self.assertEqual(validator.sanitize_title(ascii_form), validator.sanitize_title(hebrew_form))
        self.assertNotEqual(validator.db_title(ascii_form), ascii_form)
        self.assertEqual(validator.db_title(ascii_form), hebrew_form)


if __name__ == "__main__":
    unittest.main()
