import unittest

import direct_run

import argparse
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_x200_pack_names_rejected_symlink(tmp_path, monkeypatch):
    source = tmp_path / "packets"
    source.mkdir()
    body = (q.meaning_packet.MARKER + "\n\n## Code chosen for this report, most relevant first\n\n"
            "### a.py lines 1-1\n    1  limit = 300\n")
    (source / "a.md").write_text(body, encoding="utf8")
    (source / "linked.md").write_text(body, encoding="utf8")
    # Simulate a POSIX symlinked packet (ln -s ../wide/linked.md packets/linked.md) without needing symlink rights.
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "linked.md" or real(self))
    args = argparse.Namespace(source=source, job=tmp_path / "job", size=4, retry=None)
    with pytest.raises(ValueError) as caught:
        q.pack(args)
    message = str(caught.value)
    assert "invalid or missing input file" in message
    assert "linked.md" in message
    assert not (tmp_path / "job").exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
