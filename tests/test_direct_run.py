"""Running a test file directly (python tests/<file>.py) must run every test in it.

A file whose `if __name__ == "__main__": unittest.main()` block sits above a test class
exits before that class is defined, so a direct run reports OK on a fraction of its tests.
"""
import importlib.util, re, subprocess, sys, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
TIMEOUT = 300


def direct(path):
    try:
        return subprocess.run([sys.executable, str(path)], capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:      # raised out of pool.map it would lose every other file's result
        return None


def collected(path):
    spec = importlib.util.spec_from_file_location("direct_run_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return unittest.TestLoader().loadTestsFromModule(module).countTestCases()


class DirectRunTests(unittest.TestCase):
    def test_reveals_bug_direct_run_skips_tests_defined_after_the_main_block(self):
        files = sorted(p for p in HERE.glob("test_*.py") if p.name != Path(__file__).name)
        self.assertTrue(files)
        with ThreadPoolExecutor(8) as pool:        # one Python start for each file: minutes when done one by one
            runs = list(pool.map(direct, files))
        for path, run in zip(files, runs):
            with self.subTest(file=path.name):
                self.assertIsNotNone(run, f"python {path.name} did not end in {TIMEOUT} seconds")
                # No check of the exit code: a failing test in that file is reported by its own run, not under this name.
                if "pytest.main(" in path.read_text(encoding="utf-8"):
                    self.assertRegex(run.stdout, r"(?m)^\d+ (failed|passed|skipped|errors?)", run.stderr[-500:] or run.stdout[-500:])
                    continue
                ran = re.search(r"^Ran (\d+) tests? in ", run.stderr, re.M)
                self.assertIsNotNone(ran, run.stderr[-500:])
                self.assertEqual(int(ran.group(1)), collected(path),
                                 f"python {path.name} ran {ran.group(1)} tests; the file defines {collected(path)}")


if __name__ == "__main__":
    unittest.main()
