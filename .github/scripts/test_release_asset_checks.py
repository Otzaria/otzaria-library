import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import release_asset_checks as checks
from test_update_library import step_body, ROOT


class AssetChecksTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in checks.ASSET_NAMES:
            (self.root / name).write_bytes(name.encode())
        archives = [{"name": name, "size": len(name), "sha256": hashlib.sha256(name.encode()).hexdigest()}
                    for name in checks.ASSET_NAMES[:3]]
        (self.root / checks.ASSET_NAMES[-1]).write_text(json.dumps({"asset": archives[0], "auxiliary_assets": archives[1:]}))
        self.frozen = checks.freeze(self.root)
        self.remote = {"assets": [{key: value for key, value in item.items() if key != "fingerprint"}
                                  for item in self.frozen["assets"]]}

    def test_freeze_hashes_the_final_bytes(self):
        for item in self.frozen["assets"]:
            data = (self.root / item["name"]).read_bytes()
            self.assertEqual(len(data), item["size"])
            self.assertEqual("sha256:" + hashlib.sha256(data).hexdigest(), item["digest"])

    def test_twelve_polls_never_open_any_local_asset(self):
        with mock.patch.object(Path, "open", side_effect=AssertionError("asset read during polling")):
            for _ in range(12):
                checks.verify_remote(self.root, self.frozen, self.remote)

    def test_remote_mismatch_missing_digest_extra_or_duplicate_is_rejected(self):
        for change in ("size", "digest", "missing_digest", "missing", "extra", "duplicate"):
            with self.subTest(change=change):
                remote = copy.deepcopy(self.remote)
                if change in ("size", "digest"):
                    remote["assets"][0][change] = 0 if change == "size" else "sha256:" + "0" * 64
                elif change == "missing_digest":
                    del remote["assets"][0]["digest"]
                elif change == "missing":
                    remote["assets"].pop()
                elif change == "extra":
                    remote["assets"].append({"name": "extra", "size": 0})
                else:
                    remote["assets"].append(remote["assets"][0])
                with self.assertRaises(ValueError):
                    checks.verify_remote(self.root, self.frozen, remote)

    def test_same_size_edit_with_restored_mtime_is_rejected(self):
        path = self.root / checks.ASSET_NAMES[0]
        before = path.stat()
        path.write_bytes(b"x" * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "changed after freeze"):
            checks.verify_remote(self.root, self.frozen, self.remote)

    def test_edit_before_freeze_cannot_publish_bytes_missing_from_provenance(self):
        (self.root / checks.ASSET_NAMES[0]).write_bytes(b"different built asset")
        with self.assertRaisesRegex(ValueError, "differ from release provenance"):
            checks.freeze(self.root)

    def test_replacement_symlink_and_missing_file_are_rejected(self):
        path = self.root / checks.ASSET_NAMES[0]
        replacement = self.root / "replacement"
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)
        with self.assertRaises(ValueError):
            checks.check_local(self.root, self.frozen)
        path.unlink()
        path.symlink_to(self.root / checks.ASSET_NAMES[1])
        with self.assertRaisesRegex(ValueError, "regular file"):
            checks.freeze(self.root)
        path.unlink()
        with self.assertRaises(OSError):
            checks.check_local(self.root, self.frozen)

    def test_change_during_initial_hash_is_rejected(self):
        original = checks.fingerprint
        calls = 0

        def changed(path):
            nonlocal calls
            calls += 1
            if calls == 2:
                path.write_bytes(b"changed")
            return original(path)

        with mock.patch.object(checks, "fingerprint", side_effect=changed):
            with self.assertRaisesRegex(ValueError, "changed while hashing"):
                checks.freeze(self.root)


class CandidatesTest(unittest.TestCase):
    def release(self, identifier, tag=None, provenance=False):
        return {"id": identifier, "tag_name": tag or f"fordb-{identifier}", "assets":
                [{"name": "otzaria_release_provenance.json"}] if provenance else []}

    def test_all_pages_and_legacy_provenance_tags_are_kept_without_unrelated_releases(self):
        pages = [[self.release(i) for i in range(100)],
                 [self.release(i) for i in range(100, 200)],
                 [self.release(201, "library-links-draft"), self.release(202, "legacy", True)]]
        self.assertEqual([201, 202], [r["id"] for r in checks.recovery_candidates(pages)])

    def test_release_repeated_by_a_shifting_page_boundary_is_kept_once(self):
        first = self.release(1, "library-links-a")
        later = dict(first, draft=False)
        pages = [[self.release(9), first], [later, self.release(2, "library-links-b")]]
        self.assertEqual([later, self.release(2, "library-links-b")], list(checks.recovery_candidates(pages)))

    def test_ambiguous_tag_or_renamed_release_across_pages_fails(self):
        first = self.release(1, "library-links-a")
        for other, message in ((self.release(2, "library-links-a"), "duplicate recovery release tag"),
                               (self.release(1, "library-links-b"), "changed tag")):
            with self.assertRaisesRegex(ValueError, message):
                list(checks.recovery_candidates([[first], [other]]))


FAKE_GH = r'''
import json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ['API_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\n')
if 'DELETE' in args:
    print('', end='')
elif '--slurp' in args:
    count = pathlib.Path('listings')
    listing = int(count.read_text()) + 1 if count.exists() else 1
    count.write_text(str(listing))
    numbered = pathlib.Path(f'pages-{listing}.json')
    print((numbered if numbered.exists() else pathlib.Path('pages.json')).read_text())
elif any('/contents/' in arg for arg in args):
    print(pathlib.Path(os.environ['CONTROL_HELPER']).read_text(), end='')
elif any('uploads.github.com/' in arg for arg in args):
    if any('name=otzaria_latest.zip' in arg for arg in args):
        failures = pathlib.Path('upload-failures')
        failed = int(failures.read_text()) if failures.exists() else 0
        if failed < int(os.environ.get('FAIL_UPLOAD', '0')):
            failures.write_text(str(failed + 1))
            sys.exit('upload failed')
    print('{}')
elif any('/releases/987/assets?' in arg for arg in args):
    print('55')  # the partial asset a failed upload left behind (after --jq)
elif any('/releases/assets/' in arg for arg in args):
    print(pathlib.Path('candidate-provenance.json').read_text(), end='')
elif any(arg.endswith('/releases/500') for arg in args):
    print(pathlib.Path('leftover.json').read_text())
elif 'POST' in args:
    print('{"id":987}')
elif any('/git/ref/tags/' in arg for arg in args):
    if os.environ.get('MISSING_TAG'):
        # Like the real gh api: the error body goes to stdout, even with --jq.
        print('{"message":"Not Found","status":"404"}', end='')
        sys.exit('gh: Not Found (HTTP 404)')
    print(os.environ['EXPECTED_COMMIT'])
elif any('/releases/987' in arg for arg in args):
    if os.environ.get('GET_ERROR'):
        sys.exit('transient API failure')
    remote = json.loads(pathlib.Path('remote.json').read_text())
    if 'PATCH' in args:
        pathlib.Path('published').touch()
    elif os.environ.get('MUTATE_ASSET'):
        pathlib.Path('otzaria_latest.zip').write_bytes(b'mutation')
    remote['draft'] = not pathlib.Path('published').exists()
    count = pathlib.Path('reads')
    reads = int(count.read_text()) + 1 if count.exists() else 1
    count.write_text(str(reads))
    if reads == 1 and os.environ.get('METADATA_LAG'):
        del remote['assets'][0]['digest']
    print(json.dumps(remote))
else:
    sys.exit('unexpected API call: ' + repr(args))
'''


@unittest.skipUnless(shutil.which("jq") and shutil.which("sha256sum"), "needs workflow shell tools")
class RecoveryWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text("#!" + sys.executable + "\n" + FAKE_GH)
        gh.chmod(0o755)
        # The workflow uses GNU stat. Keep the integration test portable to macOS.
        stat = self.bin / "stat"
        stat.write_text("#!" + sys.executable + '\nimport pathlib,sys\nprint(pathlib.Path(sys.argv[-1]).stat().st_size)\n')
        stat.chmod(0o755)
        (self.bin / "python3").symlink_to(sys.executable)
        sleep = self.bin / "sleep"
        sleep.write_text('#!/bin/sh\nexit 0\n')
        sleep.chmod(0o755)
        shutil.copyfile(ROOT / "pipeline_result_contract.py", self.root / "pipeline_result_contract.py")
        shutil.copyfile(Path(checks.__file__), self.root / "otzaria-release-asset-checks.py")
        for name in checks.ASSET_NAMES[:3]:
            (self.root / name).write_bytes(name.encode())
        data = {"schema_version": 1, "asset": {"name": checks.ASSET_NAMES[0], "size": len(checks.ASSET_NAMES[0]),
                "sha256": hashlib.sha256(checks.ASSET_NAMES[0].encode()).hexdigest()},
                "runtime": {"python": "3.12.10", "zlib": "1.3", "zip_compression": "deflate-6"},
                "toolchain": {"schema_version": 1, "python": "3.12.10", "zlib_build": "1.3", "zlib_runtime": "1.3", "gnu_tar": "1.35", "zstd": "1.6.0"}}
        for key in ("config_sha256", "source_links_tree_sha256", "packaged_links_tree_sha256", "lineage_sha256"):
            data[key] = "a" * 64
        (self.root / "otzaria_packaging_result.json").write_text(json.dumps(data))
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        RUNNER_TEMP=str(self.root), GITHUB_REPOSITORY="Otzaria/otzaria-library",
                        EXPECTED_COMMIT="b" * 40, CORRELATION_ID="test-cycle", GITHUB_RUN_ID="123",
                        GITHUB_RUN_ATTEMPT="1", GITHUB_OUTPUT=str(self.root / "output"),
                        API_LOG=str(self.root / "api.jsonl"))

    def run_step(self, pages):
        (self.root / "pages.json").write_text(json.dumps(pages))
        return subprocess.run(["bash", "-c", step_body("Reuse an already complete release or prepare a new draft")],
                              cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)

    def test_unrelated_history_needs_two_equal_listings_and_creation_id_drives_four_uploads(self):
        pages = [[{"id": i, "tag_name": f"fordb-{i}", "assets": []} for i in range(100)],
                 [{"id": 100, "tag_name": "handoff-100", "assets": []}]]
        result = self.run_step(pages)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        calls = [json.loads(line) for line in (self.root / "api.jsonl").read_text().splitlines()]
        self.assertEqual(7, len(calls), calls)  # two equal listings, one POST, four uploads
        self.assertEqual(2, sum('--slurp' in call for call in calls))
        self.assertEqual(4, sum(any('/releases/987/assets?' in arg for arg in call) for call in calls))
        self.assertIn('release_id=987', (self.root / "output").read_text())

    def test_release_hidden_by_a_deletion_mid_scan_is_found_by_a_later_listing(self):
        draft = {"id": 2, "tag_name": "library-links-incomplete", "draft": True,
                 "target_commitish": self.env["EXPECTED_COMMIT"], "assets": []}
        # The first listing skipped the draft (a neighbour was deleted mid-scan).
        (self.root / "pages-1.json").write_text(json.dumps([[]]))
        result = self.run_step([[draft]])
        self.assertNotEqual(0, result.returncode)
        self.assertIn('lacks mandatory provenance', result.stderr)
        self.assertEqual('3', (self.root / 'listings').read_text())
        self.assertNotIn('"POST"', (self.root / "api.jsonl").read_text())

    def test_listing_that_never_settles_fails_without_creating_a_draft(self):
        for listing in range(1, 5):
            pages = [[{"id": listing, "tag_name": f"library-links-{listing}", "draft": True,
                       "target_commitish": "c" * 40, "assets": []}]]
            (self.root / f"pages-{listing}.json").write_text(json.dumps(pages))
        result = self.run_step([])
        self.assertNotEqual(0, result.returncode)
        self.assertIn('kept changing', result.stderr)
        self.assertNotIn('"POST"', (self.root / "api.jsonl").read_text())

    def test_partial_draft_on_a_later_page_is_not_ignored(self):
        draft = {"id": 2, "tag_name": "library-links-incomplete", "draft": True,
                 "target_commitish": self.env["EXPECTED_COMMIT"], "assets": []}
        result = self.run_step([[], [draft]])
        self.assertNotEqual(0, result.returncode)
        self.assertIn('lacks mandatory provenance', result.stderr)
        calls = (self.root / "api.jsonl").read_text()
        self.assertNotIn('"POST"', calls)

    def test_published_release_without_a_git_tag_is_fatal(self):
        release = {"id": 2, "tag_name": "library-links-untagged", "draft": False,
                   "target_commitish": "c" * 40, "assets": []}
        self.env["MISSING_TAG"] = "1"
        result = self.run_step([[release]])
        self.assertNotEqual(0, result.returncode, result.stdout)
        self.assertIn('has no resolvable Git tag ref', result.stderr)
        self.assertNotIn('"POST"', (self.root / "api.jsonl").read_text())

    def upload_calls(self):
        calls = [json.loads(line) for line in (self.root / 'api.jsonl').read_text().splitlines()]
        uploads = [call for call in calls if any('uploads.github.com/' in arg for arg in call)]
        deletes = [call[-1] for call in calls if 'DELETE' in call]
        return uploads, deletes

    def test_transient_upload_failure_is_retried_after_removing_the_partial_asset(self):
        self.env['FAIL_UPLOAD'] = '1'
        result = self.run_step([])
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        uploads, deletes = self.upload_calls()
        self.assertEqual(5, len(uploads))
        self.assertEqual(2, sum(any('name=otzaria_latest.zip' in arg for arg in call) for call in uploads))
        self.assertEqual(['repos/Otzaria/otzaria-library/releases/assets/55'], deletes)
        self.assertIn('release_id=987', (self.root / 'output').read_text())

    def test_persistent_upload_failure_fails_after_all_uploads_and_removes_the_draft(self):
        self.env['FAIL_UPLOAD'] = '99'
        result = self.run_step([])
        self.assertNotEqual(0, result.returncode)
        self.assertIn('upload failed', result.stderr)
        uploads, deletes = self.upload_calls()
        self.assertEqual(7, len(uploads))  # four attempts for one file, one for each other
        self.assertEqual('repos/Otzaria/otzaria-library/releases/987', deletes[-1])
        self.assertEqual(4, len(deletes))  # three stale partial assets, then the draft
        self.assertFalse((self.root / 'output').exists())

    def leftover_draft(self, *uploaded, **changes):
        """The draft that attempt 1 of this run left behind when its runner died."""
        self.env["GITHUB_RUN_ATTEMPT"] = "2"
        draft = {"id": 500, "tag_name": "library-links-123-1-" + "b" * 12, "draft": True,
                 "target_commitish": self.env["EXPECTED_COMMIT"],
                 "assets": [{"id": i + 10, "name": name, "size": 1, "state": "uploaded"}
                            for i, name in enumerate(uploaded)]}
        draft.update(changes)
        (self.root / "leftover.json").write_text(json.dumps(draft))
        return draft

    def test_incomplete_draft_of_a_dead_earlier_attempt_is_replaced(self):
        # The provenance attempt 1 really uploaded, so the recovery gates see a genuine one.
        self.prepare_remote()
        shutil.copyfile(self.root / checks.ASSET_NAMES[-1], self.root / "candidate-provenance.json")
        zip_name, *others = checks.ASSET_NAMES
        partial_zip = [{"id": 9, "name": zip_name, "size": 0, "state": "starter"}]
        for label, draft in {
            "nothing uploaded": self.leftover_draft(),
            "no provenance": self.leftover_draft(zip_name),
            "provenance but no ZIP": self.leftover_draft(*others),
            "ZIP cut off": (lambda d: dict(d, assets=d["assets"] + partial_zip))(self.leftover_draft(*others)),
        }.items():
            with self.subTest(label):
                for name in ("api.jsonl", "listings", "output"):
                    (self.root / name).unlink(missing_ok=True)
                (self.root / "leftover.json").write_text(json.dumps(draft))
                result = self.run_step([[draft]])
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                calls = [json.loads(line) for line in (self.root / "api.jsonl").read_text().splitlines()]
                deletes = [i for i, call in enumerate(calls) if "DELETE" in call]
                self.assertEqual(["repos/Otzaria/otzaria-library/releases/500"], [calls[i][-1] for i in deletes])
                self.assertLess(deletes[0], next(i for i, call in enumerate(calls) if "POST" in call))
                self.assertIn("tag=library-links-123-2-" + "b" * 12, (self.root / "output").read_text())

    def test_only_a_provably_abandoned_draft_is_deleted(self):
        complete = [{"id": i, "name": name, "state": "uploaded"} for i, name in enumerate(checks.ASSET_NAMES)]
        listed = self.leftover_draft()
        for label, listing, current in (
            ("another run", dict(listed, tag_name="library-links-122-1-" + "b" * 12), {}),
            ("this attempt", dict(listed, tag_name="library-links-123-2-" + "b" * 12), {}),
            ("a hand-made tag", dict(listed, tag_name="library-links-manual"), {}),
            ("published", dict(listed, draft=False), {}),
            ("published since the listing", listed, {"draft": False}),
            ("completed since the listing", listed, {"assets": complete}),
            ("retargeted since the listing", listed, {"target_commitish": "c" * 40}),
        ):
            with self.subTest(label):
                for name in ("api.jsonl", "listings"):
                    (self.root / name).unlink(missing_ok=True)
                (self.root / "leftover.json").write_text(json.dumps(dict(listing, **current)))
                result = self.run_step([[listing]])
                self.assertNotEqual(0, result.returncode)
                self.assertIn("lacks mandatory provenance", result.stderr)
                calls = (self.root / "api.jsonl").read_text()
                self.assertNotIn('"DELETE"', calls)
                self.assertNotIn('"POST"', calls)

    def prepare_remote(self):
        self.assertEqual(0, self.run_step([]).returncode)
        provenance = json.loads((self.root / checks.ASSET_NAMES[-1]).read_text())
        frozen = checks.freeze(self.root)
        remote = {"id": 987, "tag_name": provenance["tag"], "draft": True,
                  "target_commitish": self.env["EXPECTED_COMMIT"],
                  "assets": [{"id": i + 10, **{k: v for k, v in item.items() if k != 'fingerprint'}}
                             for i, item in enumerate(frozen['assets'])]}
        (self.root / 'remote.json').write_text(json.dumps(remote))
        self.env.update(TAG=provenance["tag"], RELEASE_ID="987")
        return remote

    def verify_step(self, **env):
        return subprocess.run(["bash", "-c", step_body("Verify draft bytes and publish last")],
                              cwd=self.root, env=dict(self.env, **env), capture_output=True, text=True, timeout=15)

    def test_visibility_delay_retries_metadata_then_publishes(self):
        self.prepare_remote()
        result = self.verify_step(METADATA_LAG="1")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertTrue((self.root / "published").exists())
        self.assertGreater(int((self.root / "reads").read_text()), 2)

    def test_local_mutation_during_polling_never_publishes(self):
        self.prepare_remote()
        result = self.verify_step(MUTATE_ASSET="1")
        self.assertNotEqual(0, result.returncode)
        self.assertIn('changed after freeze', result.stderr)
        self.assertFalse((self.root / "published").exists())

    def test_api_failure_cannot_publish_using_stale_remote_metadata(self):
        remote = self.prepare_remote()
        (self.root / 'otzaria-release-assets.json').write_text(json.dumps(remote))
        result = self.verify_step(GET_ERROR="1")
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / "published").exists())

    def test_helper_is_loaded_from_workflow_sha_when_historical_target_has_no_helper(self):
        helper = self.root / 'otzaria-release-asset-checks.py'
        helper.unlink()
        control_sha = 'd' * 40
        env = dict(self.env, CONTROL_SHA=control_sha, CONTROL_HELPER=checks.__file__)
        result = subprocess.run(["bash", "-c", step_body("Load release verifier from the exact workflow commit")],
                                cwd=self.root, env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(Path(checks.__file__).read_bytes(), helper.read_bytes())
        self.assertIn('?ref=' + control_sha, (self.root / 'api.jsonl').read_text())

    def test_complete_draft_is_recovered_then_published(self):
        remote = self.prepare_remote()
        provenance = self.root / checks.ASSET_NAMES[-1]
        shutil.copyfile(provenance, self.root / 'candidate-provenance.json')
        # A later run starts from a fresh checkout: no local provenance file.
        provenance.unlink()
        (self.root / 'api.jsonl').unlink()
        (self.root / 'listings').unlink()
        self.env.update(GITHUB_RUN_ID="124")
        result = self.run_step([[remote]])
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        output = (self.root / 'output').read_text()
        self.assertIn('reused=false', output)
        self.assertIn('tag=' + remote['tag_name'], output)
        self.assertEqual((self.root / 'candidate-provenance.json').read_bytes(), provenance.read_bytes())
        calls = (self.root / 'api.jsonl').read_text()
        self.assertNotIn('"POST"', calls)
        self.assertNotIn('uploads.github.com', calls)
        result = self.verify_step()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertTrue((self.root / 'published').exists())

    def test_complete_release_is_reused_without_creation_or_upload(self):
        remote = self.prepare_remote()
        (self.root / 'published').touch()
        (self.root / 'listings').unlink()
        remote['draft'] = False
        shutil.copyfile(self.root / checks.ASSET_NAMES[-1], self.root / 'candidate-provenance.json')
        (self.root / 'api.jsonl').unlink()
        result = self.run_step([[remote]])
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('reused=true', (self.root / 'output').read_text())
        calls = (self.root / 'api.jsonl').read_text()
        self.assertNotIn('"POST"', calls)
        self.assertNotIn('uploads.github.com', calls)


if __name__ == "__main__":
    unittest.main()
