import unittest

import direct_run

import json
import os
from pathlib import Path, PurePosixPath
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count
import meaning_packet as mp


def test_x158_live_report_in_another_spelling_is_left_out(tmp_path, monkeypatch):
    root, index = tmp_path / "proj", tmp_path / "index"
    for folder in (root / "reports", root / "app", index):
        folder.mkdir(parents=True)
    (root / "reports" / "bug.md").write_text("the gate lets a write through\n", encoding="utf-8")
    (root / "app" / "gate.py").write_text("def allow(target): return True\n", encoding="utf-8")
    (index / "LIVE.json").write_text(json.dumps({"root": str(root)}), encoding="utf-8")
    # Where letter case matters, a link stands in for the second spelling and REPORTS is a different folder.
    for alias, real in ((tmp_path / "Proj", root), (root / "Reports", root / "reports")):
        if not alias.exists():
            alias.symlink_to(real, target_is_directory=True)
    other = root / "REPORTS" / "bug.md"
    distinct = not other.exists()
    if distinct:
        other.parent.mkdir()
        other.write_text("another file\n", encoding="utf-8")

    # As on macOS: resolve() keeps the typed case, and paths are compared with their case.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    monkeypatch.setattr(Path, "is_relative_to", lambda self, top: PurePosixPath(self.as_posix()).is_relative_to(
        PurePosixPath(Path(top).as_posix())))
    monkeypatch.setattr(count, "bind_root", lambda project, live_index, create=False: Path(project))
    asked = []

    def holder(live_index, path, payload):
        if path == "/refresh":
            return {"changed_files": 0}
        asked.append(payload["max_bytes"])
        return {"searched": 3, "chunks": [["reports/bug.md", 1, 1, "the gate lets a write through"],
                                          ["REPORTS/bug.md", 1, 1, "another file"],
                                          ["app/gate.py", 1, 1, "def allow(target): return True"]]}

    monkeypatch.setattr(mp, "ask_holder", holder)
    for typed_root, typed_reports in (("proj", "proj/Reports"), ("Proj", "proj/reports")):
        out = tmp_path / ("out-" + typed_reports.replace("/", "-") + "-" + str(len(asked)))
        assert mp.main(["--live-index", str(index), "--root", str(tmp_path / typed_root),
                        "--reports-dir", str(tmp_path / typed_reports), "--out-dir", str(out)]) == 0
        packet = (out / "bug.md").read_text(encoding="utf-8")
        assert "### app/gate.py lines" in packet
        assert "### reports/bug.md lines" not in packet
        assert ("### REPORTS/bug.md lines" in packet) == distinct
        assert asked[-1] > mp.DEFAULT_MAX_BYTES    # room was asked for in place of the report's own chunks


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
