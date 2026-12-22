import unittest

import direct_run

import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job


def test_x133_case_mismatch_rejected_when_resolve_keeps_spelling(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    root, files, out = base / "project", base / "files.json", base / "job"
    (root / "src").mkdir(parents=True)
    (root / "src" / "Main.py").write_bytes(b"a = 1\n")
    if not (root / "src" / "main.py").exists():
        pytest.skip("needs a volume that ignores case")
    # POSIX resolve() follows links but never returns the on-disk spelling; simulate that on Windows.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))

    files.write_bytes(json.dumps(["src/main.py"]).encode())
    with pytest.raises(ValueError, match="unexpected resolved path"):
        job.build(root, files, out, 300_000)
    assert not out.exists()

    files.write_bytes(json.dumps(["src/Main.py"]).encode())
    result = job.build(root, files, out, 300_000)
    assert result["files"] == 1
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert list(manifest["files"]) == ["src/Main.py"]
    assert os.listdir(out / "src" / "src") == ["Main.py"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
