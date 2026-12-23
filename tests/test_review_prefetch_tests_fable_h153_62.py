"""Tests split out of others by the review of the prefetch tests, each under the name of what it checks. Offline."""
import sys
import unittest
from pathlib import Path

import direct_run

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fable_index import run_build  # noqa: E402


def test_f155_a_reader_that_cannot_start_ends_the_build_with_its_own_error(tmp_path, monkeypatch):
    """index.py's main refuses --readers 0; a caller of build gets the pool's error, not a build that waits forever."""
    errors, saver, _ = run_build(tmp_path, monkeypatch, 0, 60, lambda text: [])
    assert [type(e) for e in errors] == [ValueError]
    assert "max_workers" in str(errors[0])      # the reader's pool said it, not some other part of build
    assert saver.add_file.call_count == 0


def test_meter_zero_prints_no_ticker_lines(tmp_path, monkeypatch):
    errors, saver, lines = run_build(tmp_path, monkeypatch, 2, 0, lambda text: [])
    assert errors == [] and saver.add_file.call_count == 1
    assert lines == 1       # only the closing line, none from the ticker


def test_meter_lines_are_counted_at_all(tmp_path, monkeypatch):
    """The check above would pass on a counter that never counts: with a meter, a slow file gets ticker lines."""
    import time
    errors, _, lines = run_build(tmp_path, monkeypatch, 2, 0.01, lambda text: time.sleep(0.3) or [])
    assert errors == [] and lines > 2


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
