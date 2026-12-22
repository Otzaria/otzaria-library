import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).parent
SCRIPT = HERE / "pipeline_alert.sh"
WORKFLOWS = HERE.parent / "workflows"
GUARD_OFF = "מנגנון ההתאוששות של הבנייה השבועית כבוי"
GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$CALLS"
if [ "$1 $2" = "issue list" ]; then cat "$ISSUES"; fi
"""


@unittest.skipIf(b"\r\n" in SCRIPT.read_bytes(), "checked out with CRLF")
class PipelineAlertTest(unittest.TestCase):
    def writes(self, issues, body):
        """The `gh issue` writes one call makes, given the open issues and the body."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "gh").write_text(GH, encoding="utf-8", newline="\n")
            (root / "gh").chmod(0o755)
            (root / "issues").write_text(json.dumps(issues), encoding="utf-8")
            (root / "calls").touch()
            if body is not None:
                (root / "body").write_text(body, encoding="utf-8", newline="\n")
            env = {**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}", "CALLS": str(root / "calls"),
                   "ISSUES": str(root / "issues"), "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "9"}
            subprocess.run(["bash", str(SCRIPT), "תקוע", str(root / "body")], env=env, check=True, capture_output=True)
            calls = (root / "calls").read_text(encoding="utf-8").splitlines()
            return [" ".join(call.split()[1:3]) for call in calls if not call.startswith("issue list")]

    def test_a_problem_opens_one_issue_and_repeating_it_is_silent(self):
        self.assertEqual(self.writes([{"number": 4, "title": "אחר", "body": "x"}], "- a\n"), ["create -R"])
        # GitHub hands the body back with CRLF.
        self.assertEqual(self.writes([{"number": 5, "title": "תקוע", "body": "- a\r\n- b"}], "- a\n- b\n"), [])

    def test_a_changed_problem_notifies_on_the_same_issue(self):
        self.assertEqual(self.writes([{"number": 5, "title": "תקוע", "body": "- a"}], "- b\n"), ["edit 5", "comment 5"])

    def test_no_problem_closes_only_its_own_issue(self):
        for body in (None, ""):
            self.assertEqual(self.writes([{"number": 5, "title": "תקוע", "body": "- a"}], body), ["close 5"])
            self.assertEqual(self.writes([{"number": 4, "title": "אחר", "body": "x"}], body), [])


class WiringTest(unittest.TestCase):
    def step(self, workflow, name):
        text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
        self.assertIn("  issues: write\n", text.split("\njobs:\n", 1)[0])
        return text.split(f"      - name: {name}\n", 1)[1].split("\n      - ", 1)[0]

    def test_an_alert_can_never_fail_the_pipeline(self):
        reconcile = self.step("reconcile-sagas.yml", "Keep one issue open while a saga needs a person")
        weekly = self.step("weekly-pipeline.yml", "Check that the recovery guard is on")
        for step in (reconcile, weekly):
            self.assertIn("        continue-on-error: true\n", step)
            self.assertIn("GH_TOKEN: ${{ github.token }}", step)
            self.assertIn(GUARD_OFF, step)
        self.assertIn("if: always()", reconcile)
        self.assertIn('[ "$OUTCOME" != success ] && [ ! -s "$ALERT_FILE" ]', reconcile)


if __name__ == "__main__":
    unittest.main()
