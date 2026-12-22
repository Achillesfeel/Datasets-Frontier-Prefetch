"""G239: only link-like reparse points are refused."""

import unittest

import direct_run

from pathlib import Path
import stat
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job

CLOUD = 0x9000001A          # IO_REPARSE_TAG_CLOUD_1, a OneDrive placeholder
JUNCTION = 0xA0000003       # IO_REPARSE_TAG_MOUNT_POINT


class Info:
    """A real lstat result that also reports a Windows reparse point with the given tag."""
    def __init__(self, real, tag):
        self.real = real
        self.st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT
        self.st_reparse_tag = tag

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_g239_non_link_reparse_point_is_accepted(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "project"
    root.mkdir()
    target = root / "one.py"
    target.write_bytes(b"a = 1\n")
    real_lstat = Path.lstat
    tag = [CLOUD]
    monkeypatch.setattr(Path, "lstat", lambda self: Info(real_lstat(self), tag[0]))

    assert job.checked_path(target, root) == target      # a cloud placeholder is not a link

    tag[0] = JUNCTION
    with pytest.raises(ValueError, match="link or junction: one.py"):
        job.checked_path(target, root)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
