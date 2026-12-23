"""X210: on macOS the shard and manifest writes must ask for F_FULLFSYNC, not only fsync."""

import unittest

import direct_run

import os
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import numpy as np
import save


def run(folder):
    s = save.Saver(folder, "model", 8)
    s.add(["a", "b"], [np.zeros(4), np.ones(4)], ["x", "y"])
    s.close()                                        # one shard (three files) and the manifest
    assert (folder / "manifest.json").is_file()


def test_x210_full_fsync_on_macos(tmp_path, monkeypatch):
    full, plain, real = [], [], os.fsync

    def fake_fcntl(fd, op):
        os.fstat(fd)                                 # the file is still open
        full.append(op)
        return 0

    def counted(fd):
        plain.append(fd)
        real(fd)

    # stand in for macOS: a fcntl module that has F_FULLFSYNC (there is none on Windows or Linux)
    mac = types.SimpleNamespace(F_FULLFSYNC=51, fcntl=fake_fcntl, LOCK_EX=2, LOCK_NB=4, flock=lambda fd, op: None)
    monkeypatch.setattr(save, "fcntl", mac, raising=False)
    monkeypatch.setattr(save.os, "fsync", counted)
    run(tmp_path / "a")
    assert len(full) >= 4, "shard files and manifest were not flushed with F_FULLFSYNC"
    assert set(full) == {51}
    assert not plain, "plain fsync used although F_FULLFSYNC worked"

    def refused(fd, op):
        raise OSError(25, "not supported here")

    # a file system that refuses it: fall back to fsync, do not fail the save
    monkeypatch.setattr(save, "fcntl", types.SimpleNamespace(F_FULLFSYNC=51, fcntl=refused, LOCK_EX=2, LOCK_NB=4, flock=lambda fd, op: None), raising=False)
    run(tmp_path / "b")
    assert len(plain) >= 4


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
