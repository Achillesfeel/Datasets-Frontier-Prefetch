import unittest

import direct_run

import builtins
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_x137_lane_owned_by_another_login(tmp_path, monkeypatch, capsys):
    root, mine, fresh = tmp_path / "root", tmp_path / "lane", tmp_path / "theirs" / "new"
    root.mkdir()
    (root / "a.txt").write_text("hello\n", encoding="utf-8")
    (mine / "count-open").mkdir(parents=True)
    (mine / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    notes = mine / "LANE.json"
    notes.write_text(json.dumps({"root": str(root), "state": "open", "held": False}), encoding="utf-8")
    before = notes.read_bytes()
    real_write, real_mkdir = Path.write_text, Path.mkdir

    # What POSIX does when the lane (755) and its files (644) belong to the first login.
    def denied(path):
        raise PermissionError(13, "Permission denied", str(path))

    def fake_open(file, *args, **kw):
        return denied(file) if Path(file).name == "open.lock" else builtins.open(file, *args, **kw)

    def fake_write(self, *args, **kw):
        return denied(self) if self.name.startswith("LANE.json.") and self.name.endswith(".tmp") else real_write(self, *args, **kw)

    def fake_mkdir(self, *args, **kw):
        return denied(self) if self == fresh else real_mkdir(self, *args, **kw)

    monkeypatch.setattr(lane, "open", fake_open, raising=False)
    monkeypatch.setattr(Path, "write_text", fake_write)
    monkeypatch.setattr(Path, "mkdir", fake_mkdir)

    def run(*argv):
        code = lane.main([str(a) for a in argv])
        return code, json.loads(capsys.readouterr().out)

    # close, with a page this login can write
    code, out = run("close", mine, "--page", tmp_path / "page.md")
    assert code == lane.EXIT_FAILED
    assert "LANE.json" in out["error"]
    assert notes.read_bytes() == before

    # open: the lock file is refused, then the lane folder itself
    for folder, name in ((mine, "open.lock"), (fresh, "new")):
        code, out = run("open", root, folder, "--model", tmp_path / "no-model")
        assert code == lane.EXIT_FAILED
        assert "Permission denied" in out["error"] and name in out["error"]
        assert out["lane"] == str(folder)
    assert notes.read_bytes() == before
    assert not fresh.exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
