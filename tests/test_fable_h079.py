"""H079: a directory whose link status cannot be checked must be named, not silently dropped."""

import unittest

import direct_run

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet as fp


class FakePath:
    """os.path as it was before Python 3.12: no isjunction."""
    def __getattr__(self, name):
        if name == "isjunction":
            raise AttributeError(name)
        return getattr(os.path, name)


class FakeOs:
    """Windows, where lstat on the directory named 'locked' is denied."""
    name = "nt"
    path = FakePath()

    def __getattr__(self, name):
        return getattr(os, name)

    def lstat(self, path):
        if os.path.basename(path) == "locked":
            raise PermissionError(13, "Access is denied", str(path))
        return os.lstat(path)


def test_h079_unchecked_directory_is_named_unseen(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "locked").mkdir(parents=True)
    (root / "a.md").write_text("note\n", encoding="utf-8")
    (root / "locked" / "b.md").write_text("hidden\n", encoding="utf-8")
    monkeypatch.setattr(fp, "os", FakeOs())

    unseen = []
    texts, count, size, kinds, secrets = fp.scan(root, unseen=unseen)
    assert [t[0] for t in texts] == ["a.md"]      # still not walked: it might be a junction
    assert unseen == ["locked"]                   # but it is named, not lost

    text, facts = fp.build(root, fp.DEFAULT_MAX_BYTES, fp.DEFAULT_HEAD)
    assert facts["unreadable_skipped"] == 1
    assert "Could not be listed or measured" in text and "locked" in text


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
