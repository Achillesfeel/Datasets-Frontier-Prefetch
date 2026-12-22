import unittest

import direct_run

import sys
import threading
import time as real_time
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


def test_x114_refresh_age_counts_time_asleep(tmp_path, monkeypatch):
    # Simulates macOS/Linux sleep: the monotonic clock stands still while the wall clock moves on.
    clock = {"mono": 1000.0, "wall": 1_700_000_000.0}
    fake = types.SimpleNamespace(monotonic=lambda: clock["mono"], time=lambda: clock["wall"],
                                 perf_counter=real_time.perf_counter, strftime=real_time.strftime,
                                 sleep=lambda s: None)
    monkeypatch.setattr(holder, "time", fake)
    monkeypatch.setattr(holder.count, "walk", lambda *a, **k: iter(()))

    h = holder.Held.__new__(holder.Held)
    h.root = tmp_path
    h.lock, h.refresh_lock = threading.RLock(), threading.Lock()
    h.saver = types.SimpleNamespace(remove_files=lambda gone: None)
    h.files, h.where, h.small = {}, {}, {}
    h.hashes, h.texts = [], []
    h.vec = np.empty((0, 4), dtype=np.float32)
    h.asked, h.refreshing, h.last_refresh, h.refreshed_at = 0, False, None, None
    h.device, h.gpu = "cpu", None
    h.gpu_load_seconds, h.gpu_releases, h.gpu_used = [], 0, clock["mono"]
    h.keeper_error = h.card_keeper_error = None

    out = h.refresh()
    assert out["changed_files"] == 0

    # One minute awake, then eight hours asleep: only the wall clock sees the eight hours.
    clock["mono"] += 60
    clock["wall"] += 60 + 8 * 3600
    assert h.status()["last_refresh_age_seconds"] == 60 + 8 * 3600


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
