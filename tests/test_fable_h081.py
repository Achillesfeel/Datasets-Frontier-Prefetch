import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet as fp


def test_h081_unreadable_output_gives_failed_row(tmp_path, monkeypatch, capsys):
    for name in ("a", "b", "c"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "notes.md").write_text("hello\n", encoding="utf-8")
    out_dir = tmp_path / "packets"
    out_dir.mkdir()
    blocked = out_dir / "b.md"
    blocked.write_text("locked by another process\n", encoding="utf-8")
    real = fp.packet.is_packet

    def is_packet(path, marker):
        # Simulates an output file that exists but cannot be opened (no read permission, or locked).
        if Path(path).name == "b.md":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, marker)

    monkeypatch.setattr(fp.packet, "is_packet", is_packet)
    code = fp.main(["--out-dir", str(out_dir), str(tmp_path / "a"), str(tmp_path / "b"), str(tmp_path / "c")])
    rows = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [r["ok"] for r in rows] == [True, False, True]
    assert rows[1]["error"]
    assert blocked.read_text(encoding="utf-8") == "locked by another process\n"
    assert (out_dir / "a.md").exists() and (out_dir / "c.md").exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
