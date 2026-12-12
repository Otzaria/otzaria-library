import contextlib
import copy
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import wait_for_saga_child as child

REPO = "Otzaria/SeforimLibrary"
TITLE = "manual-generate-release correlation=sefaria:1:1:tag:" + "a" * 64


def run(status="in_progress", conclusion=None, **changes):
    value = {
        "id": 48995355682, "repository": {"full_name": REPO},
        "event": "workflow_dispatch", "display_title": TITLE,
        "head_sha": "b" * 40, "run_attempt": 1,
        "status": status, "conclusion": conclusion,
    }
    value.update(changes)
    return value


class Clock:
    def __init__(self):
        self.now = 0
        self.sleeps = []

    def read(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class WaitForSagaChildTest(unittest.TestCase):
    def wait(self, responses, **changes):
        self.clock = Clock()
        self.requests = []
        pending = iter(responses)

        def fetch(timeout):
            self.requests.append(timeout)
            return copy.deepcopy(next(pending))

        options = dict(
            fetch=fetch, repo=REPO, run_id=48995355682, title=TITLE,
            clock=self.clock.read, sleep=self.clock.sleep, report=lambda _: None,
            timeout_seconds=12, poll_seconds=5,
        )
        options.update(changes)
        return child.wait_for_success(**options)

    def test_callback_race_waits_for_the_same_attempt_to_succeed(self):
        # DB43 callback arrived before its parent's last sibling job finished.
        value = self.wait([run(), run(), run("completed", "success")])
        self.assertEqual(value["status"], "completed")
        self.assertEqual(value["run_attempt"], 1)
        self.assertEqual(self.clock.sleeps, [5, 5])
        self.assertEqual(self.requests, [12, 7, 2])

    def test_already_successful_child_does_not_sleep(self):
        self.assertEqual(self.wait([run("completed", "success")])["conclusion"], "success")
        self.assertEqual(self.clock.sleeps, [])

    def test_terminal_failure_never_becomes_success_or_a_noop(self):
        for conclusion in ("failure", "cancelled", "timed_out", "skipped", "neutral", None):
            with self.subTest(conclusion=conclusion):
                with self.assertRaisesRegex(child.ChildRunError, "completed with"):
                    self.wait([run(), run("completed", conclusion)])
                self.assertEqual(self.clock.sleeps, [5])

    def test_timeout_is_bounded_and_does_not_issue_a_late_request(self):
        with self.assertRaisesRegex(child.ChildRunError, "within 12s"):
            self.wait([run(), run(), run()])
        self.assertEqual(self.clock.sleeps, [5, 5, 2])
        self.assertEqual(self.clock.now, 12)
        self.assertEqual(len(self.requests), 3)

    def test_fetch_that_finishes_after_deadline_cannot_return_success(self):
        clock = Clock()

        def late_success(timeout):
            self.assertEqual(timeout, 2)
            clock.now = 3
            return run("completed", "success")

        with self.assertRaisesRegex(child.ChildRunError, "within 2s"):
            child.wait_for_success(fetch=late_success, repo=REPO, run_id=48995355682,
                                   title=TITLE, timeout_seconds=2, clock=clock.read)

    def test_identity_mismatches_fail_immediately(self):
        for change in (
            {"id": 9}, {"id": True}, {"repository": {"full_name": "Other/repo"}},
            {"event": "push"}, {"display_title": "wrong"},
            {"head_sha": "short"}, {"run_attempt": 0}, {"run_attempt": True},
        ):
            with self.subTest(change=change), self.assertRaises(child.ChildRunError):
                self.wait([run(**change)])
            self.assertEqual(self.clock.sleeps, [])
        with self.assertRaisesRegex(child.ChildRunError, "expected commit"):
            self.wait([run("completed", "success")], head="c" * 40)

    def test_rerun_or_head_drift_is_not_adopted_mid_wait(self):
        for change in ({"run_attempt": 2}, {"head_sha": "c" * 40}):
            with self.subTest(change=change), self.assertRaisesRegex(child.ChildRunError, "changed"):
                self.wait([run(), run("completed", "success", **change)])

    def test_unknown_or_inconsistent_state_fails(self):
        for status, conclusion in (("unknown", None), ("in_progress", "success")):
            with self.subTest(status=status), self.assertRaisesRegex(child.ChildRunError, "invalid nonterminal"):
                self.wait([run(status, conclusion)])

    def test_api_failure_propagates_without_retrying_or_success(self):
        def failed_fetch(timeout):
            raise subprocess.CalledProcessError(1, ["gh", "api"])
        with self.assertRaises(subprocess.CalledProcessError):
            self.wait([], fetch=failed_fetch)

    def test_cli_failures_exit_nonzero_without_an_output_file(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "child.json"
            args = ["--repo", REPO, "--run-id", "48995355682", "--title", TITLE,
                    "--output", str(output)]
            for reason in ("completed with failure", "did not complete successfully within 300s"):
                with self.subTest(reason=reason), patch.object(
                    child, "wait_for_success", side_effect=child.ChildRunError(reason)
                ), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(child.main(args), 1)
                    self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
