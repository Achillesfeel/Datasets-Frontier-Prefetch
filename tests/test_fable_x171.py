"""X171: write_packets must not need Path.write_text(newline=), which Python 3.9 does not have."""

import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp  # noqa: E402


def test_x171_write_packets_without_write_text_newline(tmp_path, monkeypatch):
    def write_text_39(self, data, encoding=None, errors=None):
        # Path.write_text as it is in Python 3.9: no newline parameter.
        with self.open(mode="w", encoding=encoding, errors=errors) as f:
            return f.write(data)

    monkeypatch.setattr(Path, "write_text", write_text_39)
    chunk = ("app/report.py", 1, 2, "def average(rows):\n    return sum(rows) / len(rows)")
    out = tmp_path / "out" / "r.md"
    row = mp.write_packets(out, "why is the average wrong", [chunk], 1, 24000, 0)
    assert row["ok"] is True
    data = out.read_bytes()
    assert data.startswith(mp.MARKER.encode("utf-8"))
    assert b"app/report.py lines 1-2" in data
    assert b"\r\n" not in data
    assert len(data) == row["bytes"]
    assert not list(out.parent.glob("*.tmp"))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
