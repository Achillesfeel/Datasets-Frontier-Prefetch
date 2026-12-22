import unittest

import direct_run

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_h148_unencodable_test_name(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    (root / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("Fix app.py:1\n", encoding="utf-8")
    out = tmp_path / "PREFETCH.md"
    # What os.walk gives on Linux for names in Latin-1 bytes: a lone surrogate in each path.
    hits = [(n, "import app  # " + "x" * 200) for n in range(1, 6)]
    fake = [("tests/test_caf\udce9.py", hits), ("tests/test_d\udce9j.py", hits)]
    monkeypatch.setattr(packet, "test_mentions", lambda *a, **k: list(fake))

    def clock():
        return datetime(2026, 12, 3, 21, 10, 0, tzinfo=timezone.utc)

    item = {"root": str(root), "brief": str(brief), "out": str(out), "commands": [], "span": 30,
            "tests": list(packet.DEFAULT_TESTS), "max_bytes": 24000}
    row = packet.make_packet(0, item, clock)
    assert row["ok"], row["error"]
    assert "test_caf" in out.read_text(encoding="utf-8")
    # One byte too few: a test excerpt is dropped, and its size is measured on the same name.
    small = packet.make_packet(1, {**item, "max_bytes": row["bytes"] - 1}, clock)
    assert small["ok"], small["error"]
    assert small["dropped"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
