"""Tests of three test files: they must go red, or say skipped, for the fault they are named for and for nothing else.

test_direct_run.py: one slow file must not lose the other files' results, and a failing test in a sibling is not
this test's business. test_bridge_output.py: where a pipe can hold every character sent its tests cannot fail, so
they skip. test_count.py: a disk that refuses a name that is not UTF-8 is a skip, not an error.
"""
import errno
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_bridge_output
import test_count
import test_direct_run

FOOT = '\n\nif __name__ == "__main__":\n    unittest.main()\n'
HEAD = "import unittest\n\n\nclass A(unittest.TestCase):\n"
SIBLINGS = {
    "test_fails.py": HEAD + "    def test_one(self):\n        self.fail('its own fault')\n" + FOOT,
    "test_hidden.py": HEAD + "    def test_one(self):\n        pass\n" + FOOT
                      + "\n\nclass B(unittest.TestCase):\n    def test_never_run(self):\n        pass\n",
    # pytest's own word for a fixture that raises: "1 error", not "1 failed". The call is spelt in two parts so that
    # test_direct_run.py does not take this file for one that ends in it.
    "test_errors.py": "import pytest\n\n\n@pytest.fixture\ndef broken():\n    raise RuntimeError('its own fault')\n\n\n"
                      "def test_one(broken):\n    pass\n\n\nif __name__ == \"__main__\":\n"
                      "    raise SystemExit(pytest" + ".main([__file__, \"-q\", \"-p\", \"no:cacheprovider\"]))\n",
    "test_slow.py": HEAD + "    def test_one(self):\n        import time\n        time.sleep(6)\n" + FOOT,
}


def run_case(case):
    """Run one test class quietly. Returns the unittest result."""
    suite = unittest.TestLoader().loadTestsFromTestCase(case)
    return unittest.TextTestRunner(stream=io.StringIO()).run(suite)


class DirectRunReportsOnlyItsOwnFault(unittest.TestCase):
    def reds(self, *names, timeout=60):
        with tempfile.TemporaryDirectory() as folder:
            for name in names:
                Path(folder, name).write_text(SIBLINGS[name], encoding="utf-8")
            with patch.object(test_direct_run, "HERE", Path(folder)), \
                    patch.object(test_direct_run, "TIMEOUT", timeout, create=True):
                result = run_case(test_direct_run.DirectRunTests)
        return {str(test): text for test, text in result.failures + result.errors}

    def test_c598_a_failing_test_in_a_sibling_is_not_reported_as_a_main_block_fault(self):
        reds = self.reds("test_fails.py", "test_hidden.py")
        self.assertEqual(len(reds), 1, reds)                  # the file with a class after its main block, and no other
        self.assertIn("test_hidden.py", next(iter(reds)))

    def test_c598_a_pytest_file_whose_fixture_raises_is_not_reported_as_a_main_block_fault(self):
        self.assertEqual(self.reds("test_errors.py"), {})

    def test_c597_a_file_that_runs_past_the_limit_is_one_named_failure_and_the_rest_are_still_checked(self):
        reds = self.reds("test_hidden.py", "test_slow.py", timeout=2)
        self.assertEqual(sorted(name for name in SIBLINGS if any(name in red for red in reds)),
                         ["test_hidden.py", "test_slow.py"], reds)
        slow = next(text for red, text in reds.items() if "test_slow.py" in red)
        self.assertIn("did not end in 2 seconds", slow)


# What a fixed bridge prints, so that no bridge is started here: test_bridge_output.py runs the real one itself.
T = test_bridge_output.TEXT
CANNED = {"confirm": (0, "CONFIRMED on that exact line\n" + T), "lines": (0, T), "find": (0, T), "ask": (0, T),
          "copies": (0, json.dumps({"copies": [T]})), "stop": (4, T)}


def canned_bridge(self, *args):
    if args[:3] == ("lines", "a.md", "x"):
        return 2, "bridge.py INDEX status", ""
    return (*CANNED[args[0]], "")


class BridgeOutputSkipsWhereItCannotFail(unittest.TestCase):
    # The five tests that print the arrow and the long dash themselves. copies escapes them and the bad line number
    # prints none: those two always run.
    PRINTING_TESTS = 5

    def forget(self):
        for thing in list(vars(test_bridge_output).values()):
            getattr(thing, "cache_clear", lambda: None)()

    def skipped(self, encoding):
        self.forget()
        try:
            with patch.object(test_bridge_output, "pipe_encoding", lambda: encoding, create=True), \
                    patch.object(test_bridge_output.BridgeOutputTests, "run_bridge", canned_bridge):
                result = run_case(test_bridge_output.BridgeOutputTests)
        finally:
            self.forget()
        self.assertEqual(result.failures + result.errors, [])
        return len(result.skipped)

    def test_c592_a_pipe_that_holds_every_character_skips_the_tests_that_cannot_fail_there(self):
        for encoding in ("utf-8", "cp65001", "cp936"):
            with self.subTest(encoding=encoding):
                self.assertEqual(self.skipped(encoding), self.PRINTING_TESTS)

    def test_c592_a_pipe_without_the_arrow_or_without_the_long_dash_skips_nothing(self):
        # cp1252 has the long dash and no arrow; cp932 (Japanese) has the arrow and no long dash.
        for encoding in ("cp1252", "cp932"):
            with self.subTest(encoding=encoding):
                self.assertEqual(self.skipped(encoding), 0)


class CountSkipsWhereTheDiskRefusesTheName(unittest.TestCase):
    def test_c595_a_disk_that_refuses_a_name_that_is_not_utf8_is_a_skip_not_an_error(self):
        case = test_count.Count("test_real_posix_bytes_survive_and_newlines_are_excluded")
        test = type(case).test_real_posix_bytes_survive_and_newlines_are_excluded
        test = getattr(test, "__wrapped__", test)           # Windows skips it by name of system: reach the body
        case.setUp()
        self.addCleanup(case.tearDown)
        refused = OSError(errno.EILSEQ, "Illegal byte sequence")      # what APFS answers
        with patch.object(test_count.os, "fsdecode", lambda raw: raw.decode("latin-1")), \
                patch.object(Path, "write_bytes", side_effect=refused):
            with self.assertRaises(unittest.SkipTest):
                test(case)


if __name__ == "__main__":
    unittest.main()
