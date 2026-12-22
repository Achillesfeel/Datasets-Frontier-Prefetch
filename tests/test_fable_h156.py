import unittest

import direct_run

import importlib.util
from pathlib import Path
from types import SimpleNamespace

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("prefetch", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


def test_h156_hold_measures_time_left_after_lock_wait(monkeypatch):
    clock = [2.1]

    class SlowLock:
        """Stands for a lock held by learn() during a lookup that ends at t=10."""

        def __enter__(self):
            clock[0] = 10.0
            return self

        def __exit__(self, *exc):
            return False

    limits = batch.Limits()
    limits.locks["core"] = SlowLock()
    limits.holds["core"] = (103.0, "GitHub's core rate limit is spent.")
    monkeypatch.setattr(batch, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    delay, secondary, why = limits.hold("core")

    assert secondary is False
    assert why == "GitHub's core rate limit is spent."
    # The hold ends at t=103 and the lock was acquired at t=10, so 93 s remain, not 103 - 2.1 = 100.9.
    assert delay == 93.0


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
