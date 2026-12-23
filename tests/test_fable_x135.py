import unittest

import direct_run

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job


class PosixOs:
    """The os module as job_packet sees it on Linux or macOS; pathlib and tempfile keep the real one."""
    name = "posix"

    def __getattr__(self, key):
        return getattr(os, key)


def test_x135_out_made_after_check_is_not_replaced(tmp_path, monkeypatch):
    real_rename = Path.rename

    def posix_rename(self, target):
        # POSIX rename() silently replaces an existing empty directory.
        target = Path(target)
        if target.is_dir() and not any(target.iterdir()):
            target.rmdir()
        return real_rename(self, target)

    monkeypatch.setattr(job, "os", PosixOs())
    monkeypatch.setattr(Path, "rename", posix_rename)
    base = tmp_path.resolve()
    root, out = base / "project", base / "job"
    root.mkdir()
    (root / "one.py").write_bytes(b"a = 1\n")

    # OUT appears as an empty folder after build() checked that it did not exist.
    out.mkdir()
    with pytest.raises(FileExistsError):
        job.write_job(root, ["one.py"], out, 300_000)
    assert out.is_dir() and not any(out.iterdir())
    assert sorted(p.name for p in base.iterdir()) == ["job", "project"]   # no staging folder left, under any name

    # A new OUT still works under the same POSIX conditions.
    out.rmdir()
    result = job.write_job(root, ["one.py"], out, 300_000)
    assert result["files"] == 1
    assert (out / "packet.md").is_file() and (out / "src" / "one.py").read_bytes() == b"a = 1\n"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
