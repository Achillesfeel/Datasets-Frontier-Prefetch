import unittest

import direct_run

import stat
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job

CLOUD_TAG = 0x9000001A          # IO_REPARSE_TAG_CLOUD_1, as on OneDrive Files On-Demand
JUNCTION_TAG = 0xA0000003       # IO_REPARSE_TAG_MOUNT_POINT


def test_h109_cloud_reparse_point_is_not_a_link(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "project"
    root.mkdir()
    (root / "one.py").write_bytes(b"a = 1\n")
    tag = [CLOUD_TAG]
    real_lstat = Path.lstat

    def fake_lstat(self):
        info = real_lstat(self)
        attributes = getattr(info, "st_file_attributes", 0) | stat.FILE_ATTRIBUTE_REPARSE_POINT
        return types.SimpleNamespace(st_mode=info.st_mode, st_file_attributes=attributes, st_reparse_tag=tag[0])

    monkeypatch.setattr(Path, "lstat", fake_lstat)

    # A cloud placeholder is a reparse point but not a link: it must be accepted.
    assert job.checked_path(root) == root
    assert job.checked_path(root / "one.py", root) == root / "one.py"

    # A junction is still refused.
    tag[0] = JUNCTION_TAG
    with pytest.raises(ValueError, match="link or junction"):
        job.checked_path(root)
    with pytest.raises(ValueError, match="link or junction"):
        job.checked_path(root / "one.py", root)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
