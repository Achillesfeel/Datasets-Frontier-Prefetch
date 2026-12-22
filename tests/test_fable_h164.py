import unittest

import direct_run

import argparse
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_h164_pack_error_names_rejected_packet(tmp_path):
    source = tmp_path / "packets"
    source.mkdir()
    (source / "a.md").write_text(
        q.meaning_packet.MARKER + "\n\n## Code chosen for this report, most relevant first\n\n"
        "### a.py lines 1-1\n    1  limit = 300\n", encoding="utf8")
    (source / "notes.md").mkdir()  # matches *.md but is not a regular file
    args = argparse.Namespace(root=tmp_path / "src", job=tmp_path / "job", source=source, size=4, retry=None)
    with pytest.raises(ValueError) as caught:
        q.pack(args)
    assert "notes.md" in str(caught.value)
    assert "invalid or missing input file" in str(caught.value)
    assert not args.job.exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
