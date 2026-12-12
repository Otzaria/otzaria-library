#!/usr/bin/env python3
"""Freeze local release descriptors once; poll only remote metadata (#1947 T22).

The build has finished before freeze. No step may write the assets afterwards.
Stat fingerprints are mutation guards within this job, never cache identities or
substitutes for the initial SHA-256 of the final bytes (ZIP headers are rewritten).
"""

import argparse
import json
import stat
from pathlib import Path


ASSET_NAMES = (
    "otzaria_latest.zip", "otzaria_dicta_latest.zip",
    "talmud_bavli_latest.tar.zst", "otzaria_release_provenance.json",
)


def fingerprint(path):
    value = path.lstat()
    if not stat.S_ISREG(value.st_mode):
        raise ValueError(f"release asset must be a regular file: {path}")
    return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns]


def freeze(root):
    import hashlib

    assets = []
    for name in ASSET_NAMES:
        path = root / name
        before = fingerprint(path)
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if fingerprint(path) != before:
            raise ValueError(f"release asset changed while hashing: {name}")
        assets.append({"name": name, "size": before[2], "digest": "sha256:" + digest.hexdigest(), "fingerprint": before})
    # Also catch changes between building provenance and freezing after upload.
    # Otherwise local and remote could agree on bytes that provenance never named.
    provenance = json.loads((root / ASSET_NAMES[-1]).read_text())
    recorded = [provenance["asset"], *provenance["auxiliary_assets"]]
    expected = {item["name"]: (item["size"], "sha256:" + item["sha256"]) for item in recorded}
    actual = {item["name"]: (item["size"], item["digest"]) for item in assets[:-1]}
    if len(expected) != len(recorded) or actual != expected:
        raise ValueError("local archive bytes differ from release provenance")
    check_local(root, {"schema_version": 1, "assets": assets})
    return {"schema_version": 1, "assets": assets}


def check_local(root, frozen):
    if frozen.get("schema_version") != 1 or [item["name"] for item in frozen["assets"]] != list(ASSET_NAMES):
        raise ValueError("invalid frozen release descriptors")
    for item in frozen["assets"]:
        if fingerprint(root / item["name"]) != item["fingerprint"]:
            raise ValueError(f"release asset changed after freeze: {item['name']}")


def verify_remote(root, frozen, release):
    check_local(root, frozen)
    expected = {item["name"]: (item["size"], item["digest"]) for item in frozen["assets"]}
    actual = {}
    for item in release["assets"]:
        if item["name"] in actual:
            raise ValueError(f"duplicate remote release asset: {item['name']}")
        actual[item["name"]] = (item["size"], item.get("digest"))
    if actual != expected:
        raise ValueError("draft release descriptors differ from frozen local bytes")


def recovery_candidates(pages):
    """Retain listing metadata, including assets; don't re-fetch every release.

    Read every page, including legacy custom tags carrying our provenance. A
    library-links draft with no provenance must still reach the strict gate.

    The listing pages by offset while other workflows create releases, so one
    release can appear on two pages. Keep its later (fresher) copy. Two ids
    under one tag, or one id under two tags, remain ambiguous and fail.
    """
    by_id, id_by_tag = {}, {}
    for page in pages:
        for release in page:
            if not (release["tag_name"].startswith("library-links-") or any(
                item["name"] == "otzaria_release_provenance.json" for item in release["assets"]
            )):
                continue
            identifier, tag = release["id"], release["tag_name"]
            if id_by_tag.setdefault(tag, identifier) != identifier:
                raise ValueError(f"duplicate recovery release tag in listing: {tag}")
            if identifier in by_id and by_id[identifier]["tag_name"] != tag:
                raise ValueError(f"recovery release {identifier} changed tag during listing")
            by_id[identifier] = release
    yield from by_id.values()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("freeze", "verify", "check-local", "candidates"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--descriptors", type=Path)
    parser.add_argument("--release", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "candidates":
            # Materialize first: an ambiguous tag on a later page must fail before
            # the shell consumes any candidate (no process substitution swallowing it).
            candidates = list(recovery_candidates(json.loads(args.release.read_text())))
            for release in candidates:
                print(json.dumps(release, ensure_ascii=False, separators=(",", ":")))
        elif args.command == "freeze":
            args.descriptors.write_text(json.dumps(freeze(args.root), sort_keys=True) + "\n")
        else:
            frozen = json.loads(args.descriptors.read_text())
            if args.command == "check-local":
                check_local(args.root, frozen)
            else:
                verify_remote(args.root, frozen, json.loads(args.release.read_text()))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"release asset verification failed: {exc}\n")


if __name__ == "__main__":
    main()
