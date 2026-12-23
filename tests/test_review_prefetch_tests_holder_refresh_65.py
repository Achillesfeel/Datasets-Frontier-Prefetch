"""Checks on the tests themselves: a guard that is skipped, or that cannot go red, guards nothing. Offline, no model."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job  # noqa: E402
import packet  # noqa: E402
import test_job_packet  # noqa: E402
import test_lane  # noqa: E402

# Loads test_holder_refresh.py with one module made impossible to import, and prints what ran.
WITHOUT = """
import sys, unittest
sys.modules[sys.argv[1]] = None                      # `import` of it now raises ImportError
sys.path.insert(0, sys.argv[2])
import test_holder_refresh as t
result = unittest.TextTestRunner(stream=open(sys.argv[3], "w")).run(unittest.defaultTestLoader.loadTestsFromModule(t))
skipped = [case.id() for case, _ in result.skipped]
print("ok" if result.wasSuccessful() else "failed")
print("walk skipped" if any("count_walk" in s for s in skipped) else "walk ran")
print("refresh skipped" if any("never_scans" in s for s in skipped) else "refresh ran")
"""


class HolderRefreshSkips(unittest.TestCase):
    def load(self, absent):
        return subprocess.run([sys.executable, "-B", "-c", WITHOUT, absent, str(TESTS), os.devnull], capture_output=True,
                              text=True, timeout=100, stdin=subprocess.DEVNULL)

    def test_the_count_walk_test_runs_on_a_machine_without_numpy(self):
        r = self.load("numpy")
        self.assertEqual(r.stdout.split("\n")[:3], ["ok", "walk ran", "refresh skipped"], r.stderr[-2000:])

    def test_a_holder_that_cannot_be_imported_is_a_failure_not_a_skip(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest("without numpy the holder tests are skipped before holder is imported")
        r = self.load("holder")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("ModuleNotFoundError", r.stderr)
        self.assertNotIn("ok", r.stdout)


class LinkFixtures(unittest.TestCase):
    """A volume with no hard links or junctions answers with a plain OSError, not PermissionError.
    Errno 22 is what Python gives WinError 1; errno 1 would be made a PermissionError again."""

    def outcome(self, name):
        result = unittest.TestResult()
        test_job_packet.JobPacket(name).run(result)
        return len(result.skipped), [text for _, text in result.errors + result.failures]

    def test_a_volume_with_no_hard_links_skips_the_hard_link_test(self):
        for error in (OSError(22, "Incorrect function"), NotImplementedError("no hard links here")):
            with self.subTest(error=error), mock.patch.object(Path, "hardlink_to", side_effect=error):
                self.assertEqual(self.outcome("test_hard_link_to_another_file"), (1, []))

    def test_a_volume_with_no_directory_links_skips_the_junction_test(self):
        if os.name == "nt":
            import _winapi
            where = mock.patch.object(_winapi, "CreateJunction", side_effect=OSError(22, "Incorrect function"))
        else:
            where = mock.patch.object(Path, "symlink_to", side_effect=OSError(95, "Operation not supported"))
        with where:
            self.assertEqual(self.outcome("test_linked_directory_even_within_root"), (1, []))


class FileSizeCap(unittest.TestCase):
    def test_a_file_of_exactly_the_cap_is_taken_whole(self):
        """One byte over is refused in test_job_packet.py; this is the other side of that line."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            (base / "root").mkdir()
            (base / "root" / "big.txt").write_bytes(b"x" * 1_000_000)
            (base / "files.json").write_text('["big.txt"]', encoding="utf-8")
            self.assertEqual(packet.MAX_FILE_BYTES, 1_000_000)
            made = job.build(base / "root", base / "files.json", base / "job", 5_000_000)
            self.assertEqual(made["files"], 1)
            self.assertEqual((base / "job" / "src" / "big.txt").stat().st_size, 1_000_000)


class ImportScan(unittest.TestCase):
    """test_lane.py's scan of lane.py's imports reads the syntax, so it sees every form and no comment."""

    def test_every_form_of_import_is_seen(self):
        for source, found in (("from holder import confirm\n", ["holder"]),
                              ("import os, numpy\n", ["numpy"]),
                              ("def f():\n    import onnxruntime.capi as c\n", ["onnxruntime"]),
                              ("import importlib\nnp = importlib.import_module('numpy')\n", ["numpy"]),
                              ("tok = __import__('tokenizers')\n", ["tokenizers"]),
                              ("import embed\n", ["embed"])):
            with self.subTest(source=source):
                self.assertEqual(test_lane.outside_imports(source), found)

    def test_a_comment_or_a_longer_name_is_not_an_import(self):
        for source in ("# import numpy is not needed here\nimport os\n", "note = 'import holder'\n",
                       "import json.decoder\nfrom pathlib import Path\n", "import count, bridge, packet\nimport meaning_packet as mp\n"):
            with self.subTest(source=source):
                self.assertEqual(test_lane.outside_imports(source), [])


if __name__ == "__main__":
    unittest.main()
