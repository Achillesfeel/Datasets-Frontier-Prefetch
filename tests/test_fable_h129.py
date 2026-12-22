import unittest

import direct_run

import contextlib
from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_h129_probe_clock_and_rows(monkeypatch):
    """A coarse time.time() that does not move during the pass, and a device that takes 1/1024 s per row computed.
    Both devices then run at 1024 chunks a second, and the probe must say so for each."""
    clock = {"rows": 0}

    class FakeEmbedder:
        fell_back = False

        def __init__(self, given, device, batch=mp.DEFAULT_BATCH, pool="cls"):
            self.device, self.budget = device, mp.budget_for(batch)

        def embed(self, texts):
            # The rows the real embed computes: a card pads every call to budget // length rows.
            for length, where in mp.plan([122] * len(texts), self.budget):
                clock["rows"] += len(where) if self.device == "cpu" else max(1, self.budget // length)

    fake_time = types.SimpleNamespace(time=lambda: 1000.0, perf_counter=lambda: clock["rows"] / 1024,
                                      sleep=lambda seconds: None)
    monkeypatch.setattr(mp, "time", fake_time)
    monkeypatch.setattr(mp, "Embedder", FakeEmbedder)
    monkeypatch.setattr(mp, "quiet", contextlib.nullcontext)
    assert mp.time_device(None, "cpu", "cls") == 1024.0
    assert mp.time_device(None, "dml:0", "cls") == 1024.0


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
