import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_h137_failed_row_leaves_no_old_packet(tmp_path):
    root, reports, out = tmp_path / "proj", tmp_path / "reports", tmp_path / "out"
    (root / "app").mkdir(parents=True)
    (root / "app" / "report.py").write_text(
        "def average(rows):\n    total = sum(r['n'] for r in rows)\n    return total / len(rows)\n",
        encoding="utf-8", newline="\n")
    reports.mkdir()
    (reports / "a.md").write_text("where is the average of rows computed\n", encoding="utf-8")
    argv = ["--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out),
            "--wide-bytes", "60000", "--keywords-only"]
    assert mp.main(argv) == 0
    assert (out / "a.md").is_file() and (out / "wide" / "a.md").is_file()

    # Run 2: a.md is now empty, and b.md's output path holds a file that is not a meaning packet.
    (reports / "a.md").write_text("", encoding="utf-8")
    (reports / "b.md").write_text("where is the average of rows computed\n", encoding="utf-8")
    (out / "b.md").write_text("my own notes\n", encoding="utf-8")
    assert mp.main(argv) == 1
    assert not (out / "a.md").exists(), "the packet of run 1 is still there for a failed report"
    assert not (out / "wide" / "a.md").exists(), "the wide packet of run 1 is still there for a failed report"
    assert (out / "b.md").read_text(encoding="utf-8") == "my own notes\n"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
