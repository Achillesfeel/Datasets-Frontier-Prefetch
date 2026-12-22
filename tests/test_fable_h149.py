import unittest

import direct_run

from datetime import datetime, timezone
import importlib.util
from pathlib import Path

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/packet.py"
spec = importlib.util.spec_from_file_location("packet", script)
packet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packet)


def test_h149_excerpt_drops_are_batched(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    body = "".join(f"x = {i:06d}  " + "#" * 68 + "\n" for i in range(1, 1301))
    (root / "big.py").write_text(body, encoding="utf-8", newline="\n")
    brief = tmp_path / "brief.md"
    brief.write_text("".join(f"big.py:{20 * i}\n" for i in range(1, 61)), encoding="utf-8", newline="\n")

    calls = []
    real_render = packet.render

    def counting_render(*args, **kwargs):
        calls.append(1)
        return real_render(*args, **kwargs)

    monkeypatch.setattr(packet, "render", counting_render)
    max_bytes = 20000
    text, files, tests, dropped, warning, named = packet.build(
        root, brief, [], 5, list(packet.DEFAULT_TESTS), max_bytes,
        lambda: datetime(2026, 12, 3, 21, 10, 0, tzinfo=timezone.utc))

    assert len(text.encode("utf-8")) <= max_bytes
    assert files == ["big.py"]
    assert tests == []
    assert len(dropped) > 30  # many excerpts had to go
    assert "lines 15-25 of 1300" in text  # the first named place is kept
    # One full render per dropped excerpt is the fault; batched drops need only a few renders.
    assert len(calls) <= 10, f"{len(calls)} full renders for {len(dropped)} dropped excerpts"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
