#!/usr/bin/env python3
"""Wait briefly for an authoritative saga child to finish, without weakening identity."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import subprocess
import time

ACTIVE_STATUSES = {"queued", "pending", "waiting", "requested", "in_progress"}
SHA40 = re.compile(r"[0-9a-f]{40}")


class ChildRunError(ValueError):
    pass


def check_identity(run: dict, *, repo: str, run_id: int, title: str, head: str) -> tuple:
    if not isinstance(run, dict):
        raise ChildRunError("GitHub child run is not an object")
    if type(run.get("id")) is not int or run["id"] != run_id:
        raise ChildRunError("GitHub child run ID differs from the requested child")
    repository = run.get("repository")
    if not isinstance(repository, dict) or repository.get("full_name") != repo:
        raise ChildRunError("GitHub child repository differs from the requested repository")
    if run.get("event") != "workflow_dispatch" or run.get("display_title") != title:
        raise ChildRunError("GitHub child event/title differs from the canonical saga identity")
    actual_head = run.get("head_sha")
    if not isinstance(actual_head, str) or not SHA40.fullmatch(actual_head):
        raise ChildRunError("GitHub child head is not a full commit")
    if head != "*" and actual_head != head:
        raise ChildRunError("GitHub child head differs from the expected commit")
    attempt = run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise ChildRunError("GitHub child run attempt is not a positive integer")
    return actual_head, attempt


def wait_for_success(*, fetch, repo: str, run_id: int, title: str, head: str = "*",
                     timeout_seconds: float = 300, poll_seconds: float = 5,
                     clock=time.monotonic, sleep=time.sleep, report=print) -> dict:
    """Return only the same authoritative attempt after completed/success.

    A callback can arrive before the producer's final sibling jobs complete.
    Terminal failure, identity drift, API failure, and timeout remain failures:
    a successful deferred/no-op S2 run would falsely satisfy its durable gate.
    """
    if type(run_id) is not int or run_id < 1:
        raise ChildRunError("child run ID must be a positive integer")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ChildRunError("invalid child repository")
    if head != "*" and not SHA40.fullmatch(head):
        raise ChildRunError("expected child head must be '*' or a full commit")
    for name, value in (("timeout", timeout_seconds), ("poll interval", poll_seconds)):
        if not math.isfinite(value) or value <= 0:
            raise ChildRunError(f"{name} must be finite and positive")
    deadline = clock() + timeout_seconds
    identity = None
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            raise ChildRunError(f"child {run_id} did not complete successfully within {timeout_seconds:g}s")
        run = fetch(min(30.0, remaining))
        observed = check_identity(run, repo=repo, run_id=run_id, title=title, head=head)
        if identity is None:
            identity = observed
        elif observed != identity:
            raise ChildRunError("GitHub child head or run attempt changed while waiting")
        if clock() >= deadline:
            raise ChildRunError(f"child {run_id} did not complete successfully within {timeout_seconds:g}s")
        status, conclusion = run.get("status"), run.get("conclusion")
        if status == "completed":
            if conclusion != "success":
                raise ChildRunError(f"child {run_id} attempt {observed[1]} completed with {conclusion!r}")
            report(f"Child {run_id} attempt {observed[1]} completed successfully.")
            return run
        if status not in ACTIVE_STATUSES or conclusion is not None:
            raise ChildRunError(f"child {run_id} has invalid nonterminal state {status!r}/{conclusion!r}")
        remaining = deadline - clock()
        report(f"Child {run_id} attempt {observed[1]} is {status}; waiting up to {remaining:.0f}s.")
        sleep(min(poll_seconds, max(0, remaining)))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--title", required=True)
    parser.add_argument("--head", default="*")
    parser.add_argument("--timeout-seconds", type=float, default=300)
    parser.add_argument("--poll-seconds", type=float, default=5)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    def fetch(timeout):
        response = subprocess.run(
            ["gh", "api", f"repos/{args.repo}/actions/runs/{args.run_id}"],
            check=True, capture_output=True, text=True, timeout=timeout,
        )
        return json.loads(response.stdout)

    try:
        run = wait_for_success(
            fetch=fetch, repo=args.repo, run_id=args.run_id, title=args.title,
            head=args.head, timeout_seconds=args.timeout_seconds, poll_seconds=args.poll_seconds,
        )
        args.output.write_text(json.dumps(run) + "\n", encoding="utf-8")
    except (ChildRunError, OSError, json.JSONDecodeError,
            subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
