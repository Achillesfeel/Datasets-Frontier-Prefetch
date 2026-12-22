import unittest

import direct_run

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_h120_stale_live_note_named(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    box = tmp_path / "lane"
    (box / "index").mkdir(parents=True)
    (box / "count-open").mkdir()
    (box / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    # This test's own pid stands for a dead holder's pid that now belongs to another, living process.
    note = box / "index" / "LIVE.json"
    note.write_text(json.dumps({"pid": os.getpid(), "root": str(root)}), encoding="utf-8")
    info = {"root": str(root), "state": "open", "held": True, "holder_pid": os.getpid(), "opened": "x", "note": ""}
    (box / "LANE.json").write_text(json.dumps(info), encoding="utf-8")
    monkeypatch.setattr(lane, "ask_holder", lambda *a: None)     # nothing answers /stop
    monkeypatch.setattr(lane, "walk", lambda r: {})
    monkeypatch.setattr(lane, "STOP_WAIT", 0)
    code = lane.main(["close", str(box)])
    out = json.loads(capsys.readouterr().out)
    assert code == lane.EXIT_FAILED
    assert out["error"].startswith("holder has not stopped yet; lane remains open")
    assert str(note) in out["error"], "the user is never told that LIVE.json may be stale"
    assert json.loads((box / "LANE.json").read_text(encoding="utf-8"))["state"] == "open"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
