import unittest

import direct_run

import hashlib
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count


class Full:
    """A file that was created but cannot be written: the disk filled or the build was killed."""
    def __init__(self, fh):
        self.fh = fh

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.fh.close()
        return False

    def write(self, data):
        raise OSError(28, "No space left on device")


def test_h069_marker_appears_complete_or_not_at_all(tmp_path, monkeypatch):
    root, index = tmp_path / "tree", tmp_path / "index"
    root.mkdir()
    marker = index / "ROOT.sha256"
    digest = hashlib.sha256(os.fsencode(root.resolve())).hexdigest().encode("ascii") + b"\n"
    real_open = Path.open

    def full_disk(self, mode="r", *args, **kwargs):
        fh = real_open(self, mode, *args, **kwargs)
        return Full(fh) if mode == "xb" else fh

    with monkeypatch.context() as m:
        m.setattr(Path, "open", full_disk)
        with pytest.raises(OSError):
            count.bind_root(root, index)
    assert not marker.exists(), "an empty marker was left behind by the failed first build"
    assert count.bind_root(root, index) == root.resolve()
    assert marker.read_bytes() == digest

    marker.unlink()

    def rival_first(self, mode="r", *args, **kwargs):
        if mode == "xb" and not marker.exists():
            marker.write_bytes(digest)             # a concurrent first build on the same root gets there first
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", rival_first)
    assert count.bind_root(root, index) == root.resolve()
    assert marker.read_bytes() == digest
    assert os.listdir(index) == ["ROOT.sha256"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
