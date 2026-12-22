"""X199: packet discovery must not depend on the platform's glob case rules or trip on AppleDouble sidecars."""

import unittest

import direct_run

import argparse
import fnmatch
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"skills/datasets-frontier-prefetch/scripts"))
import questions as q


def posix_glob(self, pattern, **kwargs):
    """Match names case-sensitively, as pathlib does on Linux and macOS."""
    return (p for p in self.iterdir() if fnmatch.fnmatchcase(p.name, pattern))


def test_x199_mixed_case_and_sidecar(tmp_path, monkeypatch):
    source = tmp_path/"packets"
    source.mkdir()
    body = q.meaning_packet.MARKER+"\n\n## Code chosen for this report, most relevant first\n\n### a.py lines 1-1\n    1  limit = 300\n"
    (source/"a.md").write_text(body, encoding="utf8")
    (source/"B.MD").write_text(body, encoding="utf8")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "glob", posix_glob)
        first = argparse.Namespace(source=source, job=tmp_path/"job1", size=4, retry=None)
        info, code = q.pack(first)
    assert code == 0
    assert info["questions"] == 2, "upper-case .MD packet was skipped under POSIX matching"
    manifest = json.loads((first.job/"manifest.json").read_text(encoding="utf8"))
    assert [t["packet"] for t in manifest["batch-0001"]] == ["B.MD", "a.md"]

    # macOS writes a binary AppleDouble sidecar next to each file on exFAT, FAT and SMB volumes.
    (source/"._a.md").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X\xff\xfe\x00")
    second = argparse.Namespace(source=source, job=tmp_path/"job2", size=4, retry=None)
    info, code = q.pack(second)
    assert (code, info["questions"]) == (0, 2)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
