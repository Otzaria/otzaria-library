import subprocess
from pathlib import Path
import tempfile
import unittest
import os
import json
import time
import saga_reconcile_state as observation_state


SCRIPT = Path(__file__).with_name("reconcile_sagas.sh")
RULE_SCRIPT = Path(__file__).with_name("select_earliest_successful_child.sh")
RETIRED = Path(__file__).with_name("retired_sagas.txt")
WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "reconcile-sagas.yml"
SAGA_CONTINUE = Path(__file__).resolve().parents[1] / "workflows" / "saga-continue.yml"

# Annotations that belong to the reconciler itself rather than to one saga.
SAGA_LESS_ANNOTATIONS = (
    "must be a full commit SHA",
    "must be a positive integer",
    "must be an RFC3339 UTC instant",
    "invalid retired saga id",
    "cannot list saga roots",
    "saga reconciliation failure(s)",
)


# `core.autocrlf` checks the shell scripts out with CRLF on a Windows clone, and
# bash cannot execute those.  Only the cases that run a script from disk are
# affected; every other case reads the reconciler as text.
def crlf_checkout(name):
    return b"\r\n" in SCRIPT.with_name(name).read_bytes()


NEEDS_LF = unittest.skipIf(
    crlf_checkout("find_exact_workflow_run.sh"), "lookup script is checked out with CRLF"
)
NEEDS_LF_RULE = unittest.skipIf(
    crlf_checkout(RULE_SCRIPT.name), "canonical-child rule is checked out with CRLF"
)

# The 10 s retry loop is asserted on the source, not waited for in a self-test.
SETTINGS = (
    "export SAGA_SINCE=2026-08-01T00:00:00Z\n"
    "export SAGA_FIND_CHILD_ATTEMPTS=1\n"
    "export SAGA_RELAUNCH_CUTOFF=2026-09-18T00:00:00Z\n"
)


def run_bash(script, cwd=None):
    """Run a bash script piped through stdin.  A `bash -c` argument is rewritten by
    the shell's own command-line parsing on a Windows checkout, and text-mode pipes
    rewrite every newline there; binary stdin survives both."""
    result = subprocess.run(
        ["bash", "/dev/stdin"],
        input=script.encode("utf-8"),
        capture_output=True,
        cwd=cwd,
    )
    result.stdout = result.stdout.decode("utf-8", "replace")
    result.stderr = result.stderr.decode("utf-8", "replace")
    return result


def run_functions(stub, snippet):
    """Run snippet against the reconciler's own functions with `gh` stubbed out.
    $0 is the pipe, so HERE is restored to the scripts directory this runs in."""
    prelude = SCRIPT.read_text(encoding="utf-8").split("for saga_run in $RUNS; do", 1)[0]
    return run_bash(
        SETTINGS + stub + prelude + '\nHERE="$PWD"\nset +e\n' + snippet,
        cwd=str(SCRIPT.parent),
    )


# The two databaseIds of the 2026-09-02 duplicate incident.  The newer run also
# carries the newer id, as GitHub always assigns them in creation order.
OLDER = "33551831316\\t2026-09-01T19:50:24Z"
NEWER = "33625936953\\t2026-09-02T11:41:43Z"


def duplicate_stub(*rows):
    """`gh` answering the duplicate listing with these exact-title TSV rows."""
    listing = "".join(row + "\\n" for row in rows)
    return (
        "gh() {\n"
        "  case \"$*\" in\n"
        "    *sync-manual-links.yml/runs*) printf '' ;;\n"
        f"    *update-library.yml/runs*) printf '{listing}' ;;\n"
        "    *) return 99 ;;\n"
        "  esac\n"
        "}\n"
    )


NEEDS_LF_MAIN = unittest.skipIf(
    crlf_checkout(SCRIPT.name), "reconciler is checked out with CRLF"
)


def continuation_stub(row, created):
    """`gh` answering the continuation lookup the way the API does: it honours the
    narrowing the reconciler asks for.  A stub that returns the row whatever the
    query says turns every case below into a tautology -- it would pass against
    the checkout-SHA narrowing this change removed."""
    return (
        "ROW='" + row + "'\n"
        "ROW_CREATED='" + created + "'\n"
        "gh() {\n"
        "  case \"$*\" in\n"
        "    *sync-manual-links.yml/runs*) printf '' ;;\n"
        "    *saga-continue.yml/runs*)\n"
        # Delivered at an earlier control-plane commit: a checkout-narrowed
        # lookup matches nothing, which is exactly the bug being fixed.
        "      case \"$*\" in *head_sha*) return 0 ;; esac\n"
        "      case \"$*\" in *created_at*)\n"
        "        [ -n \"${SINCE:-}\" ] || { echo 'stub: lookup passed no SINCE' >&2; return 1; }\n"
        "        [ \"$ROW_CREATED\" '>' \"$SINCE\" ] || [ \"$ROW_CREATED\" = \"$SINCE\" ] || return 0 ;;\n"
        "      esac\n"
        "      printf '%b\\n' \"$ROW\" ;;\n"
        "    *'workflow run saga-continue.yml'*) printf 'DISPATCHED\\n' ;;\n"
        "    *'run rerun'*) printf 'RERAN\\n' ;;\n"
        "    *actions/runs/*) printf 'failure\\t1\\t%s\\n' \"$ROW_CREATED\" ;;\n"
        "    *) return 99 ;;\n"
        "  esac\n"
        "}\n"
    )


CYCLE_NEW = "34508533290"
CYCLE_OLD = "33279324264"
CORR = {
    CYCLE_NEW: "sefaria:" + CYCLE_NEW + ":1:2026-09-10_20-32:" + "a" * 64,
    CYCLE_OLD: "sefaria:" + CYCLE_OLD + ":1:2026-08-30_01-46:" + "b" * 64,
}


def fake_gh(listing, roots, completed, compare=None):
    """`gh` for one end-to-end tick.  `listing` is the root ids in the order the
    API hands them over, `roots` maps a root id to (attempt start, cycle), and
    `completed` is the cycles that have a successful S2 continuation.  Anything
    else is an unexpected call and fails the tick loudly."""
    out = ["#!/usr/bin/env bash", 'case "$*" in']
    out.append(
        "  *sync-manual-links.yml/runs*) printf '"
        + "".join(str(r) + "\\n" for r in listing)
        + "' ;;"
    )
    for rid, (started, cycle) in roots.items():
        out.append(
            "  *actions/runs/%s*) printf '%s\\t1\\t%s\\tsync-manual-links correlation=%s\\n' ;;"
            % (rid, (str(rid) * 40)[:40], started, CORR[cycle])
        )
    out.append('  *saga-continue.yml/runs*)')
    out.append('    case "$TITLE" in')
    for cycle in completed:
        out.append("      *%s*) printf '999\\n' ;;" % CORR[cycle])
    out.append("      *) printf '' ;;")
    out.append("    esac ;;")
    if compare is not None:
        # Only the head-first form answers: contract...head 422s on the real corpus.
        head, status = compare
        out.append("  *compare/%s...*) printf '%s\\n' ;;" % (head, status))
    out.append('  *) echo "unexpected gh call: $*" >&2; exit 99 ;;')
    out.append("esac")
    return "\n".join(out) + "\n"


class ReconcileSagasContractTest(unittest.TestCase):
    def run_tick(self, script):
        """Run the real reconciler against a `gh` on PATH."""
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            fake = bindir / "gh"
            fake.write_text(script, encoding="utf-8")
            fake.chmod(0o755)
            retired = Path(tmp) / "retired.txt"
            retired.write_text("# no tombstones\n", encoding="utf-8")
            env = dict(os.environ)
            env["PATH"] = str(bindir) + os.pathsep + env["PATH"]
            env["SAGA_SINCE"] = "2026-08-01T00:00:00Z"
            env["SAGA_RETIRED_FILE"] = str(retired)
            env["SAGA_RELAUNCH_CUTOFF"] = "2026-09-18T00:00:00Z"
            result = subprocess.run(
                ["bash", str(SCRIPT)], capture_output=True, env=env, cwd=tmp
            )
            return (
                result.returncode,
                result.stdout.decode("utf-8", "replace")
                + result.stderr.decode("utf-8", "replace"),
            )

    def resolve_duplicates(self, *rows):
        return run_functions(
            duplicate_stub(*rows),
            "SAGA_REF=$(saga_ref 33550764239); "
            "value=$(resolve_duplicate_child repo update-library.yml title); status=$?; "
            "printf 'STATUS=%s VALUE=%s\\n' \"$status\" \"$value\"",
        )

    def test_reconciler_reads_release_state_not_actions_artifacts(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('gh release download "$release_tag"', source)
        self.assertIn('release_tag="saga-state-$correlation_sha-attempt-$saga_attempt"', source)
        self.assertNotIn("/artifacts", source)
        self.assertNotIn("gh run download", source)

    def test_scheduled_scan_excludes_pre_release_contract_roots(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("SAGA_STATE_RELEASE_ROLLOUT_AT", source)
        self.assertIn('.created_at >= \\"$STATE_RELEASE_ROLLOUT_AT\\"', source)

    def test_explicit_retirement_precedes_any_recovery_action(self):
        source = SCRIPT.read_text(encoding="utf-8")
        loop = source.split("for saga_run in $RUNS; do", 1)[1]
        retirement = 'grep -Fxq "$saga_run" "$RETIRED_SAGAS_FILE"'
        metadata_lookup = 'saga_meta=$(gh api "repos/$REPO/actions/runs/$saga_run"'

        self.assertIn('RETIRED_SAGAS_FILE=${SAGA_RETIRED_FILE:-', source)
        self.assertIn(retirement, loop)
        self.assertLess(loop.index(retirement), loop.index(metadata_lookup))
        self.assertIn("retired saga=$saga_run skipped by explicit operator tombstone", loop)

    def test_superseded_root_is_tombstoned_in_the_format_the_script_reads(self):
        """The zombie root can never be closed; `grep -Fxq` needs it on its own line."""
        lines = RETIRED.read_text(encoding="utf-8").splitlines()
        ids = [line for line in lines if line.strip() and not line.startswith("#")]
        self.assertIn("33550764239", ids)
        for entry in ids:
            self.assertRegex(entry, r"^[1-9][0-9]*$")
        comments = "\n".join(line for line in lines if line.startswith("#"))
        self.assertIn("33635772841", comments)

    def test_active_seforim_row_preserves_head_sha(self):
        source = SCRIPT.read_text(encoding="utf-8")
        function = source.split("find_seforim_child() {", 1)[1].split(
            "\ndispatch_continuation() {", 1
        )[0]
        self.assertIn('(.conclusion//"-")', function)
        self.assertNotIn('(.conclusion//"")', function)

        result = run_bash(
            "IFS=$'\\t' read -r id status conclusion head <<'ROW'\n"
            "30328903115\tin_progress\t-\tb64f8583cc910dc5cd7b5f846fed153c39626751\n"
            "ROW\n"
            "printf '%s\\n' \"$id|$status|$conclusion|$head\"\n"
        )
        self.assertEqual(
            result.stdout.strip(),
            (
                "30328903115|in_progress|-|"
                "b64f8583cc910dc5cd7b5f846fed153c39626751"
            ),
        )

    def test_terminal_failed_seforim_child_is_returned_not_reported_missing(self):
        """A failed exact child must reach the bounded retry path exactly once."""
        stub = (
            "gh() {\n"
            "  case \"$*\" in\n"
            "    *sync-manual-links.yml/runs*) printf '' ;;\n"
            "    *manual-generate-release.yml/runs*) "
            "printf '42\\tcompleted\\tfailure\\tpayload\\n' ;;\n"
            "    *compare*) printf 'identical\\n' ;;\n"
            "    *) return 99 ;;\n"
            "  esac\n"
            "}\n"
        )
        result = run_functions(
            stub,
            "value=$(find_seforim_child title payload); status=$?; "
            "printf '%s|%s\\n' \"$status\" \"$value\"",
        )
        self.assertEqual(result.stdout.strip(), "0|42", result.stderr)

    def test_missing_child_lookup_keeps_a_retry_budget(self):
        """One incomplete listing must never be read as a missing child."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("FIND_CHILD_ATTEMPTS=${SAGA_FIND_CHILD_ATTEMPTS:-6}", source)
        body = source.split("find_child() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('FIND_RUN_ATTEMPTS="$FIND_CHILD_ATTEMPTS"', body)
        self.assertNotIn("FIND_RUN_ATTEMPTS=1", body)

    @NEEDS_LF
    def test_redispatch_needs_the_miss_confirmed_by_a_second_listing(self):
        stub = (
            "gh() {\n"
            "  case \"$*\" in\n"
            "    *sync-manual-links.yml/runs*) printf '' ;;\n"
            "    *update-library.yml/runs*event=workflow_dispatch*) printf '' ;;\n"
            "    *update-library.yml/runs*) printf '33551831316\\n' ;;\n"
            "    *) printf 'DISPATCHED\\n' ;;\n"
            "  esac\n"
            "}\n"
            "export -f gh\n"
        )
        result = run_functions(
            stub,
            "SAGA_REF=$(saga_ref 33550764239); "
            "value=$(ensure_otzaria_child title expected corr 33550764239 1); status=$?; "
            "printf 'STATUS=%s VALUE=%s\\n' \"$status\" \"$value\"",
        )
        self.assertIn("STATUS=0 VALUE=33551831316", result.stdout, result.stderr)
        self.assertNotIn("DISPATCHED", result.stdout + result.stderr)

    @NEEDS_LF
    def test_a_twice_confirmed_miss_dispatches_one_child(self):
        stub = (
            "gh() {\n"
            "  case \"$*\" in\n"
            "    *sync-manual-links.yml/runs*) printf '' ;;\n"
            "    *update-library.yml/runs*) printf '' ;;\n"
            "    *) printf 'DISPATCHED\\n' ;;\n"
            "  esac\n"
            "}\n"
            "export -f gh\n"
        )
        result = run_functions(
            stub,
            "SAGA_REF=$(saga_ref 33550764239); "
            "value=$(ensure_otzaria_child title expected corr 33550764239 1); status=$?; "
            "printf 'STATUS=%s VALUE=%s\\n' \"$status\" \"$value\"",
        )
        self.assertIn("STATUS=0 VALUE=\n", result.stdout, result.stderr)
        self.assertEqual(result.stderr.count("DISPATCHED"), 1, result.stderr)
        self.assertIn(
            "redispatched missing Otzaria child for saga=33550764239 "
            "(https://github.com/Otzaria/otzaria-library/actions/runs/33550764239)",
            result.stderr,
        )

    @NEEDS_LF_RULE
    def test_duplicate_exact_children_resolve_to_the_earliest_success(self):
        """Nothing can merge two children back into one, and failing every tick
        only hides the sagas that do need an operator."""
        result = self.resolve_duplicates(
            f"{NEWER}\\tcompleted\\tsuccess", f"{OLDER}\\tcompleted\\tsuccess"
        )
        self.assertIn("STATUS=0 VALUE=33551831316\n", result.stdout, result.stderr)
        warnings = [line for line in result.stderr.splitlines() if "::warning::" in line]
        self.assertEqual(len(warnings), 1, result.stderr)
        self.assertIn("saga=33550764239", warnings[0])
        self.assertIn("33551831316,33625936953", warnings[0])
        self.assertIn("canonical child 33551831316", warnings[0])

    @NEEDS_LF_RULE
    def test_a_terminal_success_outranks_an_older_active_duplicate(self):
        """Adoption follows the success even when it is not the earliest run:
        that is the one child S2 can validate a signed result for."""
        result = self.resolve_duplicates(
            f"{NEWER}\\tcompleted\\tsuccess", f"{OLDER}\\tin_progress\\t-"
        )
        self.assertIn("STATUS=0 VALUE=33625936953\n", result.stdout, result.stderr)

    @NEEDS_LF_RULE
    def test_a_terminal_success_outranks_an_older_failed_duplicate(self):
        result = self.resolve_duplicates(
            f"{NEWER}\\tcompleted\\tsuccess", f"{OLDER}\\tcompleted\\tfailure"
        )
        self.assertIn("STATUS=0 VALUE=33625936953\n", result.stdout, result.stderr)

    @NEEDS_LF_RULE
    def test_the_single_active_duplicate_is_adopted_over_an_older_failure(self):
        """The 2026-09-02 shape.  Adopting the older failure sends it to the
        bounded rerun beside a run that is still live, and a second success is
        exactly what no later tick can undo."""
        result = self.resolve_duplicates(
            f"{NEWER}\\tin_progress\\t-", f"{OLDER}\\tcompleted\\tfailure"
        )
        self.assertIn("STATUS=0 VALUE=33625936953\n", result.stdout, result.stderr)

    @NEEDS_LF_RULE
    def test_several_active_duplicates_are_waited_on_not_failed(self):
        """2026-12-05: two live builds of one identity kept every tick red until
        they finished, though an active child is only ever waited on.  The newest
        is adopted and named; the first success wins on a later tick."""
        result = self.resolve_duplicates(
            f"{NEWER}\\tin_progress\\t-", f"{OLDER}\\tqueued\\t-"
        )
        self.assertIn("STATUS=0 VALUE=33625936953\n", result.stdout, result.stderr)
        self.assertIn(
            "::warning::saga=33550764239 "
            "(https://github.com/Otzaria/otzaria-library/actions/runs/33550764239): "
            "duplicate exact children 33551831316,33625936953",
            result.stderr,
        )
        self.assertNotIn("::error::", result.stderr)

    @NEEDS_LF_RULE
    def test_wholly_failed_duplicates_resolve_to_the_newest_database_id(self):
        """The bounded rerun has to act on the current control head, never
        replay the older failure at its older head."""
        result = self.resolve_duplicates(
            f"{NEWER}\\tcompleted\\tfailure", f"{OLDER}\\tcompleted\\tfailure"
        )
        self.assertIn("STATUS=0 VALUE=33625936953\n", result.stdout, result.stderr)

    def test_the_duplicate_listing_is_narrowed_by_the_lookup_script_event(self):
        """A helper that reports several children while the resolver sees one
        would split the two halves of a single decision."""
        body = SCRIPT.read_text(encoding="utf-8").split(
            "resolve_duplicate_child() {", 1
        )[1].split("\n}\n", 1)[0]
        self.assertIn("-f event=workflow_dispatch -f per_page=100", body)
        finder = SCRIPT.with_name("find_exact_workflow_run.sh").read_text(encoding="utf-8")
        self.assertIn('run_event="${FIND_RUN_EVENT:-workflow_dispatch}"', finder)

    def test_one_canonical_child_rule_is_shared_with_saga_continue_s2(self):
        """A reconciler that adopts a duplicate child while S2 refuses every set
        larger than one wedges the saga forever, so exactly one file may hold
        the selection rule and both callers must feed it the same rows."""
        rule = "awk -F'\\t' '$3==\"completed\" && $4==\"success\" && !found++ {print $1}'"
        rows_jq = (
            "select(.display_title==env.TITLE) | "
            "[(.id|tostring),.created_at,.status,(.conclusion//\"-\")] | @tsv"
        )
        helper = RULE_SCRIPT.read_text(encoding="utf-8")
        reconciler = SCRIPT.read_text(encoding="utf-8")
        continuation = SAGA_CONTINUE.read_text(encoding="utf-8")
        self.assertEqual(helper.count(rule), 1, helper)
        self.assertNotIn(rule, reconciler)
        self.assertNotIn(rule, continuation)
        self.assertIn('bash "$HERE/select_earliest_successful_child.sh"', reconciler)
        self.assertIn(
            "bash .github/scripts/select_earliest_successful_child.sh", continuation
        )
        resolver = reconciler.split("resolve_duplicate_child() {", 1)[1].split("\n}\n", 1)[0]
        s2 = continuation.split(
            "- name: Re-download authoritative Otzaria result for S2", 1
        )[1].split("\n      - name: ", 1)[0]
        for caller in (resolver, s2):
            self.assertIn(rows_jq, caller)
            self.assertIn("-f event=workflow_dispatch -f per_page=100", caller)

    def test_exhausted_recovery_budget_is_reported_as_a_failure(self):
        """A watchdog that stays green over a saga nobody is recovering is useless."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("MAX_RERUN_ATTEMPTS=${SAGA_MAX_RERUN_ATTEMPTS:-2}", source)
        # Every stuck child is announced through one helper, red on its first tick.
        helper = source.split("report_stuck() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('echo "::error::$SAGA_REF: $message; awaiting operator recovery$hint"', helper)
        self.assertIn("return 1", helper)
        rerun = source.split("rerun_inspected_child() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('report_stuck "$label $rid exhausted the bounded', rerun)
        self.assertIn('report_stuck "continuation $rid exhausted', source)
        self.assertNotIn('echo "::warning::$label $rid exhausted', source)
        self.assertNotIn('echo "::warning::continuation $rid exhausted', source)

        stub = (
            "gh() {\n"
            "  case \"$*\" in\n"
            "    *sync-manual-links.yml/runs*) printf '' ;;\n"
            "    *actions/runs/33282121922*) printf 'failure\\t2\\t2026-09-17T10:00:00Z\\t-\\n' ;;\n"
            "    *) printf 'RERAN\\n' ;;\n"
            "  esac\n"
            "}\n"
        )
        result = run_functions(
            stub,
            "SAGA_REF=$(saga_ref 33281342283); "
            "rerun_failed_child Otzaria/SeforimLibrary 33282121922 'Seforim child'; "
            "printf 'STATUS=%s\\n' \"$?\"",
        )
        self.assertIn("STATUS=1", result.stdout, result.stderr)
        self.assertNotIn("RERAN", result.stdout + result.stderr)
        self.assertIn(
            "::error::saga=33281342283 "
            "(https://github.com/Otzaria/otzaria-library/actions/runs/33281342283): "
            "Seforim child 33282121922 exhausted the bounded 2-attempt recovery budget",
            result.stdout,
        )

    def exhausted_child(self, concluded):
        stub = (
            "gh() {\n"
            "  case \"$*\" in\n"
            "    *sync-manual-links.yml/runs*) printf '' ;;\n"
            "    *actions/runs/35284011355*) printf 'failure\\t2\\t" + concluded + "\\t-\\n' ;;\n"
            "    *) printf 'RERAN\\n' ;;\n"
            "  esac\n"
            "}\n"
        )
        return run_functions(
            stub,
            "SAGA_REF=$(saga_ref 35282394990); "
            "rerun_failed_child Otzaria/SeforimLibrary 35284011355 'Seforim child'; "
            "printf 'STATUS=%s QUIETED=%s\\n' \"$?\" \"$QUIETED\"",
        )

    def test_an_old_unobserved_failure_still_alerts(self):
        result = self.exhausted_child("2026-09-17T23:50:21Z")
        out = result.stdout + result.stderr
        self.assertIn("STATUS=1 QUIETED=0", result.stdout, out)
        self.assertIn("::error::saga=35282394990", out)
        self.assertNotIn("RERAN", out)

    def test_a_recent_unobserved_failure_still_alerts(self):
        """The first ticks after the budget runs out are the announcement."""
        result = self.exhausted_child("2026-09-18T06:00:00Z")
        out = result.stdout + result.stderr
        self.assertIn("STATUS=1 QUIETED=0", result.stdout, result.stderr)
        self.assertIn("::error::saga=35282394990", result.stdout)
        self.assertNotIn("RERAN", out)

    def test_an_unreadable_conclusion_time_alerts(self):
        """Quiet must be proven; a missing or malformed instant is fresh."""
        for concluded in ("", "yesterday", "2026-09-17 23:50:21"):
            with self.subTest(concluded=concluded):
                result = self.exhausted_child(concluded)
                self.assertIn("STATUS=1 QUIETED=0", result.stdout, result.stderr)
                self.assertIn("::error::saga=35282394990", result.stdout)

    def test_an_exhausted_continuation_goes_quiet_as_reported_not_failed(self):
        """Only an actually announced state may be quieted on the next observation."""
        result = run_functions(
            continuation_stub(
                "77\\tcompleted\\tfailure\\t2\\t2026-09-17T23:50:21Z",
                "2026-09-17T23:40:00Z",
            ),
            "SAGA_ATTEMPT_STARTED_AT=2026-09-17T23:30:00Z; "
            "SAGA_REF=$(saga_ref 35282394990); "
            "ensure_continuation seforim-published corr 35282394990 1 99; "
            "ensure_continuation seforim-published corr 35282394990 1 99; "
            "printf 'STATUS=%s QUIETED=%s\\n' \"$?\" \"$QUIETED\"",
        )
        out = result.stdout + result.stderr
        self.assertIn("STATUS=2 QUIETED=1", result.stdout, result.stderr)
        self.assertIn("::warning::saga=35282394990", result.stdout)
        self.assertEqual(out.count("::error::"), 1, out)
        self.assertNotIn("RERAN", out)
        self.assertNotIn("DISPATCHED", out)

    def test_alerts_do_not_infer_observation_from_a_previous_tick(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("PREVIOUS_TICK", source)
        self.assertNotIn("past_alert_window", source)
        self.assertIn("observation seen-alert", source)
        self.assertIn("observation record-alert", source)

    def test_a_continuation_is_identified_by_correlation_and_root_attempt(self):
        """Narrowing by the reconciler's own checkout cut on an axis with no
        relation to the saga: it hid every continuation delivered before the last
        push to main, so a stage that had already succeeded read as absent."""
        source = SCRIPT.read_text(encoding="utf-8")
        body = source.split("ensure_continuation() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn(
            "select(.display_title==env.TITLE and .created_at>=env.SINCE)", body
        )
        self.assertNotIn("HEAD_SHA", body)
        self.assertNotIn("head_sha", body)
        # Nothing may reintroduce the narrowing: its only consumer is gone.
        self.assertNotIn("CONTROL_HEAD", source)
        # The cut instant is fail-closed; an unparsable one would silently widen
        # the lookup back to every attempt the saga ever had.
        loop = source.split("for saga_run in $RUNS; do", 1)[1]
        self.assertIn("invalid start instant for its current attempt", loop)

    def test_a_succeeded_continuation_is_never_delivered_again(self):
        """The 2026-08-14T06:03Z shape: an S1 callback that had arrived normally
        at 01:31Z, inside the same root attempt, was dispatched again at 06:03Z
        only because main had moved in between."""
        result = run_functions(
            continuation_stub("77\\tcompleted\\tsuccess\\t1", "2026-08-14T01:31:31Z"),
            "SAGA_ATTEMPT_STARTED_AT=2026-08-14T01:10:36Z; "
            "SAGA_REF=$(saga_ref 31759784341); "
            "ensure_continuation otzaria-published corr 31759784341 1 99; "
            "printf 'STATUS=%s\\n' \"$?\"",
        )
        output = result.stdout + result.stderr
        # 2, not 0: nothing was delivered, so the caller must not log a recovery.
        self.assertIn("STATUS=2", result.stdout, result.stderr)
        self.assertNotIn("DISPATCHED", output)
        self.assertNotIn("RERAN", output)
        self.assertIn("paused for operator recovery", output)

    def test_a_continuation_from_a_superseded_attempt_is_replaced_not_rerun(self):
        """`gh run rerun` replays a run's ORIGINAL inputs.  Re-running a
        continuation left over from attempt N while the root sits at attempt N+1
        replays saga_run_attempt=N, fails the assertion saga-continue makes
        against the root, and burns the bounded budget into a permanent red tick.
        Five roots here have run at attempt>1, the newest at attempt 6."""
        result = run_functions(
            continuation_stub("77\\tcompleted\\tfailure\\t1", "2026-09-10T18:20:00Z"),
            "SAGA_ATTEMPT_STARTED_AT=2026-09-10T21:00:00Z; "
            "SAGA_REF=$(saga_ref 34513220990); "
            "ensure_continuation otzaria-published corr 34513220990 6 99; "
            "printf 'STATUS=%s\\n' \"$?\"",
        )
        output = result.stdout + result.stderr
        self.assertIn("STATUS=0", result.stdout, result.stderr)
        self.assertIn("DISPATCHED", output)
        self.assertNotIn("RERAN", output)

    def test_a_failed_continuation_of_the_current_attempt_is_still_rerun(self):
        """The cut must not cost the bounded retry its only candidate."""
        result = run_functions(
            continuation_stub("77\\tcompleted\\tfailure\\t1", "2026-09-10T21:05:00Z"),
            "SAGA_ATTEMPT_STARTED_AT=2026-09-10T21:00:00Z; "
            "SAGA_REF=$(saga_ref 34513220990); "
            "ensure_continuation otzaria-published corr 34513220990 6 99; "
            "printf 'STATUS=%s\\n' \"$?\"",
        )
        output = result.stdout + result.stderr
        self.assertIn("STATUS=0", result.stdout, result.stderr)
        self.assertIn("RERAN", output)
        self.assertNotIn("DISPATCHED", output)

    def test_a_finished_saga_is_recognised_before_its_state_is_reproved(self):
        """A finished saga has nothing left to reconcile, yet re-proving it cost a
        compare call, a release download and a contract check on every one of the
        ~8 ticks a day, over a 90-day window, for a weekly pipeline."""
        loop = SCRIPT.read_text(encoding="utf-8").split("for saga_run in $RUNS; do", 1)[1]
        corr = "corr=${saga_title#sync-manual-links correlation=}"
        completion = 'completion_title="saga-continue stage=seforim-published correlation=$corr"'
        compare = 'gh api "repos/$REPO/compare/$saga_head...$STATE_CONTRACT_COMMIT"'
        download = 'gh release download "$release_tag"'
        self.assertLess(loop.index(corr), loop.index(completion))
        self.assertLess(loop.index(completion), loop.index(compare))
        self.assertLess(loop.index(completion), loop.index(download))

    def test_a_cycle_that_a_finished_cycle_overtook_is_skipped_without_alerting(self):
        """One abandoned 2026-08-30 cycle produced 55 consecutive red ticks across
        eight days -- while later cycles shipped -- until an operator hand-wrote a
        tombstone for it."""
        source = SCRIPT.read_text(encoding="utf-8")
        loop = source.split("for saga_run in $RUNS; do", 1)[1]
        # The rule is only sound if a finished cycle is always reached first.
        self.assertIn("| sort -rn)", source)
        self.assertIn("\nSUPERSEDING_CYCLE=\n", source)
        marked = "SUPERSEDING_CYCLE=$saga_cycle"
        guard = ('if [ -n "$SUPERSEDING_CYCLE" ] && '
                 '[ "$saga_cycle" -lt "$SUPERSEDING_CYCLE" ]; then')
        self.assertIn(marked, loop)
        # The cycle's age is the export run its correlation names.  Ordering by
        # root run id instead inverts whenever an operator re-dispatches an older
        # cycle after a newer one finished, which silences the newer stuck cycle.
        self.assertIn("saga_cycle=${corr#sefaria:}", loop)
        self.assertIn('[ "$saga_cycle" -gt "$SUPERSEDING_CYCLE" ]', loop)
        self.assertLess(loop.index(marked), loop.index(guard))
        branch = loop.split(guard, 1)[1].split("\n  fi\n", 1)[0]
        self.assertIn("superseded $SAGA_REF", branch)
        self.assertIn("$SUPERSEDING_CYCLE", branch)
        # Silence is the whole point: an annotation here is the noise it removes.
        self.assertNotIn("::error::", branch)
        self.assertNotIn("::warning::", branch)
        # A stuck cycle that is still the newest one must still reach the
        # operator-action failures below.
        self.assertLess(loop.index(guard), loop.index('rerun_failed_child "$REPO" "$ot_run"'))

    @NEEDS_LF_MAIN
    def test_an_overtaken_cycle_is_skipped_end_to_end(self):
        """The source assertions above cannot see the loop carry the supersession
        across iterations, nor the sort reach the finished cycle first.  The roots
        are handed over oldest-first here on purpose."""
        code, out = self.run_tick(
            fake_gh(
                [100, 200],
                {200: ("2026-09-10T18:15:38Z", CYCLE_NEW),
                 100: ("2026-08-29T23:35:42Z", CYCLE_OLD)},
                [CYCLE_NEW],
            )
        )
        self.assertEqual(code, 0, out)
        self.assertIn("complete saga=200 correlation=sefaria:" + CYCLE_NEW, out)
        self.assertIn(
            "superseded saga=100 "
            "(https://github.com/Otzaria/otzaria-library/actions/runs/100): "
            "export cycle " + CYCLE_OLD + " is older than completed cycle "
            + CYCLE_NEW + " (saga=200); skipped",
            out,
        )
        self.assertIn(
            "1 unfinished saga(s) skipped as overtaken by a completed cycle", out
        )
        self.assertIn("saga reconciliation complete", out)
        # The silence is the contract: no annotation of any kind.
        self.assertNotIn("::error::", out)
        self.assertNotIn("::warning::", out)

    @NEEDS_LF_MAIN
    def test_an_older_cycle_redispatched_later_supersedes_nothing(self):
        """Re-dispatching a root is routine here, so an operator re-running an
        OLD cycle after a newer one finished gives the old cycle the higher root
        id.  Ordering the rule by root id would silence the newer stuck cycle --
        exactly the silent loss this watchdog exists to prevent."""
        code, out = self.run_tick(
            fake_gh(
                [300, 200],
                {300: ("2026-09-12T09:00:00Z", CYCLE_OLD),
                 200: ("2026-09-10T18:15:38Z", CYCLE_NEW)},
                [CYCLE_OLD],
            )
        )
        self.assertIn("complete saga=300 correlation=sefaria:" + CYCLE_OLD, out)
        self.assertNotIn("superseded", out)
        # Not silenced: it reached the real reconciliation path and failed there.
        self.assertIn("cannot establish its saga-state contract ancestry", out)
        self.assertEqual(code, 1, out)

    def contract_tick(self, status):
        return self.run_tick(
            fake_gh(
                [300, 200],
                {300: ("2026-09-12T09:00:00Z", CYCLE_OLD),
                 200: ("2026-09-10T18:15:38Z", CYCLE_NEW)},
                [CYCLE_OLD],
                compare=(("200" * 14)[:40], status),
            )
        )

    def test_a_head_descending_from_the_contract_passes_the_ancestry_gate(self):
        """19/11: contract...head on the corpus repo failed with HTTP 422 ("diff is
        taking too long"); head...contract is empty and reports `behind`."""
        code, out = self.contract_tick("behind")
        self.assertNotIn("cannot establish its saga-state contract ancestry", out)
        self.assertIn("cannot download its saga-state release", out)
        self.assertEqual(code, 1, out)

    def test_a_head_before_the_contract_is_a_skipped_legacy_saga(self):
        code, out = self.contract_tick("ahead")
        self.assertIn("legacy saga=200 is outside the durable saga-state lineage", out)
        self.assertNotIn("::error::", out)
        self.assertEqual(code, 0, out)

    def test_every_saga_annotation_names_its_root_run(self):
        """Diagnosis must not require reconstructing loop order from the log."""
        source = SCRIPT.read_text(encoding="utf-8")
        for line in source.splitlines():
            if "::error::" not in line and "::warning::" not in line:
                continue
            if any(known in line for known in SAGA_LESS_ANNOTATIONS):
                continue
            self.assertIn("$SAGA_REF", line)
        self.assertIn("printf 'saga=%s (https://github.com/%s/actions/runs/%s)'", source)

    def test_self_test_cannot_block_recovery_but_still_fails_the_job(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("id: selftest", workflow)
        self.assertIn("continue-on-error: true", workflow)
        self.assertIn("run: python3 .github/scripts/test_reconcile_sagas.py", workflow)
        self.assertIn("always() && steps.selftest.outcome == 'failure'", workflow)
        around = workflow.split("run: bash .github/scripts/reconcile_sagas.sh", 1)
        self.assertEqual(len(around), 2)
        self.assertIn("id: selftest", around[0])
        self.assertIn("steps.selftest.outcome", around[1])


# A `gh` that answers every API read by running the reconciler's own `--jq`
# filter over a JSON fixture, so the filters are exercised too.  Writes (rerun,
# dispatch) are only recorded on stderr; any read without a fixture fails loudly.
FIXTURE_GH = r"""
gh() {
  [ -z "${FX_CALLS:-}" ] || printf '%s\n' "$*" >> "$FX_CALLS"
  if [ "$1" = run ] && [ "$2" = view ]; then cat "${FX_LOG:-/dev/null}"; return 0; fi
  if [ "$1" = run ] && [ "$2" = rerun ]; then echo "RERAN $*" >&2; return 0; fi
  if [ "$1" = workflow ]; then echo "DISPATCHED $*" >&2; return 0; fi
  local path="" filter="." prev="" a f=""
  for a in "$@"; do
    [ "$prev" != --jq ] || filter="$a"
    case "$a" in repos/*) [ -n "$path" ] || path="$a" ;; esac
    prev="$a"
  done
  case "$path" in
    *sync-manual-links.yml/runs*) return 0 ;;
    *relink.yml/runs*) f="${FX_RELINK:-}" ;;
    *saga-continue.yml/runs*) f="${FX_S1:-}" ;;
    *manual-generate-release.yml/runs*) f="${FX_SEF:-}" ;;
    */git/ref/heads/*) f="${FX_REF:-}" ;;
    */compare/*) f="${FX_CMP:-}" ;;
    */commits/*) f="${FX_COMMIT:-}" ;;
    */attempts/*/jobs) f="${FX_JOBS:-}" ;;
    */check-runs/*) f="${FX_ANN:-}" ;;
    */actions/runs/*) f="${FX_RUN:-}" ;;
  esac
  # Like the real `gh api`: a failed read prints the error body on stdout.
  if [[ "$path" = */check-runs/* ]] && [ -n "${FX_ANN_ERROR:-}" ]; then
    printf '{"message":"%s","status":"403"}' "$FX_ANN_ERROR"
    echo "gh: $FX_ANN_ERROR (HTTP 403)" >&2
    return 1
  fi
  [ -n "$f" ] && [ -f "$f" ] || { echo "unexpected gh call: $*" >&2; return 99; }
  jq -r "$filter" "$f"
  if [[ "$path" = *relink.yml/runs* ]] && [[ " $* " = *" --paginate "* ]] && [ -n "${FX_RELINK_NEXT:-}" ]; then
    jq -r "$filter" "$FX_RELINK_NEXT"
  fi
}
"""

FAILED_HEAD = "a" * 40
CONTROL_HEAD = "b" * 40

TLS_LOG = (
    "build\tApply LINKER links (Phase-2)\t2026-12-05T21:05:13.4824993Z "
    'Get "https://release-assets.githubusercontent.com/x": net/http: TLS handshake timeout\n'
    "build\tApply LINKER links (Phase-2)\t2026-12-05T21:05:13.4890069Z "
    "##[error]Process completed with exit code 1.\n"
)
COLLISION_LOG = (
    "build\tProduce + verify patch fan\t2026-12-05T22:12:41.9800000Z Exception in thread \"main\" "
    "java.lang.IllegalStateException: Secondary UNIQUE collision detected in 'generation'\n"
    "build\tProduce + verify patch fan\t2026-12-05T22:12:41.9810991Z \tat "
    "io.github.kdroidfilter.seforimlibrary.common.patch.PatchDbProducer.produce(PatchDbProducer.kt:171)\n"
    "build\tProduce + verify patch fan\t2026-12-05T22:12:41.9819830Z "
    "##[error]anchor v41 (v41-20261126162443): producePatchAndVerify failed with exit code 1\n"
)


class SmarterRecoveryTest(unittest.TestCase):
    """The 2026-12-05 week: a transport blip, then a deterministic failure, then
    a fix that only a relaunch at a newer control head could deliver."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = {"SAGA_RECONCILE_STATE_FILE": str(Path(self.tmp.name) / "observations.json")}

    def fixture(self, name, content):
        path = Path(self.tmp.name) / name
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        self.env["FX_" + name.upper()] = str(path)
        return str(path)

    def run_snippet(self, snippet):
        exports = "".join(f"export {k}='{v}'\n" for k, v in self.env.items())
        result = run_functions(exports + FIXTURE_GH, "SAGA_REF=$(saga_ref 47197456927)\n" + snippet)
        return result, result.stdout + result.stderr

    # classify_failure -------------------------------------------------------

    def classify(self, log, jobs=None, annotations=None):
        self.fixture("log", log)
        self.fixture("jobs", {"jobs": jobs or []})
        self.fixture("ann", annotations or [])
        result, _ = self.run_snippet("classify_failure Otzaria/SeforimLibrary 47563770338 1\n")
        return result.stdout

    def test_a_transport_fault_before_the_error_is_transient(self):
        out = self.classify(TLS_LOG)
        self.assertTrue(out.startswith("transient\t"), out)
        self.assertIn("TLS handshake timeout", out)
        self.assertNotIn("2026-12-05T21:05", out)

    def test_an_exception_before_the_error_is_deterministic(self):
        out = self.classify(COLLISION_LOG)
        self.assertTrue(out.startswith("deterministic\t"), out)
        self.assertIn("Secondary UNIQUE collision", out)

    def test_no_log_is_unknown_never_deterministic(self):
        self.assertEqual(self.classify(""), "unknown\t\n")

    def test_unrecognised_errors_keep_the_fallback_retry(self):
        out = self.classify("##[error]Process completed with exit code 1.\n")
        self.assertEqual(out, "unknown\t\n")

    def test_curl_and_python_transport_errors_are_transient(self):
        for error in (
            "curl: (28) Operation timed out after 300000 milliseconds",
            "curl: (6) Could not resolve host: github.com",
            "curl: (22) The requested URL returned error: 503",
            "TimeoutError: timed out",
        ):
            with self.subTest(error=error):
                Path(self.env["SAGA_RECONCILE_STATE_FILE"]).unlink(missing_ok=True)
                out = self.classify(error + "\n##[error]Process completed with exit code 1.\n")
                self.assertTrue(out.startswith("transient\t"), out)

    def test_http_client_errors_are_not_blindly_treated_as_transient(self):
        out = self.classify("curl: (22) The requested URL returned error: 404\n"
                            "##[error]Process completed with exit code 22.\n")
        self.assertEqual(out, "unknown\t\n")

    def test_positive_determinism_wins_over_an_incidental_transport_message(self):
        out = self.classify(TLS_LOG + COLLISION_LOG)
        self.assertTrue(out.startswith("deterministic\t"), out)

    def test_a_known_failure_is_read_once_across_separate_ticks(self):
        calls = Path(self.fixture("calls", ""))
        first = self.classify(COLLISION_LOG)
        # A second cold shell uses the saved verdict even if logs disappear.
        second = self.classify("")
        self.assertEqual(first, second)
        self.assertEqual(calls.read_text().count("run view "), 1)
        # A new attempt must be classified independently.
        result, out = self.run_snippet("classify_failure Otzaria/SeforimLibrary 47563770338 2\n")
        self.assertEqual(result.stdout, "unknown\t\n", out)
        self.assertEqual(calls.read_text().count("run view "), 2)

    def test_unknown_failures_are_not_cached(self):
        self.assertEqual(self.classify(""), "unknown\t\n")
        self.assertTrue(self.classify(TLS_LOG).startswith("transient\t"))

    def test_losing_or_corrupting_cache_repeats_the_alert(self):
        for content in ("not json", '{"schema_version":true}', '{"schema_version":1,"failures":[]}'):
            with self.subTest(content=content):
                Path(self.env["SAGA_RECONCILE_STATE_FILE"]).write_text(content)
                result, out = self.rerun(COLLISION_LOG, 1, "2026-09-17T23:00:00Z")
                self.assertIn("STATUS=1 QUIETED=0", result.stdout, out)
                self.assertIn("::error::", out)

    def test_a_lost_runner_reported_only_in_annotations_is_transient(self):
        out = self.classify(
            "",
            jobs=[{"id": 145811927227, "conclusion": "failure"}],
            annotations=[{"annotation_level": "failure",
                          "message": "The runner has received a shutdown signal."}],
        )
        self.assertTrue(out.startswith("transient\t"), out)

    def test_unreadable_annotations_are_unknown_not_the_childs_own_failure(self):
        """The API's error body is not evidence about the child: a 403 on the
        annotations used to classify (and cache) the child as deterministic."""
        self.env["FX_ANN_ERROR"] = "Resource not accessible by integration"
        out = self.classify("", jobs=[{"id": 145811927227, "conclusion": "failure"}])
        self.assertEqual(out, "unknown\t\n")

    # rerun_failed_child -----------------------------------------------------

    def rerun(self, log, attempt, concluded):
        self.fixture("log", log)
        self.fixture("jobs", {"jobs": []})
        self.fixture("run", {"run_attempt": attempt, "updated_at": concluded})
        return self.run_snippet(
            "rerun_failed_child Otzaria/SeforimLibrary 47563770338 'Seforim child'\n"
            "printf 'STATUS=%s QUIETED=%s\\n' \"$?\" \"$QUIETED\"\n"
        )

    def test_a_transport_failure_reruns_the_result_producer_too(self):
        result, out = self.rerun(TLS_LOG, 1, "2026-09-18T06:00:00Z")
        self.assertIn("STATUS=0", result.stdout, out)
        self.assertIn("RERAN run rerun 47563770338 -R Otzaria/SeforimLibrary\n", out)
        self.assertNotIn("--failed", out)
        self.assertNotIn("::error::", out)

    def test_a_transport_failure_has_a_bounded_budget(self):
        result, out = self.rerun(TLS_LOG, 3, "2026-09-18T06:00:00Z")
        self.assertIn("STATUS=1", result.stdout, out)
        self.assertNotIn("RERAN", out)

    def test_a_deterministic_failure_is_never_rerun_and_announced_once(self):
        result, out = self.rerun(COLLISION_LOG, 1, "2026-09-18T06:00:00Z")
        self.assertIn("STATUS=1 QUIETED=0", result.stdout, out)
        self.assertIn("::error::saga=47197456927", out)
        self.assertIn("failed deterministically", out)
        self.assertNotIn("RERAN", out)
        # Same exact state, now recorded by the previous observation.
        result, out = self.rerun(COLLISION_LOG, 1, "2026-09-18T06:00:00Z")
        self.assertIn("STATUS=0 QUIETED=1", result.stdout, out)
        self.assertIn("::warning::saga=47197456927", out)
        self.assertNotIn("::error::", out)
        self.assertNotIn("RERAN", out)

    def test_a_new_failed_attempt_alerts_again(self):
        self.rerun(COLLISION_LOG, 1, "2026-09-17T23:00:00Z")
        result, out = self.rerun(COLLISION_LOG, 2, "2026-09-18T06:00:00Z")
        self.assertIn("STATUS=1 QUIETED=0", result.stdout, out)

    def test_fallback_reruns_the_result_producer_too(self):
        result, out = self.rerun("##[error]Something unfamiliar happened\n", 1, "2026-09-17T23:00:00Z")
        self.assertIn("STATUS=0", result.stdout, out)
        self.assertIn("RERAN run rerun 47563770338 -R Otzaria/SeforimLibrary\n", out)
        self.assertNotIn("--failed", out)

    # find_seforim_child -----------------------------------------------------

    def test_several_active_seforim_children_are_waited_on(self):
        """2026-12-05 17:55Z: two live builds turned the tick red for an hour."""
        title = "manual-generate-release correlation=c"
        self.fixture("sef", {"workflow_runs": [
            {"id": 47544238843, "display_title": title, "status": "in_progress", "head_sha": FAILED_HEAD},
            {"id": 47544226660, "display_title": title, "status": "queued", "head_sha": FAILED_HEAD},
        ]})
        self.fixture("cmp", {"status": "identical", "files": []})
        result, out = self.run_snippet(
            "value=$(find_seforim_child '" + title + "' payload); status=$?\n"
            "printf '%s|%s\\n' \"$status\" \"$value\"\n"
        )
        self.assertIn("0|47544238843", result.stdout, out)
        self.assertIn("::warning::saga=47197456927", out)
        self.assertIn("2 Seforim children are active at once", out)
        self.assertNotIn("::error::", out)

    # handle_failed_seforim_child / relaunch_seforim_child -------------------

    def children(self, *rows):
        path = self.fixture("rows", "".join("\t".join(r) + "\n" for r in rows))
        return f"SEFORIM_ROWS_FILE='{path}'\nSEFORIM_TOOL_REF=refs/heads/otzaria\n"

    def recoveries(self, *runs):
        self.fixture("relink", {"workflow_runs": [
            {"id": rid, "display_title": title, "status": status, "conclusion": conclusion}
            for rid, title, status, conclusion in runs
        ]})

    def test_a_relink_recovery_under_way_is_waited_on(self):
        rows = self.children(("47", "completed", "failure", FAILED_HEAD))
        self.recoveries(
            (903, "relink-recovery request=r parent=12:1", "in_progress", None),
            (902, "relink-recovery request=r parent=47:2", "queued", None),
        )
        result, out = self.run_snippet(
            rows + "handle_failed_seforim_child 47 77 corr 47197456927 2\n"
            "printf 'STATUS=%s\\n' \"$?\"\n"
        )
        self.assertIn("STATUS=0", result.stdout, out)
        self.assertIn("relink recovery 902 is under way", out)
        self.assertNotIn("903", out)
        self.assertNotIn("RERAN", out)
        self.assertNotIn("DISPATCHED", out)

    def test_a_failed_operator_recovery_is_announced_even_for_an_old_parent(self):
        rows = self.children(("47", "completed", "failure", FAILED_HEAD))
        self.recoveries((902, "relink-recovery request=r parent=47:1", "in_progress", None))
        _, out = self.run_snippet(rows + "handle_failed_seforim_child 47 77 corr 47197456927 1\n")
        self.assertNotIn("::error::", out)
        self.recoveries((902, "relink-recovery request=r parent=47:1", "completed", "failure"))
        self.fixture("run", {"head_sha": FAILED_HEAD, "run_attempt": 1, "updated_at": "2026-09-17T23:00:00Z"})
        self.fixture("ref", {"object": {"sha": FAILED_HEAD}})
        self.fixture("log", COLLISION_LOG)
        self.fixture("jobs", {"jobs": []})
        result, out = self.run_snippet(rows + "if handle_failed_seforim_child 47 77 corr 47197456927 1; then status=0; else status=$?; fi\n"
                                      "printf 'STATUS=%s QUIETED=%s\\n' \"$status\" \"$QUIETED\"\n")
        self.assertIn("STATUS=1 QUIETED=0", result.stdout, out)
        self.assertIn("::error::", out)
        self.assertNotIn("RERAN", out)

    def test_a_failed_recovery_after_a_previous_parent_alert_alerts_again(self):
        rows = self.children(("47", "completed", "failure", FAILED_HEAD))
        self.fixture("run", {"head_sha": FAILED_HEAD, "run_attempt": 1, "updated_at": "2026-09-17T23:00:00Z"})
        self.fixture("ref", {"object": {"sha": FAILED_HEAD}})
        self.fixture("log", COLLISION_LOG)
        self.fixture("jobs", {"jobs": []})
        self.recoveries()
        command = rows + "if handle_failed_seforim_child 47 77 corr 47197456927 1; then status=0; else status=$?; fi\n" \
                  "printf 'STATUS=%s\\n' \"$status\"\n"
        first, out = self.run_snippet(command)
        self.assertIn("STATUS=1", first.stdout, out)
        second, out = self.run_snippet(command)
        self.assertIn("STATUS=0", second.stdout, out)
        self.recoveries((902, "relink-recovery request=r parent=47:1", "in_progress", None))
        self.run_snippet(command)
        self.recoveries((902, "relink-recovery request=r parent=47:1", "completed", "failure"))
        third, out = self.run_snippet(command)
        self.assertIn("STATUS=1", third.stdout, out)

    def test_a_broken_recovery_listing_never_means_no_recovery(self):
        rows = self.children(("47", "completed", "failure", FAILED_HEAD))
        self.env["FX_RELINK"] = str(Path(self.tmp.name) / "unreadable")
        result, out = self.run_snippet(rows + "handle_failed_seforim_child 47 77 corr 47197456927 1\n"
                                      "printf 'STATUS=%s\\n' \"$?\"\n")
        self.assertIn("STATUS=1", result.stdout, out)
        self.assertNotIn("RERAN", out)
        self.assertNotIn("DISPATCHED", out)

    def test_recovery_discovery_reads_later_pages_and_sorts_by_run_id(self):
        self.recoveries((10, "relink-recovery request=r parent=47:1", "completed", "success"))
        self.fixture("relink_next", {"workflow_runs": [
            {"id": 20, "display_title": "relink-recovery request=r parent=47:1", "status": "in_progress", "conclusion": None}]})
        result, out = self.run_snippet("relink_recoveries 47\n")
        self.assertEqual(result.stdout, "20\tin_progress\t-\t1\n10\tcompleted\tsuccess\t1\n", out)

    def relaunch(self, committed="2026-09-17T12:00:00Z", files=(".github/workflows/m.yml", "README.md"),
                 s1_created="2026-09-16T00:00:00Z", extra_row=None):
        rows = [("47", "completed", "failure", FAILED_HEAD), ("46", "completed", "failure", FAILED_HEAD)]
        if extra_row:
            rows.append(extra_row)
        setup = self.children(*rows)
        self.fixture("run", {"head_sha": FAILED_HEAD, "updated_at": "2026-09-17T10:00:00Z"})
        self.fixture("ref", {"object": {"sha": CONTROL_HEAD}})
        self.fixture("cmp", {"status": "ahead", "files": [{"filename": f} for f in files]})
        self.fixture("commit", {"commit": {"committer": {"date": committed}}})
        self.fixture("s1", {"workflow_runs": [{
            "id": 5, "display_title": "saga-continue stage=otzaria-published correlation=corr",
            "created_at": s1_created, "updated_at": s1_created, "status": "completed", "conclusion": "success", "run_attempt": 1}]})
        self.recoveries(
            (904, "relink-recovery request=r parent=12:1", "completed", "success"),
            (902, "relink-recovery request=r parent=47:2", "completed", "success"),
            (901, "relink-recovery request=r parent=46:1", "completed", "success"),
            (900, "relink request=r parent=47:1", "completed", "success"),
        )
        return self.run_snippet(
            setup + "relaunch_seforim_child 47 77 corr 47197456927 2\n"
            "printf 'STATUS=%s\\n' \"$?\"\n"
        )

    def test_a_control_plane_fix_relaunches_through_s1_with_the_recovery(self):
        result, out = self.relaunch()
        self.assertIn("STATUS=0", result.stdout, out)
        dispatched = [l for l in out.splitlines() if l.startswith("DISPATCHED")]
        self.assertEqual(len(dispatched), 1, out)
        self.assertIn("saga-continue.yml", dispatched[0])
        self.assertIn("-f stage=otzaria-published", dispatched[0])
        self.assertIn("-f child_run_id=77", dispatched[0])
        self.assertTrue(dispatched[0].endswith("-f relink_recovery_run_id=902"), dispatched[0])
        self.assertIn("relaunched the Seforim build", out)

    def test_a_relaunch_waits_out_the_grace(self):
        result, out = self.relaunch(committed="2026-09-18T01:00:00Z")
        self.assertIn("STATUS=0", result.stdout, out)
        self.assertIn("inside the relaunch grace", out)
        self.assertNotIn("DISPATCHED", out)

    def test_a_change_outside_the_control_plane_is_not_relaunched(self):
        result, out = self.relaunch(files=("generator/src/Main.kt",))
        self.assertIn("STATUS=3", result.stdout, out)
        self.assertNotIn("DISPATCHED", out)

    def test_one_relaunch_per_failure(self):
        result, out = self.relaunch(s1_created="2026-09-17T11:00:00Z")
        self.assertIn("STATUS=0", result.stdout, out)
        self.assertIn("already requested (5)", out)
        self.assertNotIn("DISPATCHED", out)

    def test_relaunch_ignores_continuations_from_a_superseded_root_attempt(self):
        self.relaunch(s1_created="2026-09-17T11:00:00Z")
        rows = self.children(("47", "completed", "failure", FAILED_HEAD))
        result, out = self.run_snippet(rows + "SAGA_ATTEMPT_STARTED_AT=2026-09-17T12:00:00Z\n"
                                      "relaunch_seforim_child 47 77 corr 47197456927 3\n")
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("DISPATCHED", out)
        self.assertIn("-f saga_run_attempt=3", out)

    def test_a_failed_relaunch_delivery_has_a_bounded_retry(self):
        self.relaunch()
        rows = self.children(("47", "completed", "failure", FAILED_HEAD))
        for attempt, expected in ((1, 0), (2, 1)):
            self.fixture("s1", {"workflow_runs": [{
                "id": 5, "display_title": "saga-continue stage=otzaria-published correlation=corr",
                "created_at": "2026-09-17T11:00:00Z", "updated_at": "2026-09-17T11:10:00Z",
                "status": "completed", "conclusion": "failure", "run_attempt": attempt}]})
            result, out = self.run_snippet(rows + "relaunch_seforim_child 47 77 corr 47197456927 2\n"
                                          "printf 'STATUS=%s\\n' \"$?\"\n")
            self.assertIn(f"STATUS={expected}", result.stdout, out)
            self.assertEqual("RERAN run rerun 5" in out, attempt == 1, out)
            self.assertNotIn("DISPATCHED", out)

    def test_a_recovery_that_starts_before_dispatch_is_waited_on(self):
        self.relaunch()
        rows = self.children(("47", "completed", "failure", FAILED_HEAD))
        self.recoveries((902, "relink-recovery request=r parent=47:1", "in_progress", None))
        result, out = self.run_snippet(rows + "relaunch_seforim_child 47 77 corr 47197456927 2\n")
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("became active", out)
        self.assertNotIn("DISPATCHED", out)

    def test_a_child_already_at_the_control_head_is_left_to_the_rerun_policy(self):
        result, out = self.relaunch(extra_row=("48", "completed", "failure", CONTROL_HEAD))
        self.assertIn("STATUS=3", result.stdout, out)
        self.assertNotIn("DISPATCHED", out)

    def test_failed_seforim_children_go_through_the_new_handler(self):
        loop = SCRIPT.read_text(encoding="utf-8").split("for saga_run in $RUNS; do", 1)[1]
        self.assertIn('handle_failed_seforim_child "$sef_run" "$ot_run"', loop)
        self.assertNotIn('rerun_failed_child Otzaria/SeforimLibrary "$sef_run"', loop)


    CANCEL_NOTE = [{"message": "The operation was canceled."}]
    SHUTDOWN_NOTE = [{"message": "The runner has received a shutdown signal. This can happen when the runner service is stopped, or a manually started runner is canceled."}]

    def cancelled_run(self, annotations=None, conclusion="cancelled"):
        self.fixture("run", {"conclusion": conclusion, "run_attempt": 1, "head_sha": FAILED_HEAD,
                             "updated_at": "2026-09-17T10:00:00Z"})
        self.fixture("jobs", {"jobs": [{"id": 5, "conclusion": "cancelled"}]})
        self.fixture("ann", self.CANCEL_NOTE if annotations is None else annotations)

    def test_a_cancelled_run_is_read_as_an_operators_decision(self):
        self.cancelled_run()
        result, out = self.run_snippet("child_cancelled_by_operator Otzaria/SeforimLibrary 47; printf 'RC=%s\\n' \"$?\"\n")
        self.assertIn("RC=0", result.stdout, out)

    def test_a_failed_run_is_not_a_cancel(self):
        self.cancelled_run(conclusion="failure")
        result, out = self.run_snippet("child_cancelled_by_operator Otzaria/SeforimLibrary 47; printf 'RC=%s\\n' \"$?\"\n")
        self.assertIn("RC=1", result.stdout, out)

    def test_a_runner_shut_down_under_the_job_is_not_an_operators_decision(self):
        self.cancelled_run(annotations=self.SHUTDOWN_NOTE)
        result, out = self.run_snippet("child_cancelled_by_operator Otzaria/SeforimLibrary 47; printf 'RC=%s\\n' \"$?\"\n")
        self.assertIn("RC=1", result.stdout, out)

    def test_an_unreadable_run_is_never_assumed_not_cancelled(self):
        result, out = self.run_snippet("child_cancelled_by_operator Otzaria/SeforimLibrary 47; printf 'RC=%s\\n' \"$?\"\n")
        self.assertIn("RC=2", result.stdout, out)

    def test_a_cancelled_seforim_child_is_neither_relaunched_nor_rerun(self):
        """2026-12-20: the operator stopped the build and the next tick launched it again,
        because a newer control head was waiting and a cancel looked like any failure."""
        self.cancelled_run()
        setup = self.children(("47", "completed", "cancelled", FAILED_HEAD))
        self.fixture("ref", {"object": {"sha": CONTROL_HEAD}})
        self.fixture("cmp", {"status": "ahead", "files": [{"filename": ".github/workflows/m.yml"}]})
        self.fixture("commit", {"commit": {"committer": {"date": "2026-09-17T12:00:00Z"}}})
        self.fixture("s1", {"workflow_runs": []})
        self.recoveries()
        command = setup + "handle_failed_seforim_child 47 77 corr 47197456927 2\nprintf 'STATUS=%s\\n' \"$?\"\n"
        first, out = self.run_snippet(command)
        self.assertIn("STATUS=1", first.stdout, out)
        self.assertIn("was cancelled, which is read as an operator's decision", out)
        self.assertNotIn("DISPATCHED", out)
        self.assertNotIn("RERAN", out)
        second, out = self.run_snippet(command)
        self.assertIn("STATUS=0", second.stdout, out)
        self.assertIn("::warning::", out)
        self.assertNotIn("DISPATCHED", out)
        self.assertNotIn("RERAN", out)

    def test_a_stuck_saga_is_listed_for_a_person_on_every_tick_but_a_cancel_is_not(self):
        listed = Path(self.tmp.name) / "stuck.md"
        self.env["SAGA_ALERT_FILE"] = str(listed)
        bodies = []
        for _ in range(2):  # announced, then quiet: still waiting for a person
            self.run_snippet("report_stuck 'child 7 failed' 2026-09-17T10:00:00Z '. Fix it'\n")
            bodies.append(listed.read_text(encoding="utf-8"))
            listed.unlink()
        self.assertEqual(bodies[0], bodies[1])
        self.assertIn("saga=47197456927", bodies[0])
        self.assertIn("child 7 failed. Fix it", bodies[0])
        self.run_snippet("CANCELLED_AT=2026-09-17T10:00:00Z\nreport_cancelled 'Seforim child' 7 Otzaria/SeforimLibrary\n")
        self.assertFalse(listed.exists())

    def test_a_shutdown_cancelled_child_still_goes_to_the_rerun_policy(self):
        self.cancelled_run(annotations=self.SHUTDOWN_NOTE)
        setup = self.children(("47", "completed", "cancelled", FAILED_HEAD))
        self.fixture("ref", {"object": {"sha": FAILED_HEAD}})
        self.recoveries()
        self.fixture("log", "")
        result, out = self.run_snippet(setup + "handle_failed_seforim_child 47 77 corr 47197456927 2\n")
        self.assertIn("RERAN run rerun 47 -R Otzaria/SeforimLibrary", out)
        self.assertNotIn("operator's decision", out)

    def test_a_cancelled_otzaria_child_is_not_rerun(self):
        self.cancelled_run()
        result, out = self.run_snippet("rerun_failed_child Otzaria/otzaria-library 31 'Otzaria child'\n"
                                      "printf 'STATUS=%s\\n' \"$?\"\n")
        self.assertIn("STATUS=1", result.stdout, out)
        self.assertIn("Otzaria child 31 was cancelled", out)
        self.assertIn("gh run rerun 31 -R Otzaria/otzaria-library (all jobs, without --failed)", out)
        self.assertNotIn("RERAN", out)

    def test_a_cancelled_continuation_is_not_rerun(self):
        self.cancelled_run()
        self.fixture("s1", {"workflow_runs": [{
            "id": 5, "display_title": "saga-continue stage=otzaria-published correlation=corr",
            "created_at": "2026-09-17T09:00:00Z", "updated_at": "2026-09-17T10:00:00Z",
            "status": "completed", "conclusion": "cancelled", "run_attempt": 1}]})
        result, out = self.run_snippet(
            "SAGA_ATTEMPT_STARTED_AT=2026-09-17T08:00:00Z\n"
            "ensure_continuation otzaria-published corr 47197456927 2 31\n"
            "printf 'STATUS=%s\\n' \"$?\"\n")
        self.assertIn("STATUS=1", result.stdout, out)
        self.assertIn("continuation 5 was cancelled", out)
        self.assertIn("gh run rerun 5 -R Otzaria/otzaria-library (all jobs, without --failed)", out)
        self.assertNotIn("RERAN", out)
        self.assertNotIn("DISPATCHED", out)

    def test_a_cancelled_relaunch_continuation_is_not_rerun(self):
        self.cancelled_run()
        setup = self.children(("47", "completed", "failure", FAILED_HEAD))
        self.fixture("run", {"conclusion": "cancelled", "run_attempt": 1, "head_sha": FAILED_HEAD,
                             "updated_at": "2026-09-17T10:00:00Z"})
        self.fixture("ref", {"object": {"sha": CONTROL_HEAD}})
        self.fixture("cmp", {"status": "ahead", "files": [{"filename": ".github/workflows/m.yml"}]})
        self.fixture("commit", {"commit": {"committer": {"date": "2026-09-17T12:00:00Z"}}})
        self.fixture("s1", {"workflow_runs": [{
            "id": 5, "display_title": "saga-continue stage=otzaria-published correlation=corr",
            "created_at": "2026-09-17T11:00:00Z", "updated_at": "2026-09-17T11:30:00Z",
            "status": "completed", "conclusion": "cancelled", "run_attempt": 1}]})
        self.recoveries()
        result, out = self.run_snippet(setup + "relaunch_seforim_child 47 77 corr 47197456927 2\n")
        self.assertIn("relaunch continuation 5 was cancelled", out)
        self.assertIn("gh run rerun 5 -R Otzaria/otzaria-library (all jobs, without --failed)", out)
        self.assertNotIn("RERAN", out)
        self.assertNotIn("DISPATCHED", out)

    def test_cancelled_continuation_at_its_retry_limit_still_explains_how_to_resume(self):
        self.cancelled_run()
        self.fixture("run", {"conclusion": "cancelled", "run_attempt": 2,
                             "updated_at": "2026-09-17T10:00:00Z"})
        self.fixture("s1", {"workflow_runs": [{
            "id": 5, "display_title": "saga-continue stage=seforim-published correlation=corr",
            "created_at": "2026-09-17T09:00:00Z", "updated_at": "2026-09-17T10:00:00Z",
            "status": "completed", "conclusion": "cancelled", "run_attempt": 2}]})
        command = ("SAGA_ATTEMPT_STARTED_AT=2026-09-17T08:00:00Z\n"
                   "ensure_continuation seforim-published corr 47197456927 2 31\n"
                   "printf 'STATUS=%s\\n' \"$?\"\n")
        first, out = self.run_snippet(command)
        self.assertIn("STATUS=1", first.stdout, out)
        self.assertIn("gh run rerun 5 -R Otzaria/otzaria-library", out)
        self.assertNotIn("exhausted", out)
        second, out = self.run_snippet(command)
        self.assertIn("STATUS=2", second.stdout, out)
        self.assertNotIn("RERAN", out)
        self.assertNotIn("DISPATCHED", out)

    def test_operator_can_resume_the_same_seforim_run_at_the_same_head(self):
        """A manual S1 dispatch cannot replace a cancelled child at this head.
        The offered recovery must rerun that child, then allow S2 to proceed."""
        self.cancelled_run()
        setup = self.children(("47", "completed", "cancelled", FAILED_HEAD))
        self.recoveries()
        result, out = self.run_snippet(setup + "handle_failed_seforim_child 47 77 corr 47197456927 2\n")
        self.assertIn("gh run rerun 47 -R Otzaria/SeforimLibrary (all jobs, without --failed)", out)
        self.assertNotIn("dispatch saga-continue", out)
        self.assertNotIn("RERAN", out)
        self.assertNotIn("DISPATCHED", out)

        # GitHub's state after the operator executes that full rerun successfully:
        # the databaseId and control head stay the same; only the attempt changes.
        self.fixture("sef", {"workflow_runs": [{
            "id": 47, "display_title": "manual-generate-release correlation=corr",
            "status": "completed", "conclusion": "success", "head_sha": FAILED_HEAD}]})
        self.fixture("cmp", {"status": "identical"})
        self.fixture("run", {"conclusion": "success", "run_attempt": 2,
                             "head_sha": FAILED_HEAD, "updated_at": "2026-09-17T12:00:00Z"})
        self.fixture("s1", {"workflow_runs": []})
        result, out = self.run_snippet(
            "child=$(find_seforim_child 'manual-generate-release correlation=corr' '" + FAILED_HEAD + "')\n"
            "printf 'CHILD=%s\\n' \"$child\"\n"
            "ensure_continuation seforim-published corr 47197456927 2 \"$child\"\n")
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("CHILD=47", out)
        self.assertIn("-f stage=seforim-published", out)
        self.assertIn("-f child_run_id=47", out)
        self.assertNotIn("manual-generate-release.yml -R", out)

    def test_new_operator_attempt_is_inspected_again_on_the_next_tick(self):
        self.cancelled_run()
        setup = self.children(("47", "completed", "cancelled", FAILED_HEAD))
        self.recoveries()
        _, out = self.run_snippet(setup + "handle_failed_seforim_child 47 77 corr 47197456927 2\n")
        self.assertIn("was cancelled", out)
        self.fixture("run", {"conclusion": "failure", "run_attempt": 2,
                             "head_sha": FAILED_HEAD, "updated_at": "2026-09-17T12:00:00Z"})
        self.fixture("ref", {"object": {"sha": FAILED_HEAD}})
        self.fixture("log", TLS_LOG)
        self.fixture("jobs", {"jobs": []})
        _, out = self.run_snippet(setup + "handle_failed_seforim_child 47 77 corr 47197456927 2\n")
        self.assertIn("RERAN run rerun 47 -R Otzaria/SeforimLibrary", out)
        self.assertIn("next attempt 3", out)
        self.assertNotIn("operator's decision", out)

    def test_failed_child_metadata_and_cancellation_annotations_are_read_once_per_handler(self):
        for conclusion, annotations in (("failure", []), ("cancelled", self.SHUTDOWN_NOTE)):
            with self.subTest(conclusion=conclusion):
                self.cancelled_run(conclusion=conclusion, annotations=annotations)
                setup = self.children(("47", "completed", conclusion, FAILED_HEAD))
                self.recoveries()
                self.fixture("ref", {"object": {"sha": FAILED_HEAD}})
                self.fixture("log", "")
                calls = Path(self.fixture("calls", ""))
                _, out = self.run_snippet(setup + "handle_failed_seforim_child 47 77 corr 47197456927 2\n")
                self.assertIn("RERAN run rerun 47", out)
                reads = calls.read_text().splitlines()
                self.assertEqual(sum("api repos/Otzaria/SeforimLibrary/actions/runs/47 --jq " in line
                                     for line in reads), 1, reads)
                self.assertEqual(sum("/check-runs/5/annotations" in line for line in reads),
                                 int(conclusion == "cancelled"), reads)

    def test_shutdown_detection_stops_reading_unneeded_job_annotations(self):
        self.cancelled_run(annotations=self.SHUTDOWN_NOTE)
        self.fixture("jobs", {"jobs": [{"id": 5, "conclusion": "cancelled"},
                                       {"id": 6, "conclusion": "cancelled"}]})
        calls = Path(self.fixture("calls", ""))
        result, out = self.run_snippet("child_cancelled_by_operator Otzaria/SeforimLibrary 47; printf 'RC=%s\\n' \"$?\"\n")
        self.assertIn("RC=1", result.stdout, out)
        self.assertNotIn("/check-runs/6/annotations", calls.read_text())

    def test_missing_annotations_do_not_authorize_recovery(self):
        self.cancelled_run()
        Path(self.env["FX_ANN"]).unlink()
        result, out = self.run_snippet("rerun_failed_child Otzaria/otzaria-library 31 'Otzaria child'\n")
        self.assertEqual(result.returncode, 1, out)
        self.assertIn("was cancelled", out)
        self.assertNotIn("RERAN", out)

    def test_invalid_cancelled_run_metadata_fails_closed(self):
        for attempt, updated in ((0, "2026-09-17T10:00:00Z"), (1, "")):
            with self.subTest(attempt=attempt, updated=updated):
                self.fixture("run", {"conclusion": "cancelled", "run_attempt": attempt,
                                     "updated_at": updated})
                result, out = self.run_snippet("rerun_failed_child Otzaria/otzaria-library 31 'Otzaria child'\n")
                self.assertEqual(result.returncode, 1, out)
                self.assertIn("invalid attempt/time metadata", out)
                self.assertNotIn("RERAN", out)


class ObservationStateTest(unittest.TestCase):
    def test_expired_and_future_observations_never_suppress_work(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            now = int(time.time())
            path.write_text(json.dumps({"schema_version": 1, "alerts": {
                "expired": {"at": now - observation_state.MAX_AGE - 1},
                "future": {"at": now + 1},
                "current": {"at": now},
            }, "failures": {}}))
            state = observation_state.load(path, now)
            self.assertEqual(set(state["alerts"]), {"current"})

    def test_storage_is_bounded_and_can_replace_an_existing_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested/state.json"
            now = int(time.time())
            state = {"schema_version": 1, "failures": {}, "alerts": {
                str(i): {"at": now - i} for i in range(observation_state.MAX_ENTRIES + 10)}}
            observation_state.save(path, state)
            restored = observation_state.load(path, now)
            self.assertEqual(len(restored["alerts"]), observation_state.MAX_ENTRIES)
            self.assertIn("0", restored["alerts"])
            self.assertNotIn(str(observation_state.MAX_ENTRIES + 9), restored["alerts"])
            restored["alerts"] = {}
            observation_state.save(path, restored)
            self.assertEqual(observation_state.load(path, now)["alerts"], {})
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_cache_save_runs_on_the_first_red_tick_and_is_optional(self):
        # The scheduled self-test has no third-party dependencies.
        steps = WORKFLOW.read_text().split("      - name: ")
        restore = next(s for s in steps if "uses: actions/cache/restore@" in s)
        save = next(s for s in steps if "uses: actions/cache/save@" in s)
        reconcile = next(s for s in steps if "run: bash .github/scripts/reconcile_sagas.sh" in s)
        self.assertIn("        if: always()\n", save)
        for step in (save, restore):
            self.assertIn("        continue-on-error: true\n", step)
            self.assertIn("key: saga-observations-v1-${{ github.ref }}-${{ github.run_id }}-${{ github.run_attempt }}", step)
        self.assertIn("saga-observations-v1-${{ github.ref }}-\n", restore)
        self.assertIn("SAGA_RECONCILE_STATE_FILE:", reconcile)


if __name__ == "__main__":
    unittest.main()
