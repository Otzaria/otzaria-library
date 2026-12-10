#!/usr/bin/env python3
"""Write files_manifest.json and files_manifest_dicta.json for the current tree.

Run from the repository root by the prepare job of update-library.yml, once after
sync_and_merge_folders.py and again whenever a rejected push makes the job rebuild
the prepared state on a newer main.  Both manifests describe the whole tree, so they
are regenerated on the tree they will be committed onto, never rebased.  A manifest
whose bytes did not change is not rewritten.
"""

import sys
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

import manual_links_packaging as p  # noqa: E402


def write_if_changed(path: Path, data: bytes) -> bool:
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    path.write_bytes(data)
    return True


def main() -> int:
    config = p.validate_config(p.load_json(ROOT / p.CONFIG_NAME))
    write_if_changed(ROOT / "files_manifest.json", p.canonical_bytes(p.manifest(ROOT, config)))

    dicta = {}
    root = Path("DictaToOtzaria/לא ערוך/ספרים/אוצריא")
    if root.is_dir():
        for path in sorted(root.rglob("*"), key=lambda item: item.as_posix().encode("utf-8")):
            if path.is_file() and not path.is_symlink():
                dicta[path.as_posix()] = {"hash": p.sha256_file(path)}
    write_if_changed(ROOT / "files_manifest_dicta.json", p.canonical_bytes(dicta))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
