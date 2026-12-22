import unittest

import direct_run

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_x202_pack_works_without_write_text_newline(tmp_path, monkeypatch):
    source = tmp_path / "packets"
    source.mkdir()
    body = (q.meaning_packet.MARKER + "\n\n## Code chosen for this report, most relevant first\n\n"
            "### a.py lines 1-1\n    1  limit = 300\n")
    (source / "a.md").write_bytes(body.encode("utf8"))

    def write_text_py39(self, data, encoding=None, errors=None):
        # Python 3.9 signature: no newline parameter, as on macOS /usr/bin/python3 (3.9.6).
        with open(self, "w", encoding=encoding, errors=errors) as handle:
            return handle.write(data)

    monkeypatch.setattr(Path, "write_text", write_text_py39)
    args = argparse.Namespace(source=source, job=tmp_path / "job", size=4, retry=None)
    info, code = q.pack(args)
    assert (code, info["questions"], info["packets"]) == (0, 1, 1)
    written = (args.job / "in" / "batch-0001.md").read_bytes()
    assert written == ("QUESTION 1\n" + body).encode("utf8")
    assert b"\r" not in written


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
