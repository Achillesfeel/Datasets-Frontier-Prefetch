import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_h124_close_reports_lane_json_write_failure(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    folder = tmp_path / "lane"
    (folder / "count-open").mkdir(parents=True)
    (folder / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    info = {"root": str(root), "lane": str(folder), "opened": "2026-01-01 00:00:00", "note": "", "state": "open",
            "held": False, "holder_pid": None}
    (folder / "LANE.json").write_text(json.dumps(info), encoding="utf-8")
    monkeypatch.setattr(lane, "walk", lambda r: {})

    def refuse(lane_dir, new_info):
        raise PermissionError(13, "in use by another process")      # no file name: the tool has to give it

    monkeypatch.setattr(lane, "write_lane", refuse)
    code = lane.main(["close", str(folder)])      # the current code lets the PermissionError out here
    out = json.loads(capsys.readouterr().out)
    assert code == lane.EXIT_FAILED
    assert "LANE.json" in out["error"]
    assert out["page"] == str(folder / "CLOSE.md")
    assert "holder_stopped" in out
    assert (folder / "CLOSE.md").is_file()
    assert json.loads((folder / "LANE.json").read_text(encoding="utf-8"))["state"] == "open"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
