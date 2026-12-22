import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_h122_close_after_lost_stop_reply(tmp_path, monkeypatch, capsys):
    root, lane_dir = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    (lane_dir / "index").mkdir(parents=True)
    (lane_dir / "count-open").mkdir()
    (lane_dir / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    note = lane_dir / "index" / "LIVE.json"
    note.write_text(json.dumps({"root": str(root), "pid": 4322}), encoding="utf-8")
    info = {"root": str(root), "lane": str(lane_dir), "opened": "2026-01-01 00:00:00", "note": "", "state": "open",
            "held": True, "holder_pid": 4321, "closed": None}
    (lane_dir / "LANE.json").write_text(json.dumps(info), encoding="utf-8")

    def stop_without_reply(lane_path, path, payload):
        # The holder takes /stop, removes LIVE.json and exits, but its reply never arrives.
        assert path == "/stop"
        note.unlink()
        return None

    monkeypatch.setattr(lane, "ask_holder", stop_without_reply)
    monkeypatch.setattr(lane, "has_ended", lambda pid, seen: True)
    monkeypatch.setattr(lane, "wait_for_keeper", lambda *args, **kw: True)
    monkeypatch.setattr(lane, "walk", lambda r: {})

    code = lane.main(["close", str(lane_dir)])
    out = json.loads(capsys.readouterr().out)

    assert "left LIVE.json behind" not in out.get("error", "")
    assert code == lane.EXIT_OK
    assert out["state"] == "closed" and out["holder_stopped"] is True
    assert json.loads((lane_dir / "LANE.json").read_text(encoding="utf-8"))["state"] == "closed"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
