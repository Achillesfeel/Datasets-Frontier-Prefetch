import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_h123_close_when_keeper_cannot_be_seen(tmp_path, monkeypatch, capsys):
    root, folder = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    (folder / "index").mkdir(parents=True)
    info = {"root": str(root), "lane": str(folder), "opened": "2026-01-01 00:00:00", "note": "", "state": "open",
            "held": True, "holder_pid": 4321, "closed": None}
    (folder / "LANE.json").write_text(json.dumps(info), encoding="utf-8")
    lane.live_note(folder).write_text(json.dumps({"root": str(root), "pid": 4321}), encoding="utf-8")

    def stop(lane_dir, path, payload):
        # the holder answers /stop and removes its LIVE.json on the way out
        assert path == "/stop"
        lane.live_note(lane_dir).unlink()
        return {"stopping": True}

    def no_changes(lane_dir, info, refresh=True):
        return {"counts": {"added": 0, "changed": 0, "deleted": 0}, "added": [], "changed": [], "deleted": []}

    monkeypatch.setattr(lane, "ask_holder", stop)
    monkeypatch.setattr(lane, "changes", no_changes)
    # Windows does not let this login look at the keeper: neither gone nor still there
    monkeypatch.setattr(lane, "wait_for_keeper", lambda pid, seen=None, wait=5000: None)

    code = lane.main(["close", str(folder)])
    out = json.loads(capsys.readouterr().out)

    assert code == lane.EXIT_OK, out
    assert out["state"] == "closed"
    assert out["holder_stopped"] is None
    saved = json.loads((folder / "LANE.json").read_text(encoding="utf-8"))
    assert saved["state"] == "closed"
    assert saved["holder_stopped"] is None


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
