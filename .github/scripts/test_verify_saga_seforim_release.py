import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import verify_saga_seforim_release as check

TAG = "v43-20261212161059"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return check.contract.canonical_bytes(value)


class Release:
    """Sanitized tiny DB43 fixture: the signed 17 names, split schema-7 DB, late notes.

    Shape from SeforimLibrary run 48995355682 / release 479627421. All payload
    bytes and provenance pins are synthetic; no DB or network is needed.
    """
    def __init__(self):
        self.blobs = {}
        self.assets = []
        self.db_sha = sha(b"tiny DB43 archive")
        payload = {
            "library_stats.json": b'{"version":43}\n',
            "linker-corrections-report.json": b"{}\n",
            "seforim.db.buildstate.zst": b"tiny allocator",
        }
        for version in (27, 35, 39, 41, 42):
            name = f"patch-v{version}-v43.db.zst"
            payload[name] = f"tiny patch from {version}".encode()
            payload[name + ".manifest.json"] = canonical({"archive": name})
        parts = [b"tiny DB43 ", b"archive"]
        descriptors = []
        for number, data in enumerate(parts):
            name = f"seforim-schema7.db.zst.part-{number:03d}"
            payload[name] = data
            descriptors.append({"name": name, "size": len(data), "sha256": sha(data)})
        payload["seforim-schema7.db.zst.manifest.json"] = canonical({
            "schemaVersion": 1, "archive": "seforim-schema7.db.zst",
            "size": sum(map(len, parts)), "sha256": self.db_sha, "parts": descriptors,
        })
        common = {
            "correlation_id": "sefaria:1:1:test-sefaria:" + "a" * 64,
            "source_commit": "b" * 40, "expected_links_commit": "c" * 40,
            "otzaria_target_commit": "c" * 40,
            "sefaria_tag": "test-sefaria", "sefaria_release_metadata_sha256": "a" * 64,
            "sefaria_archive_sha256": "d" * 64, "otzaria_tag": "library-links-test",
            "otzaria_asset_sha256": "e" * 64, "fordb_archive_sha256": "f" * 64,
            "fordb_tag": "fordb-sha256-" + "f" * 64,
            "lineage_sha256": "1" * 64, "config_sha256": "2" * 64,
            "source_links_tree_sha256": "3" * 64, "packaged_links_tree_sha256": "4" * 64,
        }
        self.provenance = {
            **common, "schema_version": 7,
            "db_schema": {"db_schema_version": 7, "tables": {"line": ["id", "lineIndex"]}},
            "phase2_implementation_commit": "5" * 40, "linker_commit": "6" * 40,
            "linker_payload_sha256": "7" * 64, "linker_engine_fingerprint": "engine=test",
            "linker_relink_run_id": 12, "linker_relink_run_attempt": 1,
            "linker_relink_request_id": "8" * 64,
            "snapshot_zst_sha256": "9" * 64, "snapshot_release_tag": "lines-snapshot-sha256-" + "9" * 64,
            "acronymizer": {"tag": "test", "asset": "acronymizer.db", "sha256": "a" * 64},
            "allocator_seed": None,
            "assets": [{"name": name, "size": len(data), "sha256": sha(data)}
                       for name, data in sorted(payload.items())],
        }
        for name, data in payload.items():
            self.add(name, data)
        self.add("build_provenance.json", canonical(self.provenance))
        self.result = {
            **common, "schema_version": 1, "status": "published",
            "child_run_id": 48995355682, "child_run_attempt": 1, "release_tag": TAG,
            "build_provenance_sha256": sha(canonical(self.provenance)),
            "assets": [{"name": a["name"], "size": a["size"], "sha256": a["digest"][7:]}
                       for a in sorted(self.assets, key=lambda a: a["name"])],
        }
        self.release = {
            "id": 479627421, "tag_name": TAG, "draft": False, "prerelease": False,
            "published_at": "2026-12-12T17:15:24Z", "assets": self.assets,
        }

    def add(self, name, data):
        asset_id = max(self.blobs, default=1000) + 1
        self.blobs[asset_id] = data
        self.assets.append({"id": asset_id, "name": name, "size": len(data),
                            "digest": "sha256:" + sha(data), "state": "uploaded"})

    def get(self, name):
        return next(a for a in self.assets if a["name"] == name)

    def drop(self, name):
        self.assets[:] = [a for a in self.assets if a["name"] != name]

    def attach_index(self, *, stem="otzaria-library-index", split=False, extra=None):
        archive_name = stem + ".tar.zst"
        archive = b"tiny index archive"
        catalog_name = stem + ".source-catalog.json"
        catalog = b'{"catalog":1}\n'
        provenance = {
            "schemaVersion": 1, "libraryReleaseTag": TAG, "seforimDbZstSha256": self.db_sha,
            "indexArchive": archive_name, "indexArchiveSha256": sha(archive),
            "indexUncompressedBytes": 999, "catalogueBooks": 2, "indexSegments": 1,
            "talmudBavliSha256": "a" * 64, "talmudVolumesDigest": "b" * 64,
            "talmudVolumes": 38, "includesPdfBooks": False, "searchEngineVersion": "test",
            "otzaria": {"repository": "Otzaria/otzaria", "sha": "c" * 40},
            "builtBy": {"repository": "Otzaria/SeforimLibrary", "runId": "123"},
            "builtAt": "2026-12-12T18:00:00Z",
            "sourceCatalogAsset": catalog_name, "sourceCatalogSha256": sha(catalog),
            "sourceCatalogPatchset": "test",
        }
        provenance.update(extra or {})
        self.add(catalog_name, catalog)
        self.add(stem + ".provenance.json", canonical(provenance))
        if split:
            parts = []
            for number, data in enumerate((archive[:8], archive[8:])):
                name = f"{archive_name}.part-{number:03d}"
                self.add(name, data)
                parts.append({"name": name, "size": len(data), "sha256": sha(data)})
            self.add(archive_name + ".manifest.json", canonical({
                "archive": archive_name, "sha256": sha(archive), "parts": parts,
            }))
        else:
            self.add(archive_name, archive)

    def download(self, command, *, stdout, **options):
        # Only the existing by-ID downloader is mocked. Its byte/descriptor
        # verification, canonical provenance loader, and owner checks all run.
        if command[:4] != ["gh", "api", "-H", "Accept: application/octet-stream"]:
            raise AssertionError(command)
        if options != {"check": True}:
            raise AssertionError(options)
        endpoint = command[4]
        prefix = f"repos/{check.REPO}/releases/assets/"
        if not endpoint.startswith(prefix):
            raise AssertionError(command)
        stdout.write(self.blobs[int(endpoint[len(prefix):])])

class VerifySagaSeforimReleaseTest(unittest.TestCase):
    def verify(self, fixture, prerelease=False):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            check.ownership.subprocess, "run", side_effect=fixture.download
        ):
            return check.verify(fixture.result, fixture.release, Path(directory), prerelease)

    def refused(self, fixture, message):
        with self.assertRaisesRegex((ValueError, check.ownership.OwnershipError), message):
            self.verify(fixture)

    def test_db43_signed_17_assets_survive_later_announcement(self):
        fixture = Release()
        self.assertEqual(len(fixture.result["assets"]), 17)
        self.assertEqual(self.verify(fixture), "17 DB, 0 index, 0 announcement")
        fixture.add("library-changes.md", b"# DB43 library changes\n")
        self.assertEqual(len(fixture.assets), 18)
        self.assertEqual(self.verify(fixture), "17 DB, 0 index, 1 announcement")
        fixture.result["status"] = "reused"
        self.assertEqual(self.verify(fixture), "17 DB, 0 index, 1 announcement")

    def test_whole_and_split_index_slots_with_catalog_are_proven(self):
        for split, stem, extra in (
            (False, "otzaria-library-index", {}),
            (True, "otzaria-library-index-s7", {"seforimDbUncompressedBytes": 2 ** 36}),
        ):
            with self.subTest(split=split, stem=stem):
                fixture = Release()
                fixture.attach_index(split=split, stem=stem, extra=extra)
                self.assertEqual(self.verify(fixture), f"17 DB, {5 if split else 3} index, 0 announcement")

    def test_missing_or_changed_signed_assets_remain_failures(self):
        for kind in ("missing", "size", "digest"):
            with self.subTest(kind=kind):
                fixture = Release()
                name = "seforim-schema7.db.zst.part-000"
                if kind == "missing":
                    fixture.drop(name)
                elif kind == "size":
                    fixture.get(name)["size"] += 1
                else:
                    fixture.get(name)["digest"] = "sha256:" + "0" * 64
                self.refused(fixture, "signed DB asset")

    def test_downloaded_build_provenance_must_match_signed_bytes(self):
        fixture = Release()
        fixture.blobs[fixture.get("build_provenance.json")["id"]] += b" "
        self.refused(fixture, "downloaded bytes do not match")

    def test_hash_matched_but_invalid_provenance_is_still_rejected(self):
        fixture = Release()
        fixture.provenance["db_schema"]["db_schema_version"] = True
        data = canonical(fixture.provenance)
        asset = fixture.get("build_provenance.json")
        fixture.blobs[asset["id"]] = data
        asset.update(size=len(data), digest="sha256:" + sha(data))
        fixture.result["build_provenance_sha256"] = sha(data)
        for descriptor in fixture.result["assets"]:
            if descriptor["name"] == asset["name"]:
                descriptor.update(size=len(data), sha256=sha(data))
        self.refused(fixture, "db_schema.db_schema_version must be a positive integer")

    def test_optional_build_inputs_are_accepted_and_checked(self):
        def with_input(name, value):
            fixture = Release()
            fixture.provenance[name] = value
            data = canonical(fixture.provenance)
            asset = fixture.get("build_provenance.json")
            fixture.blobs[asset["id"]] = data
            asset.update(size=len(data), digest="sha256:" + sha(data))
            fixture.result["build_provenance_sha256"] = sha(data)
            for descriptor in fixture.result["assets"]:
                if descriptor["name"] == asset["name"]:
                    descriptor.update(size=len(data), sha256=sha(data))
            return fixture

        editions = {"repo": "Owner/editions", "tag": "v1", "commit": "b" * 40}
        selection = {"commit": "b" * 40, "lists_sha256": "c" * 64}
        for name, good, bad in (("sefaria_selection", selection, {**selection, "lists_sha256": "c"}),
                                ("sefaria_selection", selection, {"commit": "b" * 40}),
                                ("fixed_page_editions", editions, {**editions, "commit": "main"})):
            with self.subTest(name=name, bad=bad):
                self.verify(with_input(name, good))
                self.refused(with_input(name, bad), name)
        self.refused(with_input("something_new", {}), "unknown build provenance key set")

    def test_provenance_db_set_must_equal_the_signed_set(self):
        fixture = Release()
        fixture.add("extra-signed.txt", b"extra")
        asset = fixture.get("extra-signed.txt")
        fixture.result["assets"].append({"name": asset["name"], "size": asset["size"],
                                         "sha256": asset["digest"][7:]})
        fixture.result["assets"].sort(key=lambda a: a["name"])
        self.refused(fixture, "signed DB descriptors differ")

    def test_unknown_or_unproven_auxiliary_assets_fail(self):
        for name in ("notes.txt", "otzaria-library-index.extra", "otzaria-library-index.tar.zst.part-009"):
            with self.subTest(name=name):
                fixture = Release()
                fixture.add(name, b"unproven")
                self.refused(fixture, "assets no contract owns")
        fixture = Release()
        fixture.attach_index()
        fixture.drop("otzaria-library-index.provenance.json")
        self.refused(fixture, "assets no contract owns")

    def test_index_provenance_must_bind_this_exact_db_and_release(self):
        for extra in ({"seforimDbZstSha256": "0" * 64}, {"libraryReleaseTag": "another-tag"},
                      {"indexArchive": "another-index.tar.zst"}, {"unknownField": 1}):
            with self.subTest(extra=extra):
                fixture = Release()
                fixture.attach_index(extra=extra)
                self.refused(fixture, "expected|unknown key set")

    def test_optional_uncompressed_size_does_not_weaken_its_type(self):
        for value in (True, False, 0, -1, "1", 1.0, None, [], {}):
            with self.subTest(value=value):
                fixture = Release()
                fixture.attach_index(extra={"seforimDbUncompressedBytes": value})
                self.refused(fixture, "not a positive integer")

    def test_index_archive_or_proof_tampering_fails(self):
        fixture = Release()
        fixture.attach_index()
        fixture.get("otzaria-library-index.tar.zst")["digest"] = "sha256:" + "0" * 64
        self.refused(fixture, "index asset .* differs")
        fixture = Release()
        fixture.attach_index(split=True)
        fixture.blobs[fixture.get("otzaria-library-index.provenance.json")["id"]] += b" "
        self.refused(fixture, "downloaded bytes do not match")

    def test_all_auxiliary_descriptors_must_be_settled_and_canonical(self):
        for change, message in (
            ({"state": "new"}, "not uploaded"), ({"size": True}, "positive integer size"),
            ({"size": 0}, "positive integer size"), ({"size": -1}, "positive integer size"),
            ({"digest": "sha256:bogus"}, "canonical SHA-256"),
            ({"digest": "sha256:" + "A" * 64}, "canonical SHA-256"),
            ({"id": True}, "numeric ID"), ({"id": 0}, "numeric ID"),
            ({"id": 1001}, "numeric ID"), ({"name": ""}, "invalid name"),
        ):
            with self.subTest(change=change):
                fixture = Release()
                fixture.add("library-changes.md", b"# changes\n")
                fixture.get("library-changes.md").update(change)
                self.refused(fixture, message)
        fixture = Release()
        fixture.assets.append(copy.deepcopy(fixture.assets[0]))
        self.refused(fixture, "duplicate release asset name")

    def test_wrong_or_unpublished_release_fails(self):
        for change in ({"tag_name": "wrong"}, {"draft": True}, {"prerelease": True},
                       {"published_at": None}, {"id": True}):
            with self.subTest(change=change):
                fixture = Release()
                fixture.release.update(change)
                self.refused(fixture, "release")

    def test_requested_prerelease_must_be_exactly_a_prerelease(self):
        fixture = Release()
        fixture.release["prerelease"] = True
        self.assertEqual(self.verify(fixture, prerelease=True), "17 DB, 0 index, 0 announcement")
        with self.assertRaisesRegex(check.ownership.OwnershipError, "not a published pre-release"):
            self.verify(Release(), prerelease=True)
        fixture = Release()
        fixture.release.update({"prerelease": True, "draft": True})
        with self.assertRaisesRegex(check.ownership.OwnershipError, "not a published pre-release"):
            self.verify(fixture, prerelease=True)

    def test_cli_verifies_sidecar_before_any_download(self):
        fixture = Release()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "result.json").write_bytes(canonical(fixture.result))
            (root / "result.sha256").write_text("0" * 64 + "\n")
            (root / "release.json").write_text(json.dumps(fixture.release))
            args = ["--result", str(root / "result.json"), "--sha256", str(root / "result.sha256"),
                    "--release", str(root / "release.json"), "--work", str(root / "proofs")]
            with patch.object(check.ownership, "fetch_asset") as download, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(check.main(args), 1)
                download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
