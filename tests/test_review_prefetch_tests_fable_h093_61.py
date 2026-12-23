"""Three guards run where they used to mislead: no hard links, a holder that cannot start, SIGINT inherited as ignored."""

import contextlib
import inspect
import os
import signal
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import pytest

import direct_run
import test_fable_h093
import test_fable_h099
import test_fable_h107


class Kept(direct_run.Capture):
    """A capsys that also remembers what the test has read from it."""

    def __init__(self):
        super().__init__()
        self.read = ""

    def readouterr(self):
        got = super().readouterr()
        self.read += got.out
        return got


def run(test, seen=None):
    """Call a test function of another file as direct_run does: its own folder, its own patches."""
    seen = seen or Kept()
    with tempfile.TemporaryDirectory(**direct_run.LEFT) as folder, pytest.MonkeyPatch.context() as patch:
        given = {"tmp_path": Path(folder), "monkeypatch": patch, "capsys": seen}
        with contextlib.redirect_stdout(seen.out), contextlib.redirect_stderr(seen.err):
            test(**{name: given[name] for name in inspect.signature(test).parameters})


class Guards(unittest.TestCase):
    def test_h093_skips_where_the_volume_cannot_be_imitated(self):
        """Hard links refused and Main.py not there: the tool was never asked, so the test must not go red."""
        def refused(src, dst):
            raise PermissionError(1, "Operation not permitted")

        real = Path.exists
        with unittest.mock.patch.object(os, "link", refused), \
                unittest.mock.patch.object(Path, "exists", lambda self: self.name != "Main.py" and real(self)):
            with self.assertRaises(unittest.SkipTest):
                run(test_fable_h093.test_h093_wrong_case_gets_disk_spelling)

    def test_h099_names_why_the_holder_did_not_start(self):
        """A holder that fails to start must show its own error, not a missing LIVE.json."""
        def broken(a):
            raise RuntimeError("the model folder is gone")

        with unittest.mock.patch.object(test_fable_h099.holder, "start", broken):
            with self.assertRaises(AssertionError) as caught:
                run(test_fable_h099.test_h099_too_large_batch_gets_400)
        self.assertIn("the model folder is gone", str(caught.exception))

    def test_h107_interrupt_arrives_when_sigint_is_inherited_ignored(self):
        """Started with SIGINT ignored, the guard must still interrupt the hand-over, or it proves nothing."""
        seen = Kept()
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            run(test_fable_h107.test_h107_batch_not_added_twice_on_ctrl_c, seen)
            self.assertIs(signal.getsignal(signal.SIGINT), signal.SIG_IGN, "the test left its own handler behind")
        finally:
            signal.signal(signal.SIGINT, old)
        self.assertIn("stopped by Ctrl-C", seen.read + seen.out.getvalue())


if __name__ == "__main__":
    unittest.main()
