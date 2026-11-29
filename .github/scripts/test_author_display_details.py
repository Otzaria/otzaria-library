import base64
import copy
import gzip
import hashlib
import io
import json
import unittest
import zipfile

from validate_author_display_details import validate_display_details


def archive_for(source):
    packed = base64.b64encode(gzip.compress(json.dumps(source).encode())).decode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("index.html", f'<script>window.OTZ_Z="{packed}";</script>')
    return buffer.getvalue()


class AuthorDisplayValidationTest(unittest.TestCase):
    def setUp(self):
        self.source = {
            "tabs": {"auKey": ["person-a", "person-b"], "years": ["ה׳תק״ס–ה׳תר״ל", "ה׳תר״ס–ה׳תש״ל"]},
            "authorShelves": [{"n": "מחבר א"}, {"n": "מחבר ב"}],
            "entries": [
                {"auKey": 1, "ad": 0, "author": "רבי מחבר א ב״ר אביו", "years": 1, "title": "ספר א"},
                {"auKey": 2, "ad": 1, "author": "רבי מחבר ב", "years": 2, "title": "ספר ב"},
            ],
        }
        self.mapping = {
            "version": 1,
            "authors": {"מחבר א": "Q1", "מחבר ב": "Q2"},
            "displayDetails": {"מחבר א": {"fullName": "רבי מחבר א ב״ר אביו", "sourceKey": "person-a", "years": "ה׳תק״ס–ה׳תר״ל"}},
        }
        self.valid_names = {"מחבר א", "מחבר ב", "מחבר קנוני", "שם נוסף"}

    def validate(self, *, source=None, mapping=None, config=None):
        archive = archive_for(source or self.source)
        settings = {"sha256": hashlib.sha256(archive).hexdigest(), **(config or {})}
        return validate_display_details(mapping or self.mapping, self.valid_names, settings, archive)

    def test_existing_v1_without_optional_records_still_works(self):
        self.assertEqual(validate_display_details({"version": 1, "authors": {}}, set(), {}, b""), 0)

    def test_exact_person_key_and_zero_based_author_shelf(self):
        self.assertEqual(self.validate(), 1)

    def test_missing_years_are_valid_only_when_the_source_has_none(self):
        del self.mapping["displayDetails"]["מחבר א"]["years"]
        with self.assertRaisesRegex(ValueError, "Source years differ"):
            self.validate()
        del self.source["entries"][0]["years"]
        self.assertEqual(self.validate(), 1)

    def test_a_book_title_never_proves_author_identity(self):
        self.source["entries"][1]["title"] = "ספר א"
        self.mapping["displayDetails"]["מחבר א"] = {
            "fullName": "רבי מחבר ב", "sourceKey": "person-b", "years": "ה׳תר״ס–ה׳תש״ל",
        }
        with self.assertRaisesRegex(ValueError, "exact author name"):
            self.validate()

    def test_similar_catalog_names_are_not_normalized_to_a_person(self):
        self.mapping["displayDetails"]["מחבר קנוני"] = self.mapping["displayDetails"].pop("מחבר א")
        with self.assertRaisesRegex(ValueError, "exact author name"):
            self.validate()

    def test_one_short_name_with_two_person_keys_is_ambiguous(self):
        self.source["entries"][1]["ad"] = 0
        with self.assertRaisesRegex(ValueError, "exact author name"):
            self.validate()

    def test_conflicting_records_of_the_same_person_are_rejected(self):
        extra = copy.deepcopy(self.source["entries"][0])
        extra["years"] = 2
        self.source["entries"].append(extra)
        with self.assertRaisesRegex(ValueError, "Conflicting source"):
            self.validate()

    def test_unverified_source_marker_is_not_laundered_by_format_cleanup(self):
        for field in ("author", "years"):
            source = copy.deepcopy(self.source)
            source["entries"][0][field] = "\u2062" + ("רבי מחבר א ב״ר אביו" if field == "author" else "ה׳תק״ס–ה׳תר״ל")
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "unverified source"):
                self.validate(source=source)

    def test_a_reviewed_canonical_name_keeps_both_ids_explicit(self):
        self.mapping["displayDetails"]["מחבר קנוני"] = self.mapping["displayDetails"].pop("מחבר א")
        self.mapping["authors"]["מחבר קנוני"] = "Q1"
        config = {"reviewedCanonicalNames": {"מחבר קנוני": {
            "sourceKey": "person-a", "sourceShortAuthor": "מחבר א", "biographyId": "Q1",
        }}}
        self.assertEqual(self.validate(config=config), 1)
        self.mapping["authors"]["מחבר קנוני"] = "Q2"
        with self.assertRaisesRegex(ValueError, "canonical identity changed"):
            self.validate(config=config)

    def test_a_source_person_cannot_merge_two_biography_ids(self):
        self.source["authorShelves"].append({"n": "שם נוסף"})
        extra = copy.deepcopy(self.source["entries"][0])
        extra["ad"] = 2
        self.source["entries"].append(extra)
        self.mapping["displayDetails"]["שם נוסף"] = self.mapping["displayDetails"]["מחבר א"]
        self.mapping["authors"]["שם נוסף"] = "Q2"
        with self.assertRaisesRegex(ValueError, "different biography IDs"):
            self.validate()

    def test_an_excluded_record_cannot_be_reintroduced(self):
        with self.assertRaisesRegex(ValueError, "Excluded author"):
            self.validate(config={"excluded": {"מחבר א": "unresolved"}})

    def test_changed_archive_fails_before_using_source_data(self):
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.validate(config={"sha256": "0" * 64})

    def test_display_author_must_exist_in_the_catalog(self):
        self.valid_names.clear()
        with self.assertRaisesRegex(ValueError, "Unknown catalog"):
            self.validate()

    def test_full_name_must_equal_the_supplied_record(self):
        self.mapping["displayDetails"]["מחבר א"]["fullName"] = "שם שהומצא"
        with self.assertRaisesRegex(ValueError, "Conflicting source"):
            self.validate()


if __name__ == "__main__":
    unittest.main()
