"""H075: --meter 0 must print no progress lines during a build."""

import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count  # noqa: E402


def test_h075_meter_zero_prints_no_progress(tmp_path, monkeypatch, capsys):
    root, index = tmp_path / "tree", tmp_path / "index"
    root.mkdir()
    for name in ("one.txt", "two.txt", "three.txt"):
        (root / name).write_text("same words here", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["count.py", "build", str(root), str(index), "--threads", "1", "--meter", "0"])
    count.main()
    out = capsys.readouterr().out
    assert "finished | hashed 3 files" in out
    progress = [line for line in out.splitlines() if line.rstrip().endswith("readers")]
    assert progress == [], f"--meter 0 still printed progress lines: {progress}"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
