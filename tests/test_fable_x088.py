"""X088: files that cannot be opened are named in the final build line."""

import unittest

import direct_run

import builtins
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count  # noqa: E402


def test_x088_unreadable_files_are_reported(tmp_path, monkeypatch, capsys):
    root, index = tmp_path / "tree", tmp_path / "index"
    for rel, body in {"a/one.txt": "same words here", "b/copy.txt": "same words here", "b/locked.txt": "other words 123"}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        # Simulate a POSIX mode-000 / root-owned file: lstat works, open fails with EACCES.
        if str(path).endswith("locked.txt"):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(count, "open", fake_open, raising=False)
    monkeypatch.setattr(sys, "argv", ["count.py", "build", str(root), str(index), "--threads", "1"])
    count.main()
    last = capsys.readouterr().out.strip().splitlines()[-1]

    assert last.startswith("finished | hashed 2 files")
    assert "pending hashes: 1" in last
    assert "unreadable: 1" in last
    hashed = (index / "hashes.tsv").read_text(encoding="utf-8")
    assert "locked.txt" not in hashed


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
