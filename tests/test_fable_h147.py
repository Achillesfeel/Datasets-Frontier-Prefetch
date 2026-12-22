import unittest

import direct_run

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_h147_prose_labels_only_says_no_file(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    brief = tmp_path / "brief.md"
    brief.write_text("See Step:2, then call localhost:8080\n", encoding="utf-8")
    # The fault needs mentions() to return the labels, so the early 'names no file' check does not fire.
    assert packet.mentions(brief.read_text(encoding="utf-8"))
    clock = lambda: datetime(2026, 12, 3, 21, 10, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError) as caught:
        packet.build(root, brief, [], 30, list(packet.DEFAULT_TESTS), 24000, clock)
    message = str(caught.value)
    assert "()" not in message
    assert message == "the brief names no file (write each as path or path:line)"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
