import hashlib
import json
import os
import random
import shutil
import struct
import tempfile
import unittest
import argparse
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from unittest import mock

import manual_links_packaging as packaging


class ManualLinksPackagingTest(unittest.TestCase):
    def write_config(self, root: Path, roots):
        config = {
            "schema_version": 1,
            "seforim_tool_ref": "refs/heads/otzaria",
            "links_roots": roots,
            "bootstrap_adapters": {},
            "bootstrap_file_renames": [],
            "bootstrap_record_overrides": [],
        }
        (root / packaging.CONFIG_NAME).write_text(json.dumps(config), encoding="utf-8")
        return packaging.validate_config(config)

    def write_lineage(self, root: Path, config: dict) -> None:
        source_hash, packaged_hash, _ = packaging.tree_hashes(root, config)
        lineage = {
            "schema_version": 1,
            "sefaria": {
                "tag": "2026-01-01_00-00-1-1",
                "release_metadata_sha256": "0" * 64,
                "run_id": 1,
                "run_attempt": 1,
                "archive": {
                    "sha256": "1" * 64,
                    "size": 0,
                    "parts": [{"name": "export.tar.zst", "sha256": "3" * 64, "size": 0}],
                },
                "applied_changelog_chain": [],
            },
            "seforim_tool_commit": "2" * 40,
            "source_links_tree_sha256": source_hash,
            "packaged_links_tree_sha256": packaged_hash,
            "config_sha256": packaging.sha256_file(root / packaging.CONFIG_NAME),
        }
        (root / packaging.LINEAGE_NAME).write_bytes(packaging.canonical_bytes(lineage) + b"\n")
        (root / packaging.TOOLCHAIN_NAME).write_text(
            '{"schema_version":1,"python":"3.12.10","zlib_build":"1.3","zlib_runtime":"1.3","gnu_tar":"1.35","zstd":"1.6.0"}\n',
            encoding="utf-8",
        )

    def write_library(self, root: Path) -> dict:
        """Two book roots that overlap, links in two roots, alt_toc and every root file."""
        dicta = root / "DictaToOtzaria" / "ערוך" / "ספרים" / "אוצריא"
        more = root / "MoreBooks" / "ספרים" / "אוצריא"
        (dicta / "תנך" / "תורה").mkdir(parents=True)
        (more / "תנך" / "תורה").mkdir(parents=True)
        (more / "אודות התוכנה").mkdir(parents=True)
        (more / "a b").mkdir(parents=True)
        (more / "a").mkdir(parents=True)
        (dicta / "תנך" / "תורה" / "בראשית.txt").write_text("dicta\n", encoding="utf-8")
        (dicta / "תנך" / "תורה" / "שמות.txt").write_text("only dicta", encoding="utf-8")
        (more / "תנך" / "תורה" / "בראשית.txt").write_text("morebooks wins\r\n", encoding="utf-8")
        (more / "אודות התוכנה" / "ריק.txt").write_bytes(b"")
        (more / "אודות התוכנה" / "logo.png").write_bytes(bytes(range(256)) * 9)
        (more / "a b" / "x.txt").write_text("space sorts before slash", encoding="utf-8")
        (more / "a" / "x.txt").write_text("slash", encoding="utf-8")
        (more / "big.txt").write_bytes(self.compressible_text(3 * packaging.ZIP_CHUNK_SIZE // 2))
        for links in ("DictaToOtzaria/ערוך/links", "MoreBooks/links"):
            (root / links).mkdir(parents=True)
        (root / "DictaToOtzaria/ערוך/links/בראשית_links.json").write_text("[]", encoding="utf-8")
        (root / "MoreBooks/links/שמות_links.json").write_text('[{"x":1}]', encoding="utf-8")
        (root / "MoreBooks" / "alt_toc").mkdir()
        (root / "MoreBooks/alt_toc/בראשית_alt_toc.json").write_text("[]", encoding="utf-8")
        (root / "metadata.json").write_text("[]", encoding="utf-8")
        config = self.write_config(root, [
            {"path": "DictaToOtzaria/ערוך/links", "expected_state": "present"},
            {"path": "MoreBooks/links", "expected_state": "present"},
            {"path": "KSK/links", "expected_state": "absent"},
        ])
        self.write_lineage(root, config)
        return config

    @staticmethod
    def compressible_text(size: int) -> bytes:
        """Text that DEFLATE levels 6 and 9 compress differently."""
        rng = random.Random(1947)
        words = ["אבג", "דהו", "זחט", "יכל", "מנס", "עפצ", "קרש", "ת", "alpha", "beta", "gamma", "\n"]
        data = b""
        while len(data) < size:
            data += " ".join(rng.choice(words) for _ in range(20000)).encode("utf-8")
        return data[:size]

    @staticmethod
    def legacy_package_bytes(root: Path, config: dict, work: Path) -> bytes:
        """The archive the pre-#1947 code built: a staging copy, then the level-less writer."""
        _, _, links = packaging.tree_hashes(root, config)
        staging = work / "staging"
        for root_rel in packaging.BOOK_ROOTS:
            source = root / root_rel
            if source.exists():
                for directory, _, names in os.walk(source):
                    for name in names:
                        path = Path(directory) / name
                        target = staging / "אוצריא" / path.relative_to(source)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(path, target)
        (staging / "links").mkdir(parents=True, exist_ok=True)
        for packaged_path, source in links:
            shutil.copyfile(source, staging / packaged_path)
        for packaged_path, source in packaging.scan_alt_toc(root):
            (staging / packaged_path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, staging / packaged_path)
        (staging / "files_manifest.json").write_bytes(packaging.canonical_bytes(packaging.manifest(root, config)))
        for name in packaging.ROOT_FILES:
            if (root / name).is_file():
                shutil.copyfile(root / name, staging / name)
        output = work / "legacy.zip"
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9, allowZip64=True) as archive:
            for path in sorted(staging.rglob("*"), key=lambda item: item.relative_to(staging).as_posix().encode("utf-8")):
                if not path.is_file():
                    continue
                info = zipfile.ZipInfo(path.relative_to(staging).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                info.flag_bits |= 0x800
                with path.open("rb") as source_handle, archive.open(info, "w", force_zip64=True) as output_handle:
                    shutil.copyfileobj(source_handle, output_handle, length=1024 * 1024)
        return output.read_bytes()

    def run_package(self, root: Path) -> tuple[Path, dict]:
        output, result = root.resolve() / "out" / "release.zip", root / "out" / "result.json"
        output.parent.mkdir(exist_ok=True)
        status = packaging.package(argparse.Namespace(workspace=str(root), output=str(output), result=str(result)))
        self.assertEqual(0, status)
        return output, json.loads(result.read_text(encoding="utf-8"))

    def test_boolean_config_schema_version_is_rejected(self):
        with self.assertRaises(packaging.PackagingError):
            packaging.validate_config({"schema_version": True})

    def test_target_title_or_none_mirrors_the_tool(self):
        # The one committed implementation of targetTitleOrNull; the PR gate reuses it.
        self.assertEqual("שמות", packaging.target_title_or_none("אוצריא\\תנך\\תורה\\שמות.txt"))
        self.assertEqual('רש"י על שבת', packaging.target_title_or_none('רש"י על שבת.txt'))
        for rejected in (None, 7, "רשי על ביצה", ".txt"):
            self.assertIsNone(packaging.target_title_or_none(rejected))

    def test_collision_after_flattening_is_fatal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("one", "two"):
                (root / name).mkdir()
                (root / name / "same.json").write_text(name, encoding="utf-8")
            config = self.write_config(root, [
                {"path": "one", "expected_state": "present"},
                {"path": "two", "expected_state": "present"},
            ])
            with self.assertRaises(packaging.PackagingError):
                packaging.tree_hashes(root, config)

    def test_alt_toc_beside_each_book_source_is_flattened_and_collisions_are_fatal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for source in ("A", "B"):
                (root / source / "alt_toc").mkdir(parents=True)
            (root / "A" / "alt_toc" / "ספר_alt_toc.json").write_text("[]", encoding="utf-8")
            book_roots = ("A/ספרים/אוצריא", "B/ספרים/אוצריא")
            self.assertEqual(
                [(path, file.relative_to(root).as_posix()) for path, file in packaging.scan_alt_toc(root, book_roots)],
                [("alt_toc/ספר_alt_toc.json", "A/alt_toc/ספר_alt_toc.json")],
            )
            (root / "B" / "alt_toc" / "ספר_alt_toc.json").write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(packaging.PackagingError, "collision"):
                packaging.scan_alt_toc(root, book_roots)

    def test_alt_toc_of_a_source_without_links_root_is_packaged(self):
        # A source may ship books without an entry in links_roots.
        config = packaging.validate_config(packaging.load_json(Path(__file__).resolve().parent / packaging.CONFIG_NAME))
        sources = {str(Path(entry["path"]).parent) for entry in config["links_roots"]}
        self.assertNotIn("NoLinksToOtzaria", sources)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "NoLinksToOtzaria" / "alt_toc").mkdir(parents=True)
            (root / "NoLinksToOtzaria" / "alt_toc" / "ספר_alt_toc.json").write_text("[]", encoding="utf-8")
            self.assertEqual(
                [path for path, _ in packaging.scan_alt_toc(root, ("NoLinksToOtzaria/ספרים/אוצריא",))],
                ["alt_toc/ספר_alt_toc.json"],
            )

    def test_every_book_root_sits_under_a_sefarim_folder(self):
        # scan_alt_toc finds a source's folder two levels above its book root.
        for book_root in packaging.BOOK_ROOTS:
            self.assertEqual(PurePosixPath(book_root).parts[-2:], ("ספרים", "אוצריא"), book_root)

    def test_alt_toc_root_symlink_is_fatal_even_when_dangling(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "A").mkdir()
            (root / "A" / "alt_toc").symlink_to(root / "missing")
            with self.assertRaisesRegex(packaging.PackagingError, "symlink"):
                packaging.scan_alt_toc(root, ("A/ספרים/אוצריא",))

    def test_absent_root_is_part_of_source_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.write_config(root, [{"path": "missing", "expected_state": "absent"}])
            source, packaged, files = packaging.tree_hashes(root, config)
            expected = hashlib.sha256(packaging.MAGIC)
            path = b"missing"
            expected.update(struct.pack(">I", len(path)))
            expected.update(path)
            expected.update(b"\x00")
            self.assertEqual(expected.hexdigest(), source)
            self.assertEqual(hashlib.sha256(packaging.MAGIC).hexdigest(), packaged)
            self.assertEqual([], files)

    def test_tree_framing_matches_terra_golden(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "r").mkdir()
            (root / "r" / "x.json").write_bytes(b"{}")
            config = self.write_config(root, [
                {"path": "r", "expected_state": "present"},
                {"path": "a", "expected_state": "absent"},
            ])
            source, packaged, _ = packaging.tree_hashes(root, config)
            self.assertEqual("a1c8de6378768a32171c5ab13895bae224a95ede6f1092b5448e142ecdc8dba1", source)
            self.assertEqual("1906874d85febfbb60fd0167cf17da50e6fdcb572ebf109a2c4842c0664b6c5a", packaged)

    def test_all_utf8_sorted_root_states_precede_all_globally_sorted_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "z").mkdir()
            (root / "z" / "b.json").write_bytes(b"2")
            (root / "a").mkdir()
            (root / "a" / "é.json").write_bytes(b"1")
            config = self.write_config(root, [
                {"path": "z", "expected_state": "present"},
                {"path": "m", "expected_state": "absent"},
                {"path": "a", "expected_state": "present"},
            ])
            source, packaged, _ = packaging.tree_hashes(root, config)
            self.assertEqual("d40f6615f82dd76ff65fd667ca6d6a520822960f89d4868528c8978ab385a9dc", source)
            self.assertEqual("0cb2cd925172882ec75b3bbe4dfbcdde5864e39dd3bd3e761ad5ed1670bdbe48", packaged)

    def test_nested_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "links" / "nested").mkdir(parents=True)
            config = self.write_config(root, [{"path": "links", "expected_state": "present"}])
            with self.assertRaises(packaging.PackagingError):
                packaging.tree_hashes(root, config)

    def test_reproducible_zip_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "א.txt").write_text("same", encoding="utf-8")
            first, second = root / "one.zip", root / "two.zip"
            packaging.write_reproducible_zip(source, first)
            packaging.write_reproducible_zip(source, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_every_member_is_deflated_at_the_declared_level(self):
        # #1947 T03: ZipFile.open(ZipInfo) ignores the archive's compresslevel,
        # so the level must reach the compressor from the member itself.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / "תת").mkdir(parents=True)
            content = self.compressible_text(200_000)
            (source / "תת" / "ספר.txt").write_bytes(content)
            (source / "ריק.txt").write_bytes(b"")
            output = root / "levels.zip"
            original = zlib.compressobj
            with mock.patch.object(zlib, "compressobj", side_effect=original) as compressor:
                packaging.write_reproducible_zip(source, output)
            levels = [call.args[0] if call.args else call.kwargs.get("level") for call in compressor.call_args_list]
            self.assertEqual([packaging.ZIP_DEFLATE_LEVEL] * 2, levels)
            self.assertEqual(6, packaging.ZIP_DEFLATE_LEVEL)
            self.assertEqual("deflate-6", packaging.ZIP_COMPRESSION_POLICY)

            def raw_deflate(level: int) -> bytes:
                compressor = original(level, zlib.DEFLATED, -15)
                return compressor.compress(content) + compressor.flush()

            self.assertNotEqual(raw_deflate(6), raw_deflate(9), "fixture must tell level 6 from 9")
            archive_bytes = output.read_bytes()
            with zipfile.ZipFile(output) as archive:
                info = archive.getinfo("תת/ספר.txt")
                self.assertEqual(content, archive.read(info))
            name_length, extra_length = struct.unpack("<HH", archive_bytes[info.header_offset + 26 : info.header_offset + 30])
            start = info.header_offset + 30 + name_length + extra_length
            self.assertEqual(raw_deflate(6), archive_bytes[start : start + info.compress_size])

    def test_package_is_byte_identical_to_the_staging_copy_it_replaces(self):
        # #1947 T23: packaging straight from the sources must reproduce the old
        # staged archive bit for bit (member set and order, last-wins books,
        # timestamps, modes, UTF-8 flag, ZIP64 extras, level-6 data).
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "workspace"
            root.mkdir()
            config = self.write_library(root)
            legacy = self.legacy_package_bytes(root, config, Path(directory))
            output, result = self.run_package(root)
            self.assertEqual(legacy, output.read_bytes())
            self.assertEqual("deflate-6", result["runtime"]["zip_compression"])
            with zipfile.ZipFile(output) as archive:
                names = archive.namelist()
                self.assertEqual(sorted(names, key=lambda name: name.encode("utf-8")), names)
                self.assertEqual(b"morebooks wins\r\n", archive.read("אוצריא/תנך/תורה/בראשית.txt"))
                self.assertEqual(1, names.count("אוצריא/תנך/תורה/בראשית.txt"))
                manifest = json.loads(archive.read("files_manifest.json"))
                # The source manifest still lists the overridden Dicta copy.
                self.assertIn("DictaToOtzaria/ערוך/ספרים/אוצריא/תנך/תורה/בראשית.txt", manifest)
                self.assertIn("MoreBooks/ספרים/אוצריא/תנך/תורה/בראשית.txt", manifest)
                for info in archive.infolist():
                    self.assertEqual((1980, 1, 1, 0, 0, 0), info.date_time)
                    self.assertEqual(0o100644 << 16, info.external_attr)
                    # zipfile clears the UTF-8 flag again on pure-ASCII names.
                    self.assertEqual(not info.filename.isascii(), bool(info.flag_bits & 0x800), info.filename)
            self.assertEqual([output.name], [path.name for path in output.parent.iterdir() if path.suffix != ".json"])

    def test_book_that_is_a_file_in_one_root_and_a_directory_in_another_is_fatal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.write_library(root)
            (root / "DictaToOtzaria/ערוך/ספרים/אוצריא/אודות התוכנה").write_text("file", encoding="utf-8")
            self.write_lineage(root, config)
            with self.assertRaisesRegex(packaging.PackagingError, "both a file and a directory"):
                self.run_package(root)

    def test_symlinks_inside_a_book_root_are_fatal(self):
        for kind in ("file", "directory"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                config = self.write_library(root)
                books = root / "MoreBooks" / "ספרים" / "אוצריא"
                if kind == "file":
                    (books / "קישור.txt").symlink_to(books / "big.txt")
                else:
                    (books / "תיקייה").symlink_to(books / "a")
                self.write_lineage(root, config)
                with self.assertRaisesRegex(packaging.PackagingError, "symlink|non-regular"):
                    self.run_package(root)
                self.assertFalse((root / "out" / "release.zip").exists())

    def test_a_file_changed_after_the_manifest_fails_without_leaving_an_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_library(root)
            (root / "out").mkdir()
            stale = root / "out" / "release.zip"
            stale.write_bytes(b"stale archive from an earlier run")
            original_manifest = packaging.manifest

            def manifest_then_edit(*args, **kwargs):
                value = original_manifest(*args, **kwargs)
                (root / "MoreBooks/ספרים/אוצריא/a/x.txt").write_text("edited", encoding="utf-8")
                return value

            with mock.patch.object(packaging, "manifest", side_effect=manifest_then_edit):
                with self.assertRaisesRegex(packaging.PackagingError, "changed while it was being packaged"):
                    self.run_package(root)
            self.assertEqual([], list((root / "out").iterdir()))

    def test_dangling_book_roots_and_root_file_symlinks_are_rejected(self):
        for kind in ("root", "metadata"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.write_library(root)
                if kind == "root":
                    # A root the fixture does not already populate.
                    path = next(root / rel for rel in packaging.BOOK_ROOTS if not (root / rel).parent.exists())
                    path.parent.mkdir(parents=True)
                else:
                    path = root / "metadata.json"
                    path.unlink()
                path.symlink_to(root / "missing")
                with self.assertRaisesRegex(packaging.PackagingError, "real directory|symlink"):
                    self.run_package(root)

    def test_auxiliary_zip_rejects_symlink_files_and_directories(self):
        for kind in ("file", "directory"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "source"
                source.mkdir()
                target = root / "target"
                if kind == "file":
                    target.write_bytes(b"outside source")
                else:
                    target.mkdir()
                (source / "link").symlink_to(target)
                with self.assertRaisesRegex(packaging.PackagingError, "non-regular|symlink"):
                    packaging.write_reproducible_zip(source, root / "output.zip")

    def test_package_hashes_each_file_in_one_independent_pass(self):
        # #1947 T26: tree hashes, lineage and manifest share a digest pass.
        # The archived-bytes check hashes the stream during the ZIP write itself.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_library(root)
            original = packaging.sha256_file
            with mock.patch.object(packaging, "sha256_file", side_effect=original) as hashed:
                output, result = self.run_package(root)
            paths = [call.args[0] for call in hashed.call_args_list]
            self.assertEqual(len(paths), len(set(paths)), "a file was hashed twice")
            self.assertIn(output, paths)
            self.assertEqual(original(output), result["asset"]["sha256"])

    def test_check_with_lineage_reuses_the_computed_trees(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_library(root)
            original_trees, original_hash = packaging.tree_hashes, packaging.sha256_file
            with mock.patch.object(packaging, "tree_hashes", side_effect=original_trees) as trees, \
                    mock.patch.object(packaging, "sha256_file", side_effect=original_hash) as hashed, \
                    mock.patch("builtins.print") as printed:
                status = packaging.main(["check", "--workspace", str(root), "--require-lineage"])
            self.assertEqual(0, status)
            self.assertEqual(1, trees.call_count)
            paths = [call.args[0] for call in hashed.call_args_list]
            self.assertEqual(len(paths), len(set(paths)))
            report = json.loads(printed.call_args.args[0])
            self.assertEqual(2, report["packaged_file_count"])
            self.assertEqual(original_hash(root / packaging.LINEAGE_NAME), report["lineage_sha256"])

    def test_package_requires_and_embeds_matching_lineage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            links = root / "source-links"
            links.mkdir()
            (links / "one_links.json").write_text("[]", encoding="utf-8")
            (root / "MoreBooks" / "alt_toc").mkdir(parents=True)
            (root / "MoreBooks" / "alt_toc" / "one_alt_toc.json").write_text("[]", encoding="utf-8")
            config = self.write_config(root, [{"path": "source-links", "expected_state": "present"}])
            source_hash, packaged_hash, _ = packaging.tree_hashes(root, config)
            config_hash = packaging.sha256_file(root / packaging.CONFIG_NAME)
            lineage = {
                "schema_version": 1,
                "sefaria": {
                    "tag": "2026-01-01_00-00-1-1",
                    "release_metadata_sha256": "0" * 64,
                    "run_id": 1,
                    "run_attempt": 1,
                    "archive": {
                        "sha256": "1" * 64,
                        "size": 0,
                        "parts": [{"name": "export.tar.zst", "sha256": "3" * 64, "size": 0}],
                    },
                    "applied_changelog_chain": [],
                },
                "seforim_tool_commit": "2" * 40,
                "source_links_tree_sha256": source_hash,
                "packaged_links_tree_sha256": packaged_hash,
                "config_sha256": config_hash,
            }
            (root / packaging.LINEAGE_NAME).write_bytes(packaging.canonical_bytes(lineage) + b"\n")
            (root / packaging.TOOLCHAIN_NAME).write_text(
                '{"schema_version":1,"python":"3.12.10","zlib_build":"1.3","zlib_runtime":"1.3","gnu_tar":"1.35","zstd":"1.5.7"}\n',
                encoding="utf-8",
            )
            output = root / "release.zip"
            result = root / "result.json"
            packaging.package(argparse.Namespace(workspace=str(root), output=str(output), result=str(result)))
            with zipfile.ZipFile(output) as archive:
                self.assertIn("links/one_links.json", archive.namelist())
                self.assertIn("alt_toc/one_alt_toc.json", archive.namelist())
                files_manifest = json.loads(archive.read("files_manifest.json"))
                self.assertIn("MoreBooks/alt_toc/one_alt_toc.json", files_manifest)
                self.assertIn(packaging.CONFIG_NAME, archive.namelist())
                self.assertIn(packaging.LINEAGE_NAME, archive.namelist())
                self.assertIn(packaging.TOOLCHAIN_NAME, archive.namelist())
            self.assertEqual(packaging.sha256_file(output), json.loads(result.read_text())["asset"]["sha256"])
            self.assertEqual("deflate-6", json.loads(result.read_text())["runtime"]["zip_compression"])

    def test_seforim_tool_is_resolved_from_the_configured_ref_and_pinned(self):
        root = Path(__file__).resolve().parent
        workflow = (root / ".github/workflows/sync-manual-links.yml").read_text(encoding="utf-8")
        self.assertIn("ref=\"$(jq -r '.seforim_tool_ref' manual_links_sync.json)\"", workflow)
        self.assertIn('git ls-remote https://github.com/Otzaria/SeforimLibrary.git "$ref"', workflow)
        self.assertIn('ref: ${{ steps.tool.outputs.sha }}', workflow)
        self.assertIn('git merge-base --is-ancestor "$TOOL_SHA" "origin/$branch"', workflow)
        self.assertNotIn("repos/Otzaria/SeforimLibrary/commits/otzaria", workflow)

    def test_free_disk_space_action_is_pinned_to_a_full_commit(self):
        root = Path(__file__).resolve().parent
        expected = "jlumbroso/free-disk-space@54081f138730dfa15788a46383842cd2f914a1be"
        for name in ("update-library.yml", "sync-manual-links.yml"):
            workflow = (root / ".github/workflows" / name).read_text(encoding="utf-8")
            self.assertIn(expected, workflow)
            self.assertNotIn("jlumbroso/free-disk-space@main", workflow)


if __name__ == "__main__":
    unittest.main()
