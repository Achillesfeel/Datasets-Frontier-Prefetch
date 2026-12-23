"""H085: a model reload inside Held.embed must be visible to the watchdog (stalled()), as an embedding is."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import importlib.util
import sys
import threading
import time
import types
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"


def load_holder(monkeypatch):
    # Stand-ins for the holder's sibling modules, so no model, card or index is needed. Removed again after the test.
    for name in ("count", "embed", "index", "meaning_packet", "reservation", "save"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    spec = importlib.util.spec_from_file_location("holder_h085", SCRIPTS / "holder.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_h085_model_load_is_seen_by_watchdog(monkeypatch):
    holder = load_holder(monkeypatch)
    held = object.__new__(holder.Held)
    held.model, held.max_tokens = "model-dir", 128
    held.gpu_lock, held.gpu, held.device = threading.Lock(), None, None
    held.gpu_load_seconds, held.gpu_used, held.embedding = [], 0.0, None
    during_load, during_embed = [], []
    # A clock that moves on at every reading: the real one can give two equal readings, which would hide a start not renewed.
    ticks = iter(range(1, 10**6))
    monkeypatch.setattr(holder, "time", types.SimpleNamespace(monotonic=lambda: float(next(ticks)), perf_counter=time.perf_counter))

    class FakeGpu:
        device = "cpu"

        def __init__(self, model, **kw):
            # What the watchdog would read while the load is running (a negative base: already past the allowance).
            during_load.append((held.embedding, held.stalled(-1000.0, 0.0)))

        def embed(self, texts):
            during_embed.append(held.embedding)
            return [[0.0] for _ in texts]

    monkeypatch.setattr(holder.gpu, "Gpu", FakeGpu, raising=False)
    out = held.embed(["a", "b"])

    assert len(out) == 2 and held.gpu_load_seconds
    marker, (over, n) = during_load[0]
    assert marker is not None, "the load ran with self.embedding unset, so a stuck load is invisible to stalled()"
    assert over > 0 and n == 2
    assert during_embed[0] is not None and during_embed[0][1] == 2
    assert during_embed[0][0] > marker[0]           # the clock is started again for the embedding itself
    assert held.embedding is None                   # cleared when done
    assert held.stalled(-1000.0, 0.0) == (0, 0)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
