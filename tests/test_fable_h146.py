"""H146: a file that cannot be read or stat'ed must not fail the packet for the other files a brief names."""

import unittest

import direct_run

from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet

FIXED = datetime(2026, 12, 3, 21, 10, 0, tzinfo=timezone.utc)


def test_h146_unreadable_files_are_left_out(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    for name in ("utils.py", "locked.py", "nostat.py"):
        (root / "src" / name).write_text("def helper():\n    return 1\n", encoding="utf-8")
    for name in ("test_ok.py", "test_locked.py", "test_nostat.py"):
        (root / "tests" / name).write_text("import utils\n", encoding="utf-8")

    def deny(method, names):
        real = getattr(Path, method)

        def fake(self, *args, **kwargs):
            if self.name in names:
                raise PermissionError(13, "Permission denied")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, method, fake)

    deny("read_bytes", ("locked.py", "test_locked.py"))
    deny("is_file", ("nostat.py", "test_nostat.py"))
    deny("stat", ("nostat.py", "test_nostat.py"))

    brief = tmp_path / "brief.md"
    out = tmp_path / "PREFETCH.md"
    item = {"root": str(root), "brief": str(brief), "out": "", "commands": [], "span": 30,
            "max_bytes": 24000, "tests": list(packet.DEFAULT_TESTS)}
    for batch in (None, packet.Batch()):
        for others in ((), ("src/locked.py",), ("src/nostat.py",)):
            brief.write_text("\n".join(("src/utils.py",) + others) + "\n", encoding="utf-8")
            row = packet.make_packet(0, item, lambda: FIXED, batch)
            assert row["error"] == ""
            assert row["ok"] is True
            assert row["files"] == ["src/utils.py"]
            assert row["tests"] == ["tests/test_ok.py"]
            text = out.read_text(encoding="utf-8")
            for name in others:
                assert f"- `{name}`: cannot be read (Permission denied)" in text

        brief.write_text("src/locked.py\n", encoding="utf-8")  # nothing readable is still a failure
        row = packet.make_packet(0, item, lambda: FIXED, batch)
        assert row["ok"] is False
        assert "`src/locked.py`: cannot be read (Permission denied)" in row["error"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
