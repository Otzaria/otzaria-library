"""Run the refresh step of sync-manual-links.yml on local repositories.

Git, the step body and the packaging gate are real.  Only the Kotlin tool is a
stand-in: it copies the roots, edits them as the test says and writes the lineage.
Each case starts from the partial, sparse clone that actions/checkout makes, and the
commit that lands on main is compared with the one a full checkout pushes.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_manual_links_observability import BASH, REFRESH_STEP, WORKFLOWS, step_body


SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]
HELPER = "checkout_links_roots.sh"
WORKFLOW = WORKFLOWS / "sync-manual-links.yml"
HEBREW = "Dicta/ערוך/links"
BOOK = "MoreBooks/ספרים/אוצריא/ספר.txt"
CONFIG = {
    "schema_version": 1,
    "seforim_tool_ref": "refs/heads/otzaria",
    "links_roots": [
        {"path": HEBREW, "expected_state": "present"},
        {"path": "MoreBooks/links", "expected_state": "present"},
        {"path": "Orayta/links", "expected_state": "absent"},
    ],
}

TOOL = r'''#!/usr/bin/env python3
import hashlib, json, os, pathlib, shutil, sys
args = dict(a[2:].split("=", 1) for a in sys.argv if a.startswith("-P"))
repo, out = pathlib.Path(args["manualLinksRepo"]), pathlib.Path(args["manualLinksOutput"])
sys.path.insert(0, str(repo))
import manual_links_packaging as p
turn = pathlib.Path(os.environ["RUNNER_TEMP"], "tool-runs")
with turn.open("a") as log:
    log.write(json.dumps(sorted(x.relative_to(repo).as_posix() for x in repo.rglob("*")
                                if x.is_file() and x.name != ".git"), ensure_ascii=False) + "\n")
config = p.validate_config(p.load_json(pathlib.Path(args["manualLinksConfig"])))
old = p.load_json(pathlib.Path(args["manualLinksLineage"]))
for entry in config["links_roots"]:
    if entry["expected_state"] == "present":
        shutil.copytree(repo / entry["path"], out / entry["path"])
edits = json.loads(os.environ["EDITS"])
for name, text in edits.get("write", {}).items():
    (out / name).write_text(text, encoding="utf-8")
for name in edits.get("delete", []):
    (out / name).unlink()
for name, text in edits.get("stray", {}).items():
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
source, packaged, _ = p.tree_hashes(out, config)
new = dict(old, source_links_tree_sha256=source, packaged_links_tree_sha256=packaged,
           config_sha256=p.sha256_file(repo / p.CONFIG_NAME))
new["sefaria"] = dict(old["sefaria"], tag="new")
sha = lambda data: hashlib.sha256(data).hexdigest()
report = p.canonical_bytes({"status": "ok", "files": {
    "changed": len(edits.get("write", {})) + len(edits.get("delete", [])), "renamed": 0},
    "input_lineage": old, "output_lineage": new}) + b"\n"
lineage = p.canonical_bytes(new) + b"\n"
(out / "manual_links_refresh_report.json").write_bytes(report)
(out / "manual_links_lineage.json").write_bytes(lineage)
(out / "manual_links_ref_fingerprints.json").write_text('{"new":1}\n')
(out / ".manual-links-refresh-complete").write_bytes(p.canonical_bytes({"schema_version": 1,
    "status": "ok", "report_sha256": sha(report), "lineage_sha256": sha(lineage)}) + b"\n")
race = pathlib.Path(os.environ["RUNNER_TEMP"], "race.sh")
if race.exists() and len(turn.read_text().splitlines()) == 1:
    import subprocess
    subprocess.run(["bash", "-e", str(race)], check=True, capture_output=True)
'''


def lineage(tree, config):
    sys.path.insert(0, str(ROOT))
    import manual_links_packaging as p
    source, packaged, _ = p.tree_hashes(tree, config)
    digest = "a" * 64
    return p.canonical_bytes({
        "schema_version": 1, "seforim_tool_commit": "b" * 40,
        "source_links_tree_sha256": source, "packaged_links_tree_sha256": packaged,
        "config_sha256": p.sha256_file(tree / p.CONFIG_NAME),
        "sefaria": {"tag": "old", "release_metadata_sha256": digest, "run_id": 1, "run_attempt": 1,
                    "applied_changelog_chain": [],
                    "archive": {"sha256": digest, "size": 1,
                                "parts": [{"name": "a", "sha256": digest, "size": 1}]}},
    }) + b"\n"


@unittest.skipIf(BASH is None or not shutil.which("rsync"), "needs bash with jq and git, and rsync")
class SparseRefreshTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="sparse-sync-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.remote, self.writer = self.root / "origin.git", self.root / "writer"
        self.git(self.root, "init", "-q", "--bare", "--initial-branch=main", str(self.remote))
        self.git(self.remote, "config", "uploadpack.allowFilter", "true")
        self.git(self.remote, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.git(self.root, "clone", "-q", str(self.remote), str(self.writer))
        self.identify(self.writer)
        self.write(self.writer, "manual_links_sync.json", json.dumps(CONFIG, ensure_ascii=False))
        for name, text in ((f"{HEBREW}/א_links.json", "[1]\n"), (f"{HEBREW}/ב_links.json", "[2]\n"),
                           ("MoreBooks/links/ג_links.json", "[3]\n"), ("MoreBooks/logo.txt", "logo"),
                           (BOOK, "a book\n"), ("Orayta/ספרים/ספר ב.txt", "another book\n"),
                           ("manual_links_ref_fingerprints.json", '{"old":1}\n'),
                           (".gitignore", "__pycache__/\n")):
            self.write(self.writer, name, text)
        shutil.copyfile(ROOT / "manual_links_packaging.py", self.writer / "manual_links_packaging.py")
        scripts = self.writer / ".github/scripts"
        scripts.mkdir(parents=True)
        for name in (HELPER, "manual_links_refresh_summary.sh"):
            if (SCRIPTS / name).exists():
                shutil.copyfile(SCRIPTS / name, scripts / name)
        (self.writer / "manual_links_lineage.json").write_bytes(lineage(self.writer, CONFIG))
        self.publish("seed")

    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def identify(self, repo):
        self.git(repo, "config", "user.name", "Test writer")
        self.git(repo, "config", "user.email", "test@example.invalid")

    @staticmethod
    def write(root, name, text):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")

    def publish(self, message):
        self.git(self.writer, "add", "-A")
        self.git(self.writer, "commit", "-qm", message)
        self.git(self.writer, "push", "-q", "origin", "HEAD:main")

    def checkout(self, name, sparse=True):
        """What actions/checkout@v5 runs for fetch-depth 0, with or without sparse-checkout."""
        tree = self.root / name
        tree.mkdir()
        self.git(tree, "init", "-q", "--initial-branch=main")
        self.git(tree, "remote", "add", "origin", self.remote.as_uri())
        self.git(tree, "config", "--local", "gc.auto", "0")
        refs = ["+refs/heads/*:refs/remotes/origin/*", "+refs/tags/*:refs/tags/*"]
        if sparse:
            self.git(tree, "fetch", "-q", "--prune", "--filter=blob:none", "origin", *refs)
            self.git(tree, "sparse-checkout", "set", ".github")
        else:
            self.git(tree, "fetch", "-q", "--prune", "origin", *refs)
        self.git(tree, "checkout", "-q", "--force", "-B", "main", "refs/remotes/origin/main")
        return tree

    def helper(self, tree):
        return subprocess.run([BASH, str(SCRIPTS / HELPER), str(tree)], env=self.env,
                              capture_output=True, text=True, timeout=60)

    def refresh(self, tree, mode="refresh", race="", **edits):
        """The whole step, in ``tree`` as $GITHUB_WORKSPACE."""
        temp = self.root / (tree.name + "-temp")
        temp.mkdir()
        if race:
            (temp / "race.sh").write_text(race, encoding="utf-8")
        self.write(tree, "seforim-tool/gradlew", TOOL)
        (tree / "seforim-tool/gradlew").chmod(0o755)
        self.write(tree, "sefaria-chain/export-root.txt", str(temp))
        env = dict(self.env, RUNNER_TEMP=str(temp), GITHUB_WORKSPACE=str(tree), MODE=mode,
                   GITHUB_OUTPUT=str(temp / "output"), PIPELINE_TOKEN="token", TOOL_SHA="b" * 40,
                   METADATA_SHA="a" * 64, SEFARIA_TAG="new", EXPECTED_OLD_CONFIG_SHA="",
                   EXPECTED_OLD_TOOL_COMMIT="", WRITER=str(self.writer),
                   PYTHONDONTWRITEBYTECODE="1", EDITS=json.dumps(edits, ensure_ascii=False))
        result = subprocess.run([BASH, "-c", step_body(REFRESH_STEP)], cwd=tree, env=env,
                                capture_output=True, text=True, timeout=120)
        runs = temp / "tool-runs"
        result.seen = [set(json.loads(line)) for line in runs.read_text().splitlines()] if runs.exists() else []
        return result

    def sparse_refresh(self, **edits):
        tree = self.checkout("sparse")
        prepared = self.helper(tree)
        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        self.assertNotIn("::warning::", prepared.stdout)
        return tree, self.refresh(tree, **edits)

    def main_tree(self):
        return self.git(self.remote, "rev-parse", "main^{tree}")

    def assert_same_as_full(self, **edits):
        """Push the edits from a sparse checkout, then from a full one on the same main."""
        base = self.git(self.remote, "rev-parse", "main")
        tree, sparse = self.sparse_refresh(**edits)
        self.assertEqual(sparse.returncode, 0, sparse.stdout + sparse.stderr)
        for seen in sparse.seen:
            self.assertNotIn(BOOK, seen)
        # Not one git command of the step may fetch a book lazily, up to the push included.
        missing = self.git(tree, "rev-list", "--objects", "--missing=print", "HEAD").split()
        self.assertIn("?" + self.git(self.remote, "rev-parse", f"{base}:{BOOK}"), missing)
        pushed = self.main_tree()
        self.git(self.remote, "update-ref", "refs/heads/main", base)
        full = self.refresh(self.checkout("full", sparse=False), mode="migrate", **edits)
        self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
        self.assertIn(BOOK, full.seen[0])
        self.assertEqual(pushed, self.main_tree())
        self.assertEqual(self.git(self.remote, "diff", "--name-only", base, "main", "--", BOOK, "Orayta"), "")
        return self.git(self.remote, "-c", "core.quotePath=false", "diff", "--no-renames",
                        "--name-status", base, "main").split("\n")

    def test_a_change_a_deletion_and_a_new_file_land_like_from_a_full_checkout(self):
        changed = self.assert_same_as_full(
            write={f"{HEBREW}/א_links.json": "[10]\n", "MoreBooks/links/חדש_links.json": "[4]\n"},
            delete=[f"{HEBREW}/ב_links.json"])
        self.assertEqual(sorted(changed), sorted([
            f"M\t{HEBREW}/א_links.json", f"D\t{HEBREW}/ב_links.json",
            "A\tMoreBooks/links/חדש_links.json", "M\tmanual_links_lineage.json",
            "M\tmanual_links_ref_fingerprints.json"]))

    def test_a_refresh_without_link_changes_commits_only_the_state_files(self):
        self.assertEqual(self.assert_same_as_full(), [
            "M\tmanual_links_lineage.json", "M\tmanual_links_ref_fingerprints.json"])

    def test_each_round_takes_its_roots_from_the_main_of_that_round(self):
        """main gains a book, a link and a new root between the refresh and its push."""
        config = json.loads(json.dumps(CONFIG))
        config["links_roots"].append({"path": "New/links", "expected_state": "present"})
        (self.root / "config.json").write_text(json.dumps(config), encoding="utf-8")
        race = f'''cd "$WRITER"
mkdir -p New/links; echo '[7]' > New/links/n_links.json; echo '[8]' > MoreBooks/links/r_links.json
echo 'new book' > MoreBooks/new.txt; cp ../config.json manual_links_sync.json
git add -A; git commit -qm race; git push -q origin HEAD:main'''
        tree, result = self.sparse_refresh(race=race, write={f"{HEBREW}/א_links.json": "[10]\n"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(result.seen), 2)
        self.assertNotIn("New/links/n_links.json", result.seen[0])
        self.assertIn("New/links/n_links.json", result.seen[1])
        self.assertNotIn(BOOK, result.seen[1])
        self.assertEqual(self.git(self.remote, "rev-list", "--count", "main"), "3")
        for name, text in (("New/links/n_links.json", "[7]"), ("MoreBooks/links/r_links.json", "[8]"),
                           ("MoreBooks/new.txt", "new book"), (BOOK, "a book"),
                           (f"{HEBREW}/א_links.json", "[10]")):
            self.assertEqual(self.git(self.remote, "show", f"main:{name}"), text)
        self.assertIn(self.git(self.remote, "rev-parse", "main"),
                      (self.root / "sparse-temp/output").read_text())

    def test_an_absent_root_that_is_back_on_main_is_noticed(self):
        self.write(self.writer, "Orayta/links/x_links.json", "[9]\n")
        self.publish("an absent root is back")
        tree = self.checkout("sparse")
        self.assertEqual(self.helper(tree).returncode, 0)
        check = subprocess.run([sys.executable, "manual_links_packaging.py", "check", "--workspace", "."],
                               cwd=tree, env=self.env, capture_output=True, text=True)
        self.assertEqual(check.returncode, 2)
        self.assertIn("links root configured absent now exists: Orayta/links", check.stderr)

    def test_an_absent_root_that_comes_back_during_the_run_is_noticed(self):
        race = '''cd "$WRITER"; mkdir -p Orayta/links; echo '[9]' > Orayta/links/x_links.json
git add -A; git commit -qm race; git push -q origin HEAD:main'''
        _, result = self.sparse_refresh(race=race)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("links root configured absent now exists: Orayta/links", result.stdout)
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", "main"), "race")

    def test_a_write_outside_the_roots_is_still_forbidden(self):
        base = self.git(self.remote, "rev-parse", "main")
        for number, name in enumerate((BOOK, "Orayta/ספרים/new.txt")):
            tree = self.checkout(f"stray{number}")
            self.assertEqual(self.helper(tree).returncode, 0)
            result = self.refresh(tree, stray={name: "stray\n"})
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn("updater changed paths outside the strict allowlist", result.stderr)
            self.assertEqual(self.git(self.remote, "rev-parse", "main"), base)

    def assert_full(self, tree, result, reason):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"::warning::{reason}", result.stdout)
        self.assertEqual(self.git(tree, "status", "--porcelain"), "")
        tracked = self.git(tree, "ls-files", "-z").split("\0")[:-1]
        self.assertIn(BOOK, tracked)
        for name in tracked:
            self.assertTrue((tree / name).exists(), name)

    def test_without_a_lineage_the_checkout_is_full(self):
        self.git(self.writer, "rm", "-q", "manual_links_lineage.json")
        self.publish("no lineage")
        tree = self.checkout("sparse")
        self.assert_full(tree, self.helper(tree), "HEAD has no manual_links_lineage.json")

    def test_an_unusable_config_means_a_full_checkout(self):
        for number, text in enumerate(("{}", "not json", '{"links_roots": []}',
                                       '{"links_roots": [{"path": "a\\nb"}]}')):
            self.write(self.writer, "manual_links_sync.json", text)
            self.publish("bad config")
            tree = self.checkout(f"bad{number}")
            self.assert_full(tree, self.helper(tree), "cannot read the links roots of HEAD")

    def test_a_tree_that_differs_from_head_means_a_full_checkout(self):
        """Roots that overlap are listed twice on disk, so the proof fails."""
        config = json.loads(json.dumps(CONFIG))
        config["links_roots"].append({"path": "MoreBooks", "expected_state": "present"})
        self.write(self.writer, "manual_links_sync.json", json.dumps(config))
        self.publish("overlapping roots")
        tree = self.checkout("sparse")
        self.assert_full(tree, self.helper(tree), "the links roots on disk differ from HEAD")

    def test_a_round_can_fall_back_to_a_full_worktree(self):
        """The worktree inherits the sparse patterns of the first checkout."""
        tree = self.checkout("sparse")
        self.assertEqual(self.helper(tree).returncode, 0)
        self.git(self.writer, "rm", "-q", "manual_links_lineage.json")
        self.publish("no lineage")
        self.git(tree, "fetch", "-q", "--no-tags", "origin", "main")
        worktree = self.root / "worktree"
        self.git(tree, "worktree", "add", "-q", "--no-checkout", "--detach", str(worktree), "origin/main")
        self.assert_full(worktree, self.helper(worktree), "HEAD has no manual_links_lineage.json")

    def test_a_failed_lazy_fetch_is_retried(self):
        """actions/checkout retries its fetch; the lazy fetch of the blobs has to as well."""
        tree = self.checkout("sparse")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.write(bin_dir, "sleep", '#!/bin/sh\necho "$1" >> "$SLEEPS"\n')
        self.write(bin_dir, "git", f'''#!/bin/sh
case "$*" in *"sparse-checkout set"*) [ -s "$SLEEPS" ] || exit 128 ;; esac
exec {shutil.which("git")} "$@"
''')
        for name in ("sleep", "git"):
            (bin_dir / name).chmod(0o755)
        self.env.update(SLEEPS=str(self.root / "sleeps"), PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        result = self.helper(tree)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("::warning::", result.stdout)
        self.assertEqual((self.root / "sleeps").read_text(), "10\n")
        self.assertFalse((tree / BOOK).exists())


class SparseWorkflowTest(unittest.TestCase):
    """Only a refresh is sparse; migrate also reads books, so it keeps the full checkout."""

    def test_the_first_checkout_is_sparse_only_for_a_refresh(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        checkout = text.split("- name: Checkout current Otzaria main\n", 1)[1].split("\n      - ", 1)[0]
        self.assertIn("          sparse-checkout: ${{ inputs.mode == 'refresh' && '.github' || '' }}\n", checkout)
        # A shallow clone would be one more thing the push depends on.
        self.assertIn("          fetch-depth: 0\n", checkout)
        roots = text.split("- name: Check out the links roots of a refresh\n", 1)
        self.assertEqual(len(roots), 2)
        self.assertTrue(roots[1].startswith(
            "        if: inputs.mode == 'refresh'\n"
            f"        run: bash .github/scripts/{HELPER} .\n"), roots[1][:200])
        self.assertLess(text.index("- name: Check out the links roots of a refresh"),
                        text.index("- name: Validate committed synchronization contract"))

    def test_a_migrate_round_keeps_the_full_worktree(self):
        body = step_body(REFRESH_STEP)
        self.assertIn('if [[ "$MODE" == refresh ]]; then\n'
                      '    git worktree add --no-checkout --detach "$worktree" origin/main\n'
                      f'    bash .github/scripts/{HELPER} "$worktree"\n'
                      '  else\n'
                      '    git worktree add --detach "$worktree" origin/main\n'
                      '  fi\n', body)


if __name__ == "__main__":
    unittest.main()
