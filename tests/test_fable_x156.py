import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def old_write_text(self, data, encoding=None, errors=None):
    """Path.write_text as it was before Python 3.10: no newline keyword."""
    with self.open("w", encoding=encoding, errors=errors) as fh:
        return fh.write(data)


def test_x156_close_without_newline_keyword(tmp_path, monkeypatch, capsys):
    root, folder = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    (folder / "count-open").mkdir(parents=True)
    with open(folder / "count-open" / "files.tsv", "w", encoding="utf-8") as fh:
        fh.write("")
    info = {"root": str(root), "state": "open", "held": False, "opened": "2026-01-01 00:00:00", "note": "a run"}
    with open(folder / "LANE.json", "w", encoding="utf-8") as fh:
        fh.write(json.dumps(info))
    monkeypatch.setattr(lane, "walk", lambda r: {"a.txt": (1, 1)})
    monkeypatch.setattr(Path, "write_text", old_write_text)      # the Python 3.8 and 3.9 signature

    code = lane.main(["close", str(folder)])

    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["state"] == "closed"
    body = (folder / "CLOSE.md").read_bytes()
    assert b"- a.txt" in body
    assert b"\r" not in body
    with open(folder / "LANE.json", encoding="utf-8") as fh:
        assert json.load(fh)["state"] == "closed"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
