import unittest

import direct_run

import errno
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet


def test_x096_unlistable_root_fails(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_text("hello\n", encoding="utf-8")
    out_dir = tmp_path / "packets"
    real_scandir = os.scandir

    def fake_scandir(path="."):
        # Simulates macOS privacy protection: is_dir() passes, listing the folder fails with EPERM.
        if os.fspath(path) == str(root):
            raise PermissionError(errno.EPERM, "Operation not permitted", str(root))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", fake_scandir)
    code = folder_packet.main(["--out-dir", str(out_dir), "--jsonl", str(root)])
    monkeypatch.undo()
    row = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert row["ok"] is False, row
    assert "cannot list" in row["error"]
    assert code == 1
    assert not (out_dir / "proj.md").exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
