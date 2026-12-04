"""Test the workflow's installer; opt in to a real Linux build with ZSTD_BUILD_VERSION.

The regular suite is offline. The separate, path-filtered Linux workflow builds
both supported upstream releases and checks compression, decompression and reuse.
"""

import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_update_library import step_body


INSTALL = "Install the zstd version the target commit pins"
FAKE_TOOL = r'''import json, os, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
with open(os.environ['TOOL_LOG'], 'a') as log:
    log.write(name + '\n')
want = os.environ['WANT']
if name == 'jq':
    print(want)
elif name == 'zstd':
    if os.environ.get('HAVE') == 'missing':
        sys.exit(127)
    print('*** Zstandard CLI (64-bit) v' + os.environ['HAVE'] + ', by Yann Collet ***')
elif name == 'curl':
    pathlib.Path('zstd.tar.gz').write_bytes(b'fixture source archive')
elif name == 'sha256sum':
    pathlib.Path(os.environ['CHECKSUM_LOG']).write_text(sys.stdin.read())
    sys.exit(0 if os.environ.get('CHECKSUM_VALID', 'true') == 'true' else 1)
elif name == 'tar':
    binary = pathlib.Path('zstd-' + want) / 'programs/zstd'
    binary.parent.mkdir(parents=True)
    binary.write_text('#!' + sys.executable + '\nprint("*** Zstandard CLI v' + want + ', by Yann Collet ***")\n')
elif name == 'make':
    sys.exit(int(os.environ.get('MAKE_STATUS', '0')))
elif name == 'nproc':
    print('2')
else:
    sys.exit('unexpected tool: ' + name)
'''


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class ZstdInstallerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="zstd-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "fixture-bin"
        self.bin.mkdir()
        self.log = self.root / "tools.log"
        self.path_file = self.root / "github-path"
        self.checksum = self.root / "checksum"
        for name in ("jq", "zstd", "curl", "sha256sum", "tar", "make", "nproc"):
            path = self.bin / name
            path.write_text("#!" + sys.executable + "\n" + FAKE_TOOL, encoding="utf-8")
            path.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        RUNNER_TEMP=str(self.root), GITHUB_PATH=str(self.path_file),
                        TOOL_LOG=str(self.log), CHECKSUM_LOG=str(self.checksum))

    def install(self, want="1.5.7", have="1.6.0", **extra):
        env = dict(self.env, WANT=want, HAVE=have, **extra)
        (self.root / "packaging_toolchain.json").write_text(json.dumps({"zstd": want}))
        return subprocess.run(["bash", "-c", step_body(INSTALL)], cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=15)

    def tools(self):
        return self.log.read_text().splitlines()

    def test_matching_version_does_not_download_build_or_change_path(self):
        result = self.install(have="1.5.7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tools(), ["jq", "zstd"])
        self.assertFalse(self.path_file.exists())

    def test_mismatch_installs_the_pinned_binary_and_unzstd_for_later_steps(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        binary_dir = Path(self.path_file.read_text().strip())
        self.assertEqual(binary_dir.parent.name, "otzaria-zstd-1.5.7")
        self.assertTrue((binary_dir / "zstd").is_file())
        self.assertEqual((binary_dir / "unzstd").resolve(), (binary_dir / "zstd").resolve())
        version = subprocess.check_output([str(binary_dir / "unzstd"), "--version"], text=True)
        self.assertIn("v1.5.7", version)
        self.assertIn("curl", self.tools())
        self.assertIn("make", self.tools())
        self.assertEqual(list(self.root.glob("zstd-build.*")), [])
        self.assertRegex(self.checksum.read_text(), r"^[0-9a-f]{64}  zstd.tar.gz\n$")

    def test_newer_pin_is_supported(self):
        result = self.install(want="1.6.0", have="1.5.7")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("otzaria-zstd-1.6.0/bin", self.path_file.read_text())

    def test_missing_runner_binary_is_recovered(self):
        result = self.install(have="missing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("make", self.tools())

    def test_unknown_pin_fails_before_download(self):
        result = self.install(want="9.9.9")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no source checksum", result.stdout)
        self.assertNotIn("curl", self.tools())
        self.assertFalse(self.path_file.exists())

    def test_bad_checksum_cannot_build_or_install(self):
        result = self.install(CHECKSUM_VALID="false")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("tar", self.tools())
        self.assertNotIn("make", self.tools())
        self.assertFalse(self.path_file.exists())
        self.assertEqual(list(self.root.glob("zstd-build.*")), [])

    def test_failed_build_cannot_install(self):
        result = self.install(MAKE_STATUS="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.path_file.exists())
        self.assertEqual(list(self.root.glob("zstd-build.*")), [])


@unittest.skipUnless(platform.system() == "Linux" and os.environ.get("ZSTD_BUILD_VERSION"),
                     "opt-in Linux build: set ZSTD_BUILD_VERSION")
class ZstdBuildSmokeTest(unittest.TestCase):
    def test_build_install_round_trip_and_reuse(self):
        want = os.environ["ZSTD_BUILD_VERSION"]
        with tempfile.TemporaryDirectory(prefix="zstd-build-smoke-") as directory:
            root = Path(directory)
            fixture = root / "fixture-bin"
            fixture.mkdir()
            # Force the recovery path even when the hosted runner already has want.
            (fixture / "zstd").write_text("#!/bin/sh\necho 'Zstandard CLI v0.0.0'\n")
            (fixture / "zstd").chmod(0o755)
            (root / "packaging_toolchain.json").write_text(json.dumps({"zstd": want}))
            path_file = root / "github-path"
            env = dict(os.environ, RUNNER_TEMP=str(root), GITHUB_PATH=str(path_file),
                       PATH=str(fixture) + os.pathsep + os.environ["PATH"])
            result = subprocess.run(["bash", "-c", step_body(INSTALL)], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            installed = path_file.read_text().strip()
            env["PATH"] = installed + os.pathsep + env["PATH"]
            version = subprocess.check_output(["zstd", "--version"], env=env, text=True)
            self.assertIn("v" + want, version)
            data = ("ספר בדיקה\n" * 10000).encode("utf-8")
            compressed = [subprocess.run(["zstd", "-q", "-19", "-T2", "-c"], input=data,
                                        env=env, capture_output=True, check=True).stdout for _ in range(2)]
            self.assertEqual(compressed[0], compressed[1])
            restored = subprocess.run(["unzstd", "-q", "-c"], input=compressed[0], env=env,
                                      capture_output=True, check=True).stdout
            self.assertEqual(restored, data)
            result = subprocess.run(["bash", "-c", step_body(INSTALL)], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("already matches the pin", result.stdout)
            self.assertEqual(list(root.glob("zstd-build.*")), [])


if __name__ == "__main__":
    unittest.main()
