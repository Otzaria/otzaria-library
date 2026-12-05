"""Exercise the prepare workflow against local Git repositories, without a corpus.

Only transport failures and timing are injected. Git, the CSV generator and the
manifest writer run for real, including in a shallow checkout like Actions uses.
"""

import csv
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/update-library.yml"
SYNC = "sync_and_merge_folders.py"
MANIFESTS = ".github/scripts/write_prepare_manifests.py"
BOOKS = "MoreBooks/ספרים/אוצריא"


def step_body(name, marker="- name:"):
    text = WORKFLOW.read_text(encoding="utf-8")
    marker = f"      {marker} {name}\n"
    assert text.count(marker) == 1, marker
    rest = text.split(marker, 1)[1].split("        run: |\n", 1)[1]
    lines = []
    for line in rest.splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        lines.append(line[10:])
    return "\n".join(lines) + "\n"


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
class PreparePushTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="prepare-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / "origin.git"
        self.worker = self.root / "worker"
        self.writer = self.root / "writer"
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git(self.root, "init", "--bare", "--initial-branch=main", str(self.remote))
        self.git(self.root, "clone", str(self.remote), str(self.writer))
        self.configure(self.writer)
        for name in (SYNC, MANIFESTS, "manual_links_packaging.py"):
            target = self.writer / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        self.write(self.writer, ".gitignore", "__pycache__/\n")
        self.write(self.writer, "manual_links_sync.json", json.dumps({
            "schema_version": 1,
            "seforim_tool_ref": "refs/heads/otzaria",
            "links_roots": [{"path": "links", "expected_state": "present"}],
        }))
        for name, data in (
            ("links/one.json", "[]"),
            (f"{BOOKS}/אודות התוכנה/.keep", ""),
            (f"{BOOKS}/ספר.txt", "תוכן\nשורה\n"),
            ("DictaToOtzaria/לא ערוך/ספרים/אוצריא/דיקטה.txt", "תוכן"),
            ("fordb_latest_pointer.json", "{}"),
        ):
            self.write(self.writer, name, data)
        self.git(self.writer, "add", ".")
        self.git(self.writer, "commit", "-qm", "seed")
        self.git(self.writer, "push", "-q", "origin", "main")
        self.base = self.git(self.remote, "rev-parse", "main").strip()
        self.git(self.root, "clone", "--depth=1", self.remote.as_uri(), str(self.worker))
        self.configure(self.worker)
        self.assertEqual(self.git(self.worker, "rev-parse", "--is-shallow-repository").strip(), "true")
        for name in (SYNC, MANIFESTS):
            subprocess.run([sys.executable, name], cwd=self.worker, env=self.env,
                           check=True, capture_output=True)
        self.calls = self.root / "python-calls"
        self.pushes = self.root / "push-count"
        self.sleeps = self.root / "sleeps"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.write(bin_dir, "python3", "#!/bin/sh\n"
                   f"printf '%s\\n' \"$1\" >> {shlex.quote(str(self.calls))}\n"
                   f"exec {shlex.quote(sys.executable)} \"$@\"\n")
        (bin_dir / "python3").chmod(0o755)
        self.env.update(PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                        RUNNER_TEMP=str(self.root), PUSH_COUNT=str(self.pushes),
                        SLEEP_LOG=str(self.sleeps), TEST_PYTHON=sys.executable,
                        WRITER=str(self.writer))
        self.racer = self.root / "race.py"
        self.racer.write_text("""import json, os, pathlib, subprocess, sys
r=pathlib.Path(os.environ['WRITER']); n=sys.argv[1]
(r/'MoreBooks/ספרים/אוצריא'/('חדש'+n+'.txt')).write_text('ספר חדש\\n'+n, encoding='utf-8')
(r/'fordb_latest_pointer.json').write_text(json.dumps({'concurrent':n}))
for args in [('add','.'),('commit','-qm','concurrent '+n),('push','-q','origin','main')]:
    subprocess.run(['git', *args],cwd=r,check=True)
""", encoding="utf-8")
        self.env["RACE_HELPER"] = str(self.racer)

    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def configure(self, repo):
        self.git(repo, "config", "user.name", "Test writer")
        self.git(repo, "config", "user.email", "test@example.invalid")

    @staticmethod
    def write(root, name, data):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")

    def run_push(self, races=0, failures=0, lose_ack=0, auth_error="", server_race=False):
        self.env.update(RACES=str(races), FAILURES=str(failures), LOSE_ACK=str(lose_ack),
                        AUTH_ERROR=auth_error, SERVER_RACE=str(server_race))
        prefix = """
sleep() { printf '%s\\n' "$1" >> "$SLEEP_LOG"; }
git() {
  if [ "$1" = push ]; then
    local count=0
    if [ -f "$PUSH_COUNT" ]; then count=$(cat "$PUSH_COUNT"); fi
    count=$((count + 1))
    echo "$count" > "$PUSH_COUNT"
    if [ "$count" -le "$RACES" ]; then
      "$TEST_PYTHON" "$RACE_HELPER" "$count" || return $?
      if [ "$SERVER_RACE" = True ]; then
        printf '!\\tHEAD:refs/heads/main\\t[remote rejected] (failed to update ref)\\n'
        return 1
      fi
    fi
    if [ -n "$AUTH_ERROR" ]; then echo "$AUTH_ERROR" >&2; return 128; fi
    if [ "$count" -le "$FAILURES" ]; then echo 'transport interrupted' >&2; return 1; fi
    command git "$@" || return $?
    if [ "$count" -eq "$LOSE_ACK" ]; then return 1; fi
  else
    command git "$@"
  fi
}
"""
        return subprocess.run(["bash", "-c", prefix + step_body("Commit all prepared source updates")],
                              cwd=self.worker, env=self.env, capture_output=True, text=True,
                              timeout=30)

    def assert_rebuilds(self, count):
        calls = self.calls.read_text().splitlines() if self.calls.exists() else []
        self.assertEqual(calls.count(SYNC), count)
        self.assertEqual(calls.count(MANIFESTS), count)

    def assert_published(self, result, races=0):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git(self.worker, "rev-parse", "HEAD"),
                         self.git(self.remote, "rev-parse", "main"))
        self.assertEqual(self.git(self.worker, "status", "--porcelain"), "")
        manifest = json.loads((self.worker / "files_manifest.json").read_text(encoding="utf-8"))
        with (self.worker / BOOKS / "אודות התוכנה/SourcesBooks.csv").open(encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        for n in range(1, races + 1):
            name = f"{BOOKS}/חדש{n}.txt"
            self.assertEqual(manifest[name]["hash"], hashlib.sha256((self.worker / name).read_bytes()).hexdigest())
            self.assertTrue(any(row[0] == f"חדש{n}.txt" for row in rows))
        if races:
            pointer = json.loads((self.worker / "fordb_latest_pointer.json").read_text())
            self.assertEqual(pointer["concurrent"], str(races))

    def test_first_push_needs_no_rebuild(self):
        self.assert_published(self.run_push())
        self.assert_rebuilds(0)

    def test_concurrent_book_and_pointer_are_preserved(self):
        self.assert_published(self.run_push(races=1), races=1)
        self.assert_rebuilds(1)
        self.assertFalse(self.sleeps.exists())

    def test_four_races_recover_on_the_last_attempt(self):
        self.assert_published(self.run_push(races=4), races=4)
        self.assert_rebuilds(4)

    def test_main_can_move_after_the_server_advertises_it(self):
        self.assert_published(self.run_push(races=1, server_race=True), races=1)
        self.assert_rebuilds(1)

    def test_rewritten_main_is_not_reset_or_overwritten(self):
        self.git(self.writer, "checkout", "--orphan", "rewritten")
        self.git(self.writer, "commit", "-qm", "rewritten root")
        self.git(self.writer, "push", "--force", "origin", "HEAD:main")
        rewritten = self.git(self.remote, "rev-parse", "main")
        result = self.run_push()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), rewritten)
        self.assertEqual(self.git(self.worker, "rev-parse", "HEAD^"), self.base + "\n")
        self.assert_rebuilds(0)

    def test_repeated_races_are_bounded(self):
        result = self.run_push(races=5)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.pushes.read_text().strip(), "5")
        self.assert_rebuilds(4)

    def test_transport_failure_reuses_the_same_commit(self):
        self.assert_published(self.run_push(failures=2))
        self.assert_rebuilds(0)
        self.assertEqual(self.sleeps.read_text().splitlines(), ["5", "10"])
        self.assertEqual(self.git(self.remote, "rev-list", "--count", f"{self.base}..main").strip(), "1")

    def test_transport_outage_is_bounded_without_rebuilding(self):
        result = self.run_push(failures=5)
        self.assertEqual(result.returncode, 1)
        self.assert_rebuilds(0)
        self.assertEqual(self.pushes.read_text().strip(), "5")

    def test_lost_acknowledgement_is_confirmed_without_another_push(self):
        self.assert_published(self.run_push(lose_ack=1))
        self.assert_rebuilds(0)
        self.assertEqual(self.pushes.read_text().strip(), "1")

    def test_lost_acknowledgement_on_last_attempt_is_also_confirmed(self):
        self.assert_published(self.run_push(failures=4, lose_ack=5))
        self.assert_rebuilds(0)

    def test_server_policy_rejection_fails_immediately(self):
        hook = self.remote / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho 'denied by policy' >&2\nexit 1\n")
        hook.chmod(0o755)
        result = self.run_push()
        self.assertEqual(result.returncode, 1)
        self.assertIn("rejected by the server", result.stdout)
        self.assert_rebuilds(0)
        self.assertEqual(self.pushes.read_text().strip(), "1")
        self.assertFalse(self.sleeps.exists())

    def test_authentication_error_fails_immediately(self):
        result = self.run_push(auth_error="fatal: Authentication failed")
        self.assertEqual(result.returncode, 1)
        self.assert_rebuilds(0)
        self.assertEqual(self.pushes.read_text().strip(), "1")
        self.assertFalse(self.sleeps.exists())

    def test_feature_branch_cannot_publish_to_main(self):
        self.git(self.worker, "switch", "-c", "feature")
        self.write(self.worker, "unreviewed.txt", "must stay on feature")
        self.git(self.worker, "add", "unreviewed.txt")
        self.git(self.worker, "commit", "-qm", "unreviewed")
        result = self.run_push()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main").strip(), self.base)
        self.assertFalse(self.pushes.exists())

    def test_detached_checkout_cannot_publish_to_main(self):
        self.git(self.worker, "checkout", "--detach")
        self.assertEqual(self.run_push().returncode, 2)
        self.assertFalse(self.pushes.exists())


class PrepareDispatchTest(unittest.TestCase):
    def validate(self, ref):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, MODE="prepare_only", EXPECTED="", CORRELATION="",
                       SAGA_RUN_ID="", SAGA_RUN_ATTEMPT="", WORKFLOW_REF=ref,
                       GITHUB_OUTPUT=str(Path(directory) / "output"))
            return subprocess.run(["bash", "-c", step_body("validate", marker="- id:")],
                                  env=env, capture_output=True, text=True)

    def test_main_is_allowed(self):
        self.assertEqual(self.validate("refs/heads/main").returncode, 0)

    def test_feature_branch_is_rejected_before_checkout(self):
        self.assertEqual(self.validate("refs/heads/feature").returncode, 2)

    def test_prepare_checkout_explicitly_selects_main(self):
        checkout = WORKFLOW.read_text().split("- name: Checkout main with LFS\n", 1)[1].split("\n      - ", 1)[0]
        self.assertIn("          ref: main\n", checkout)


if __name__ == "__main__":
    unittest.main()
