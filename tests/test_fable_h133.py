import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count
import meaning_packet as mp


def test_h133_old_wide_packet_is_noted(tmp_path, monkeypatch):
    root, out, index = tmp_path / "proj", tmp_path / "packets", tmp_path / "index"
    for folder in (root, index):
        folder.mkdir()
    code = "def average(rows):\n    return sum(rows) / len(rows)"
    (root / "report.py").write_text(code + "\n", encoding="utf-8")
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("The average of the rows is wrong.\n", encoding="utf-8")
    b.write_text("The average of rows again.\n", encoding="utf-8")

    first = mp.build_all(root, [a], out, 24000, 60000)[0]
    assert first["ok"] and "note" not in first
    wide, notes = out / "wide" / "a.md", out / "wide" / "b.md"
    before = wide.read_bytes()
    notes.write_text("my own notes\n", encoding="utf-8")
    a.write_text("The average divides by zero when rows is empty.\n", encoding="utf-8")

    def check(rows, earlier=""):
        assert [r["ok"] for r in rows] == [True, True]
        assert str(wide) in rows[0].get("note", ""), "the row does not say that an old wide packet was left"
        assert rows[0]["note"].startswith(earlier)
        assert rows[1].get("note", "") == earlier          # a hand-written file is not a wide packet
        assert "divides by zero" in (out / "a.md").read_text(encoding="utf-8")
        assert wide.read_bytes() == before
        assert notes.read_text(encoding="utf-8") == "my own notes\n"

    check(mp.build_all(root, [a, b], out, 24000, 0, note="no model"), "no model")

    # The live path gives the same note.
    (index / "LIVE.json").write_text(json.dumps({"root": str(root), "card": "cpu"}), encoding="utf-8")
    monkeypatch.setattr(count, "bind_root", lambda folder, live, create=False: Path(folder))
    monkeypatch.setattr(mp, "ask_holder", lambda live, path, payload: {"changed_files": 0} if path == "/refresh"
                        else {"chunks": [["report.py", 1, 2, code]], "searched": 1})
    check(mp.build_live(root, index, [a, b], out, 24000, 0))

    # A wide packet that cannot be read never fails the row.
    real = mp.code_packet.is_packet

    def locked(path, *rest):
        if Path(path).parent.name == "wide":
            raise PermissionError("held by another program")
        return real(path, *rest)
    monkeypatch.setattr(mp.code_packet, "is_packet", locked)
    assert all(r["ok"] for r in mp.build_all(root, [a, b], out, 24000, 0))
    assert wide.read_bytes() == before


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
