"""X167: two runs with the same PID (two containers sharing one --vector-cache folder) must not share a temp file."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp  # noqa: E402


def test_x167_same_pid_runs_do_not_share_a_temp_file(tmp_path, monkeypatch):
    # A stand-in numpy, so the test needs no extra package: save only stacks the vectors and writes them.
    fake = types.SimpleNamespace(
        uint8=None, float32=None,
        frombuffer=lambda data, kind: types.SimpleNamespace(reshape=lambda *shape: data),
        stack=lambda rows: types.SimpleNamespace(astype=lambda kind: rows),
        savez=lambda fh, **arrays: fh.write(b"vectors"))
    monkeypatch.setitem(sys.modules, "numpy", fake)
    # Two containers have separate PID namespaces, so both runs can be PID 7.
    monkeypatch.setattr(mp.os, "getpid", lambda: 7)
    path = tmp_path / "abc.npz"
    kept = {b"k" * 16: [0.0]}
    first, second = mp.VectorCache(tmp_path), mp.VectorCache(tmp_path)
    real, temps = mp.replace_file, []

    def replace(tmp, target):
        temps.append(tmp)
        if len(temps) == 1:                   # the other run saves between this run's write and its replace
            second.save(path, kept, list(kept))
        real(tmp, target)

    monkeypatch.setattr(mp, "replace_file", replace)
    first.save(path, kept, list(kept))
    assert len(temps) == 2
    assert temps[0] != temps[1], "both runs wrote the same temp file"
    assert first.unsaved == "" and second.unsaved == ""
    assert path.read_bytes() == b"vectors"
    assert list(tmp_path.iterdir()) == [path]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
