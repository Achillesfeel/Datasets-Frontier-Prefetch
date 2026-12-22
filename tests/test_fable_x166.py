"""X166: replace_file must not retry a PermissionError outside Windows."""

import unittest

import direct_run

import importlib.util
from pathlib import Path
import sys

import pytest

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("meaning_packet", scripts / "meaning_packet.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)


def test_x166_no_retry_off_windows(tmp_path, monkeypatch):
    tmp, dst = str(tmp_path / "a.tmp"), str(tmp_path / "a.npz")   # plain strings: no Path is built while os.name is patched
    tries, sleeps = [], []

    def refuse(src, target):
        tries.append((src, target))
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(mp.os, "replace", refuse)
    monkeypatch.setattr(mp.time, "sleep", sleeps.append)

    with monkeypatch.context() as m:
        m.setattr(mp.os, "name", "posix")
        with pytest.raises(PermissionError):
            mp.replace_file(tmp, dst)
    assert len(tries) == 1, f"POSIX: os.replace was tried {len(tries)} times"
    assert sleeps == [], f"POSIX: slept {len(sleeps)} times before raising"

    tries.clear()
    with monkeypatch.context() as m:                      # Windows keeps its 20 tries
        m.setattr(mp.os, "name", "nt")
        with pytest.raises(PermissionError):
            mp.replace_file(tmp, dst)
    assert len(tries) == 20 and len(sleeps) == 19


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
