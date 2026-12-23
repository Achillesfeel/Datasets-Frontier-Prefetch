"""H110: a name spelled differently from its directory entry is rejected on every platform."""

import unittest

import direct_run

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"))
import job_packet as job


def test_h110_rejects_name_not_spelled_as_on_disk(tmp_path, monkeypatch):
    base = Path(tmp_path).resolve()
    root = base / "project"
    (root / "src").mkdir(parents=True)
    (root / "readme.md").write_bytes(b"hello\n")
    (root / "src" / "main.py").write_bytes(b"x = 1\n")
    # Simulate a case-insensitive volume whose resolve() keeps the typed spelling (macOS APFS):
    # the path comes back as typed and the read succeeds whatever the case.
    monkeypatch.setattr(job, "checked_path", lambda path, base=None: path)
    monkeypatch.setattr(job, "read_file", lambda path: b"x = 1\n")
    # Such a volume says the name is there, too: a Linux disk would not.
    real_exists = os.path.lexists
    monkeypatch.setattr(job.os.path, "lexists", lambda p: real_exists(p) or Path(p).name.lower() in map(str.lower, os.listdir(Path(p).parent)))

    good = job.write_job(root, ["readme.md", "src/main.py"], base / "good", 300_000)
    assert good["files"] == 2
    assert (base / "good" / "src" / "src" / "main.py").is_file()

    for i, name in enumerate(["README.MD", "SRC/main.py", "src/Main.py"]):
        out = base / f"bad{i}"
        with pytest.raises(ValueError, match="unexpected resolved path"):
            job.write_job(root, [name], out, 300_000)
        assert not out.exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
