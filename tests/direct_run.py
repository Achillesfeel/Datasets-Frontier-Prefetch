"""Lets `python tests/<file>.py` and unittest run test functions that take pytest's tmp_path, monkeypatch and capsys."""
import contextlib
import inspect
import io
import sys
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path

Captured = namedtuple("Captured", "out err")       # as pytest's: by name or unpacked


# An index whose last write failed keeps its writer lock until the process ends, so Windows cannot delete its folder yet.
LEFT = {"ignore_cleanup_errors": True} if sys.version_info >= (3, 10) else {}


class Capture:
    """Stands in for pytest's capsys: what the test printed since the last read."""

    def __init__(self):
        self.out, self.err = io.StringIO(), io.StringIO()

    def readouterr(self):
        got = Captured(self.out.getvalue(), self.err.getvalue())
        for stream in (self.out, self.err):
            stream.seek(0)
            stream.truncate()
        return got


def loader(module, skip=None):
    """A unittest load_tests hook for a module: every test_ function, each with its own folder and its own patches."""
    def case(test):
        def run():
            if skip:
                raise unittest.SkipTest(skip)
            import pytest
            seen = Capture()
            with tempfile.TemporaryDirectory(**LEFT) as folder, pytest.MonkeyPatch.context() as patch:
                given = {"tmp_path": Path(folder), "monkeypatch": patch, "capsys": seen}
                wanted = inspect.signature(test).parameters
                if "capsys" in wanted:
                    with contextlib.redirect_stdout(seen.out), contextlib.redirect_stderr(seen.err):
                        test(**{name: given[name] for name in wanted})
                else:
                    test(**{name: given[name] for name in wanted})
        return unittest.FunctionTestCase(run, description=test.__name__)

    def load_tests(loader, tests, pattern):
        tests.addTests(case(f) for name, f in list(module.items()) if name.startswith("test_") and inspect.isfunction(f))
        return tests
    return load_tests
