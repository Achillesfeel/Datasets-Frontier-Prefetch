import unittest

import direct_run

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_x188_brief_named_prefetch_md_gets_clear_refusal(tmp_path):
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    brief = tmp_path / "prefetch.md"
    content = "Fix the bug in app.py:1\n"
    brief.write_text(content, encoding="utf-8")
    default_out = tmp_path / "PREFETCH.md"
    # On a case-insensitive volume (Windows, default macOS) PREFETCH.md already is the brief.
    # On a case-sensitive one, a hard link gives the same condition: two names, one file.
    if not default_out.exists():
        os.link(brief, default_out)
    assert default_out.samefile(brief)

    item = {"root": str(tmp_path), "brief": str(brief), "out": "", "commands": [], "span": 30,
            "max_bytes": 24000, "tests": list(packet.DEFAULT_TESTS)}
    row = packet.make_packet(0, item, lambda: datetime(2026, 12, 3, 21, 10, tzinfo=timezone.utc))

    assert row["ok"] is False
    assert "it is the brief itself" in row["error"], row["error"]
    assert "--out" in row["error"]
    assert "not a packet this script wrote" not in row["error"]
    assert brief.read_text(encoding="utf-8") == content


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
