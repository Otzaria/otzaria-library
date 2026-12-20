#!/usr/bin/env python3
"""Verify S2's exact signed DB assets and every legitimate later release owner."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE / "seforim_release_validation"))
import pipeline_result_contract as contract  # noqa: E402
import validate_build_provenance as build_contract  # noqa: E402
import verify_release_asset_ownership as ownership  # noqa: E402

REPO = "Otzaria/SeforimLibrary"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def release_assets(release: dict, expected_tag: str, prerelease: bool = False) -> dict:
    """Validate one REST snapshot, including auxiliary assets, before classifying owners.

    ``prerelease`` is what the saga asked the build to publish (SEFORIM_DB_PRERELEASE):
    a DB whose schema the released application cannot read is held as a pre-release,
    and the release must be exactly that, never a draft and never the other kind.
    """
    if not isinstance(release, dict) or release.get("tag_name") != expected_tag:
        raise ownership.OwnershipError("remote release tag differs from the exact child result")
    if type(release.get("id")) is not int or release["id"] < 1:
        raise ownership.OwnershipError("remote release has no positive numeric ID")
    if (release.get("draft") is not False or release.get("prerelease") is not prerelease
            or not isinstance(release.get("published_at"), str) or not release["published_at"]):
        kind = "pre-release" if prerelease else "stable release"
        raise ownership.OwnershipError(f"remote DB release is not a published {kind}")
    assets = release.get("assets")
    if not isinstance(assets, list) or not assets:
        raise ownership.OwnershipError("remote release has no asset array")
    remote, ids = {}, set()
    for asset in assets:
        if not isinstance(asset, dict):
            raise ownership.OwnershipError("remote release asset is not an object")
        name = asset.get("name")
        if not isinstance(name, str) or name in {"", ".", ".."} or Path(name).name != name:
            raise ownership.OwnershipError("remote release asset has an invalid name")
        if name in remote:
            raise ownership.OwnershipError(f"duplicate release asset name: {name}")
        asset_id = asset.get("id")
        if type(asset_id) is not int or asset_id < 1 or asset_id in ids:
            raise ownership.OwnershipError(f"remote asset {name} has an invalid or duplicate numeric ID")
        if asset.get("state") != "uploaded":
            raise ownership.OwnershipError(f"remote asset {name} is not uploaded")
        if type(asset.get("size")) is not int or asset["size"] < 1:
            raise ownership.OwnershipError(f"remote asset {name} has no positive integer size")
        if not isinstance(asset.get("digest"), str) or not DIGEST.fullmatch(asset["digest"]):
            raise ownership.OwnershipError(f"remote asset {name} has no canonical SHA-256 digest")
        remote[name] = asset
        ids.add(asset_id)
    return remote


def verify(result: dict, release: dict, work: Path, prerelease: bool = False) -> str:
    contract.validate_seforim_result(result)
    remote = release_assets(release, result["release_tag"], prerelease)
    signed = {asset["name"]: (asset["size"], asset["sha256"]) for asset in result["assets"]}
    for name, (size, digest) in signed.items():
        ownership.expect_remote(remote, name, size, digest, "signed DB")

    # The full REST object supplies numeric asset IDs. Never re-list the release:
    # all descriptors, downloaded proofs, and owner checks use this one snapshot.
    work.mkdir(parents=True, exist_ok=True)
    provenance_bytes = ownership.fetch_asset(REPO, remote["build_provenance.json"], work)
    provenance_path = work / "build_provenance.json"
    provenance_path.write_bytes(provenance_bytes)
    provenance = build_contract.load(provenance_path)
    build_contract.validate(provenance)
    declared = {asset["name"]: (asset["size"], asset["sha256"]) for asset in provenance["assets"]}
    declared["build_provenance.json"] = (len(provenance_bytes), hashlib.sha256(provenance_bytes).hexdigest())
    if declared != signed:
        raise ownership.OwnershipError("signed DB descriptors differ from the validated build provenance")
    return ownership.verify(REPO, release, provenance, provenance_bytes, work)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--sha256", required=True, type=Path)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--prerelease", choices=("true", "false"), default="false",
                        help="the kind of release S1 asked for (SEFORIM_DB_PRERELEASE)")
    args = parser.parse_args(argv)
    try:
        result = contract.verify_sidecar(args.result, args.sha256, contract.validate_seforim_result)
        release = contract.load_json(args.release, require_canonical=False)
        summary = verify(result, release, args.work, args.prerelease == "true")
    except (contract.ContractError, ownership.OwnershipError, ValueError, OSError,
            subprocess.CalledProcessError) as error:
        print(f"::error::{error}")
        return 1
    print(f"ok: release {result['release_tag']} matches the exact child result: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
