#!/usr/bin/env python3
"""Prove every asset of a reusable DB release belongs to exactly one known owner.

The DB build owns the assets its build_provenance.json declares plus that file.
Two workflows attach to the same release afterwards, each under its own contract:
library-update-announce.yml (library-changes.md) and build-library-index.yml
(otzaria-library-index.*, the released slot, and otzaria-library-index-s<N>.*, one
candidate slot per engine index schema; each described by its own provenance).
Anything else, a missing/changed DB asset, or an index that does not describe this
exact DB fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate_build_provenance import full_db_asset_forms, full_db_asset_name, LEGACY_FULL_DB_ASSET  # noqa: E402

SHA64 = re.compile(r"[0-9a-f]{64}")
ANNOUNCE_ASSET = "library-changes.md"
# Mirrors build-library-index.yml INDEX_ARCHIVE / PROVENANCE_ASSET (library_index_slots.py names the
# slots the same way), and the source catalog published beside the indexes before otzaria_search.
INDEX_STEM = "otzaria-library-index"
INDEX_ARCHIVE = f"{INDEX_STEM}.tar.zst"
INDEX_PROVENANCE = f"{INDEX_STEM}.provenance.json"
INDEX_SOURCE_CATALOG = f"{INDEX_STEM}.source-catalog.json"
INDEX_SLOT_PROVENANCE = re.compile(rf"{re.escape(INDEX_STEM)}(-s[1-9][0-9]*)?\.provenance\.json")
INDEX_PROVENANCE_KEYS = {
    "schemaVersion", "libraryReleaseTag", "seforimDbZstSha256", "indexArchive",
    "indexArchiveSha256", "indexUncompressedBytes", "catalogueBooks", "indexSegments",
    "talmudBavliSha256", "talmudVolumesDigest", "talmudVolumes", "includesPdfBooks",
    "searchEngineVersion", "otzaria", "builtBy", "builtAt",
}
INDEX_CATALOG_KEYS = {"sourceCatalogAsset", "sourceCatalogSha256", "sourceCatalogPatchset"}
# Added since (schemaVersion stays 1): the engine's index, the channel, the application's
# semantic models, the run that promoted a candidate, and the uncompressed DB size.
INDEX_ADDED_KEYS = {"indexFormat", "indexSchemaVersion", "minReadableSchemaVersion", "lineTextVersion",
                    "semanticModels", "requiredSemanticModels", "channel", "promotedBy",
                    "seforimDbUncompressedBytes"}


class OwnershipError(Exception):
    pass


def fetch_asset(repo: str, asset: dict, work: Path) -> bytes:
    """Download one small asset by id and prove its bytes match the remote descriptor."""
    path = work / f"asset-{asset['id']}"
    with path.open("wb") as out:
        subprocess.run(
            ["gh", "api", "-H", "Accept: application/octet-stream",
             f"repos/{repo}/releases/assets/{asset['id']}"],
            stdout=out, check=True,
        )
    data = path.read_bytes()
    if len(data) != asset.get("size") or asset.get("digest") != "sha256:" + hashlib.sha256(data).hexdigest():
        raise OwnershipError(f"{asset['name']} downloaded bytes do not match its remote size/digest")
    return data


def expect_remote(remote: dict, name: str, size, sha256: str, owner: str) -> None:
    """size None: the owner's contract pins only the digest."""
    item = remote.get(name)
    if item is None:
        raise OwnershipError(f"{owner} asset {name} is missing")
    if (size is not None and item.get("size") != size) or item.get("digest") != "sha256:" + sha256:
        raise OwnershipError(f"{owner} asset {name} differs from its declared size/sha256")


def json_object(data: bytes, name: str) -> dict:
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise OwnershipError(f"{name} has duplicate key {key!r}")
            value[key] = item
        return value
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=pairs)
    except (UnicodeDecodeError, ValueError) as error:
        raise OwnershipError(f"{name} is not valid JSON ({error})") from None
    if not isinstance(value, dict):
        raise OwnershipError(f"{name} is not a JSON object")
    return value


def full_db_sha256(repo: str, provenance: dict, remote: dict, work: Path) -> str:
    """The sha256 of the whole full-DB archive this release ships, split or not."""
    declared = {item["name"]: item for item in provenance["assets"]}
    version = provenance["schema_version"]
    full_db = full_db_asset_name(provenance["db_schema"]["db_schema_version"]) if version >= 4 else LEGACY_FULL_DB_ASSET
    if full_db in declared:
        return declared[full_db]["sha256"]
    manifest_name = full_db + ".manifest.json"
    if manifest_name not in declared:
        raise OwnershipError(f"build provenance declares neither {full_db} nor {manifest_name}")
    manifest = json_object(fetch_asset(repo, remote[manifest_name], work), manifest_name)
    if manifest.get("archive") != full_db or not SHA64.fullmatch(str(manifest.get("sha256"))):
        raise OwnershipError(f"{manifest_name} does not describe {full_db} with a sha256")
    return manifest["sha256"]


def index_assets(repo: str, tag: str, remote: dict, db_sha256: str, work: Path) -> set:
    """Names owned by build-library-index.yml, each verified by its slot's provenance."""
    owned = set()
    for name in sorted(remote):
        match = INDEX_SLOT_PROVENANCE.fullmatch(name)
        if match:
            owned |= index_slot_assets(repo, tag, remote, db_sha256, work, INDEX_STEM + (match.group(1) or ""))
    return owned


def index_slot_assets(repo: str, tag: str, remote: dict, db_sha256: str, work: Path, stem: str) -> set:
    archive, provenance_name, catalog = f"{stem}.tar.zst", f"{stem}.provenance.json", f"{stem}.source-catalog.json"
    provenance = json_object(fetch_asset(repo, remote[provenance_name], work), provenance_name)
    keys = set(provenance)
    if not INDEX_PROVENANCE_KEYS <= keys or not keys <= INDEX_PROVENANCE_KEYS | INDEX_CATALOG_KEYS | INDEX_ADDED_KEYS \
            or len(keys & INDEX_CATALOG_KEYS) not in (0, len(INDEX_CATALOG_KEYS)):
        raise OwnershipError(f"{provenance_name} has an unknown key set")
    # Older indexes omit this field; DB identity remains bound to the archive SHA below.
    if "seforimDbUncompressedBytes" in provenance:
        db_bytes = provenance["seforimDbUncompressedBytes"]
        if type(db_bytes) is not int or db_bytes <= 0:
            raise OwnershipError(f"{provenance_name} seforimDbUncompressedBytes is not a positive integer")
    for field, expected in (("schemaVersion", 1), ("libraryReleaseTag", tag),
                            ("indexArchive", archive), ("seforimDbZstSha256", db_sha256)):
        if provenance[field] != expected:
            raise OwnershipError(f"{provenance_name} field {field} is {provenance[field]!r}, expected {expected!r}")
    archive_sha = provenance["indexArchiveSha256"]
    if not isinstance(archive_sha, str) or not SHA64.fullmatch(archive_sha):
        raise OwnershipError(f"{provenance_name} indexArchiveSha256 is not a sha256")
    owned = {provenance_name}
    manifest_name = archive + ".manifest.json"
    whole, split = archive in remote, manifest_name in remote
    if whole == split:
        raise OwnershipError(f"the index archive must ship exactly one way ({archive}): whole={whole}, split={split}")
    if whole:
        expect_remote(remote, archive, None, archive_sha, "index")
        owned.add(archive)
    else:
        manifest = json_object(fetch_asset(repo, remote[manifest_name], work), manifest_name)
        if manifest.get("archive") != archive or manifest.get("sha256") != archive_sha:
            raise OwnershipError(f"{manifest_name} does not describe the archive {provenance_name} names")
        parts = manifest.get("parts")
        if not isinstance(parts, list) or not parts:
            raise OwnershipError(f"{manifest_name} lists no parts")
        owned.add(manifest_name)
        for part in parts:
            name = part.get("name") if isinstance(part, dict) else None
            if not isinstance(name, str) or not re.fullmatch(re.escape(archive) + r"\.part-[0-9]{3,}", name) or name in owned:
                raise OwnershipError(f"{manifest_name} lists an invalid or repeated part {name!r}")
            if type(part.get("size")) is not int or not SHA64.fullmatch(str(part.get("sha256"))):
                raise OwnershipError(f"{manifest_name} part {name} has no size/sha256")
            expect_remote(remote, name, part["size"], part["sha256"], "index")
            owned.add(name)
    if "sourceCatalogAsset" in provenance:
        if provenance["sourceCatalogAsset"] != catalog or not SHA64.fullmatch(str(provenance["sourceCatalogSha256"])):
            raise OwnershipError(f"{provenance_name} names an unexpected source catalog")
        expect_remote(remote, catalog, None, provenance["sourceCatalogSha256"], "index")
        owned.add(catalog)
    return owned


def verify(repo: str, release: dict, provenance: dict, provenance_bytes: bytes, work: Path) -> str:
    tag = release["tag_name"]
    names = [asset.get("name") for asset in release.get("assets", [])]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise OwnershipError(f"duplicate release assets: {', '.join(duplicates)}")
    remote = {asset["name"]: asset for asset in release["assets"]}
    db_owned = {item["name"] for item in provenance["assets"]} | {"build_provenance.json"}
    for item in provenance["assets"]:
        expect_remote(remote, item["name"], item["size"], item["sha256"], "DB")
    expect_remote(remote, "build_provenance.json", len(provenance_bytes),
                  hashlib.sha256(provenance_bytes).hexdigest(), "DB")
    indexed = index_assets(repo, tag, remote, full_db_sha256(repo, provenance, remote, work), work)
    if db_owned & indexed:
        raise OwnershipError(f"assets claimed by both the DB and the index: {sorted(db_owned & indexed)}")
    announced = {ANNOUNCE_ASSET} & set(remote)
    for name in announced:
        if not remote[name].get("size") or not str(remote[name].get("digest") or "").startswith("sha256:"):
            raise OwnershipError(f"{name} has no settled size/digest")
    foreign = sorted(set(remote) - db_owned - indexed - announced)
    if foreign:
        raise OwnershipError(f"assets no contract owns: {', '.join(foreign)}")
    return f"{len(db_owned)} DB, {len(indexed)} index, {len(announced)} announcement"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--releases", required=True, type=Path)
    parser.add_argument("--release-id", required=True, type=int)
    parser.add_argument("--provenance", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    args = parser.parse_args()
    releases = json.loads(args.releases.read_text(encoding="utf-8"))
    matches = [item for item in releases if item.get("id") == args.release_id]
    if len(matches) != 1:
        print(f"::error::release id {args.release_id} is listed {len(matches)} times")
        return 1
    provenance_bytes = args.provenance.read_bytes()
    args.work.mkdir(parents=True, exist_ok=True)
    try:
        summary = verify(args.repo, matches[0], json.loads(provenance_bytes), provenance_bytes, args.work)
    except (OwnershipError, subprocess.CalledProcessError) as error:
        print(f"::error::release {matches[0].get('tag_name')}: {error}")
        return 1
    print(f"ok: release {matches[0]['tag_name']} asset ownership: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
