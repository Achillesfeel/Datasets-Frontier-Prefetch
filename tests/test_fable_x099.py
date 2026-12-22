import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet as fp


def test_x099_appledouble_twin_is_not_a_text_file(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_text("hello\n", encoding="utf-8", newline="\n")
    # The AppleDouble twin macOS writes beside notes.md on exFAT, SMB and in zips.
    (root / "._notes.md").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"Mac OS X        " + b"\x00" * 64)
    # A real text file that only shares the prefix must still be shown.
    (root / "._plain.md").write_text("real text\n", encoding="utf-8", newline="\n")
    text, facts = fp.build(root, 300000, 2500)
    assert facts["text_files"] == 2
    assert facts["binary_skipped"] == 0
    assert facts["shown"] == 2
    assert "(Shown: all 2 text files.)" in text
    assert "real text" in text
    assert facts["files"] == 3


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
