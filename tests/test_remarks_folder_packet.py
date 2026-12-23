import unittest

import direct_run

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet  # noqa: E402


def test_header_says_unseen_items_are_counted_as_unreadable(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    (root / "notes.md").write_text("hello\n", encoding="utf-8")
    (root / "gone.txt").write_text("cannot be measured\n", encoding="utf-8")
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if str(path).endswith("gone.txt"):
            raise PermissionError(13, "denied", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(folder_packet.os, "lstat", lstat)
    text, facts = folder_packet.build(root, 300_000, 2_500)

    header = next(line for line in text.splitlines() if line.startswith("Could not be listed or measured"))
    assert "every count" not in header
    assert "missing from the tree, file counts and contents below" in header
    assert "counted as unreadable in the last line" in header
    assert header.endswith(": 1 (gone.txt).")

    # The totals themselves are unchanged and agree with the header.
    assert facts["files"] == 1
    assert facts["text_files"] == 1
    assert facts["shown"] == 1
    assert facts["unreadable_skipped"] == 1
    assert "1 unreadable" in text.splitlines()[-1]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
