import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet


def test_x104_packet_written_without_write_text_newline(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_bytes(b"hello\nworld\n")

    def write_text_39(self, data, encoding=None, errors=None):
        # The Python 3.9 signature: no newline keyword, as on stock macOS python3.
        with self.open("w", encoding=encoding, errors=errors) as f:
            return f.write(data)

    monkeypatch.setattr(Path, "write_text", write_text_39)
    out_dir = tmp_path / "packets"
    code = folder_packet.main(["--out-dir", str(out_dir), str(root)])
    rows = json.loads(capsys.readouterr().out)
    assert code == 0
    assert rows[0]["ok"] is True
    data = (out_dir / "proj.md").read_bytes()
    assert data.startswith(folder_packet.MARKER.encode("utf-8"))
    assert b"hello\nworld" in data
    assert b"\r" not in data
    assert rows[0]["bytes"] == len(data)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
