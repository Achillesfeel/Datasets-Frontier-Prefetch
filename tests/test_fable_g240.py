import unittest

import direct_run

import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job


def test_g240_wrong_case_spelling_rejected(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    root, files, out = base / "project", base / "files.json", base / "job"
    root.mkdir()
    (root / "label.txt").write_bytes(b"a = 1\n")
    files.write_bytes(json.dumps(["Label.txt"]).encode())
    real_checked, real_read = job.checked_path, job.read_file

    def checked(path, base=None):
        # A case-insensitive POSIX volume: resolve() keeps the caller's spelling.
        return real_checked(path) if base is None else path

    def read(path):
        # The same volume opens the file whatever the case of the name.
        if path.name == "Label.txt":
            path = path.with_name("label.txt")
        return real_read(path)

    monkeypatch.setattr(job, "checked_path", checked)
    monkeypatch.setattr(job, "read_file", read)
    real_exists = os.path.lexists                    # and says the name is there: a Linux disk would not
    monkeypatch.setattr(job.os.path, "lexists", lambda p: real_exists(p) or Path(p).name.lower() in map(str.lower, os.listdir(Path(p).parent)))
    with pytest.raises(ValueError, match="unexpected resolved path"):
        job.build(root, files, out, 300_000)
    assert not out.exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
