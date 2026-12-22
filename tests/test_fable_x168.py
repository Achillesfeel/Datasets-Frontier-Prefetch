try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import os
from pathlib import Path
import sys
import time
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp  # noqa: E402


class FakeArray:
    def reshape(self, *shape):
        return self

    def astype(self, kind):
        return self


def test_x168_killed_run_temp_file_is_swept(tmp_path, monkeypatch):
    # A run ended by SIGTERM or SIGHUP runs no finally block, so its <hash>.<pid>.tmp stays in the cache folder.
    # No such signal can be delivered here, so the file such a run leaves is planted as it would be found.
    fake = types.SimpleNamespace(uint8=None, float32=None, frombuffer=lambda *a: FakeArray(),
                                 stack=lambda rows: FakeArray(), savez=lambda fh, **arrays: fh.write(b"saved"))
    monkeypatch.setitem(sys.modules, "numpy", fake)
    week_ago = time.time() - 7 * 86400
    stale = tmp_path / ("b" * 32 + ".999999.tmp")      # left by a killed run long ago
    stale.write_bytes(b"half a cache")
    os.utime(stale, (week_ago, week_ago))
    fresh = tmp_path / ("c" * 32 + ".999998.tmp")      # another run is writing this one now
    fresh.write_bytes(b"being written")
    other = tmp_path / "notes.tmp"                     # not a cache file: never touched
    other.write_bytes(b"mine")
    os.utime(other, (week_ago, week_ago))

    key = b"k" * 16
    path = tmp_path / ("a" * 32 + ".npz")
    cache = mp.VectorCache(tmp_path)
    cache.save(path, {key: [0.0]}, [key])

    assert cache.unsaved == ""
    assert path.read_bytes() == b"saved"
    assert fresh.exists()
    assert other.exists()
    assert not stale.exists(), "the temporary file of a killed run was never removed"
    assert sorted(p.name for p in tmp_path.glob("*.tmp")) == [fresh.name, other.name]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
