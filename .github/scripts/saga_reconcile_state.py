"""Disposable reconciler observations, never authority for dispatch or success.

The workflow saves this file even after a red tick. Losing/expiring the cache
only repeats an alert or a log read; every recovery still reads live GitHub state.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

MAX_AGE = 90 * 86400
MAX_ENTRIES = 1024
KINDS = {"transient", "deterministic"}


def load(path, now):
    state = {"schema_version": 1, "failures": {}, "alerts": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if type(raw) is not dict or type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
            raise ValueError("invalid schema")
        for name in ("failures", "alerts"):
            entries = raw[name]
            if type(entries) is not dict:
                raise ValueError("invalid entries")
            for key, entry in entries.items():
                if type(entry) is not dict or type(entry.get("at")) is not int:
                    continue
                if not now - MAX_AGE <= entry["at"] <= now:
                    continue
                if name == "failures" and (
                    entry.get("kind") not in KINDS or type(entry.get("evidence")) is not str
                    or len(entry["evidence"]) > 240 or any(c in entry["evidence"] for c in "\t\r\n")
                ):
                    continue
                state[name][key] = entry
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError):
        print("reconciler observation cache unreadable; alerts and log reads will repeat", file=sys.stderr)
    return state


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    for name in ("failures", "alerts"):
        state[name] = dict(sorted(state[name].items(), key=lambda item: item[1]["at"])[-MAX_ENTRIES:])
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
            name = output.name
            json.dump(state, output, sort_keys=True, separators=(",", ":"))
            output.write("\n")
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def main():
    path, action, *args = sys.argv[1:]
    path = Path(path)
    now = int(time.time())
    state = load(path, now)
    if action in {"get-failure", "put-failure"}:
        repo, run, attempt = args[:3]
        key = f"{repo}/{run}/{attempt}"
        if action == "get-failure":
            entry = state["failures"].get(key)
            if entry:
                print(entry["kind"] + "\t" + entry["evidence"])
        else:
            kind, evidence = args[3:]
            if kind not in KINDS:
                raise ValueError("only positive classifications may be cached")
            evidence = evidence.replace("\t", " ").replace("\r", " ").replace("\n", " ")[:240]
            state["failures"][key] = {"at": now, "kind": kind, "evidence": evidence}
            save(path, state)
    elif action in {"seen-alert", "record-alert"}:
        key = hashlib.sha256(json.dumps(args, ensure_ascii=True).encode()).hexdigest()
        if action == "seen-alert":
            return 0 if key in state["alerts"] else 1
        state["alerts"][key] = {"at": now}
        save(path, state)
    else:
        raise ValueError("unknown action")
    return 0


if __name__ == "__main__":
    sys.exit(main())
