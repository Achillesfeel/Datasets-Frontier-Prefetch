try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import errno
import os
from pathlib import Path
import sys
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count


def test_x083_nfs_exclusive_lock_needs_writable_marker(tmp_path, monkeypatch):
    out = tmp_path / "index"
    out.mkdir()
    marker = out / "ROOT.sha256"
    text = b"0" * 64 + b"\n"
    marker.write_bytes(text)
    held = []

    def flock(fh, flags):
        # Linux NFS: flock is emulated with fcntl locks, so LOCK_EX needs a descriptor open for writing.
        if not fh.writable():
            raise OSError(errno.EBADF, "Bad file descriptor")
        if held:
            raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
        held.append(fh)

    fake = types.SimpleNamespace(flock=flock, LOCK_EX=2, LOCK_NB=4)
    monkeypatch.setitem(sys.modules, "fcntl", fake)
    monkeypatch.setattr(os, "name", "posix")
    try:
        with count.only_build(out):
            with pytest.raises(ValueError, match="another build"):
                with count.only_build(out):
                    pass
    finally:
        monkeypatch.undo()
    assert len(held) == 1
    assert marker.read_bytes() == text


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
