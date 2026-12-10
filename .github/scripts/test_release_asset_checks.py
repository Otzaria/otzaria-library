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

    def test_duplicate_ids_or_tags_across_pages_fail(self):
        first = self.release(1, "library-links-a")
        for other in (first, self.release(2, "library-links-a"), self.release(1, "library-links-b")):
            with self.assertRaisesRegex(ValueError, "duplicate"):
                list(checks.recovery_candidates([[first], [other]]))


FAKE_GH = r'''
import json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ['API_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\n')
if '--slurp' in args:
    print(pathlib.Path('pages.json').read_text())
elif any('/contents/' in arg for arg in args):
    print(pathlib.Path(os.environ['CONTROL_HELPER']).read_text(), end='')
elif any('uploads.github.com/' in arg for arg in args):
    if os.environ.get('FAIL_UPLOAD') and any('name=otzaria_latest.zip' in arg for arg in args):
        sys.exit('upload failed')
    print('{}')
elif any('/releases/assets/' in arg for arg in args):
    print(pathlib.Path('candidate-provenance.json').read_text(), end='')
elif 'POST' in args:
    print('{"id":987}')
elif any('/git/ref/tags/' in arg for arg in args):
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

    def test_unrelated_history_needs_one_listing_and_creation_id_drives_four_uploads(self):
        pages = [[{"id": i, "tag_name": f"fordb-{i}", "assets": []} for i in range(100)],
                 [{"id": 100, "tag_name": "handoff-100", "assets": []}]]
        result = self.run_step(pages)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        calls = [json.loads(line) for line in (self.root / "api.jsonl").read_text().splitlines()]
        self.assertEqual(6, len(calls), calls)  # one listing, one POST, four uploads
        self.assertEqual(1, sum('--slurp' in call for call in calls))
        self.assertEqual(4, sum(any('/releases/987/assets?' in arg for arg in call) for call in calls))
        self.assertIn('release_id=987', (self.root / "output").read_text())

    def test_partial_draft_on_a_later_page_is_not_ignored(self):
        draft = {"id": 2, "tag_name": "library-links-incomplete", "draft": True,
                 "target_commitish": self.env["EXPECTED_COMMIT"], "assets": []}
        result = self.run_step([[], [draft]])
        self.assertNotEqual(0, result.returncode)
        self.assertIn('lacks mandatory provenance', result.stderr)
        calls = (self.root / "api.jsonl").read_text()
        self.assertNotIn('"POST"', calls)

    def test_one_failed_upload_fails_the_step_after_waiting_for_all_uploads(self):
        self.env['FAIL_UPLOAD'] = '1'
        result = self.run_step([])
        self.assertNotEqual(0, result.returncode)
        self.assertIn('upload failed', result.stderr)
        calls = [json.loads(line) for line in (self.root / 'api.jsonl').read_text().splitlines()]
        self.assertEqual(4, sum(any('uploads.github.com/' in arg for arg in call) for call in calls))
        self.assertFalse((self.root / 'output').exists())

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

    def test_complete_release_is_reused_without_creation_or_upload(self):
        remote = self.prepare_remote()
        (self.root / 'published').touch()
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
