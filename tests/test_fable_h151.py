"""H151: a packet left empty by an interrupted in-place write must not block later runs."""

import unittest

import direct_run

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_h151_interrupted_fallback_does_not_block_later_runs(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("Look at a.py:1\n", encoding="utf-8")
    out = tmp_path / "PREFETCH.md"
    args = ["--root", str(root), "--brief", str(brief), "--out", str(out)]

    def run():
        code = packet.main(args)
        return code, json.loads(capsys.readouterr().out)[0]

    def refused(src, dst):
        raise PermissionError(13, "a reader holds the old packet open")

    real_write = Path.write_bytes

    def interrupted_after(kept):
        def write(self, data):
            if self.name != out.name:
                return real_write(self, data)
            real_write(self, data[:kept])  # truncated, then stopped after this many bytes
            raise KeyboardInterrupt
        return write

    assert run()[0] == 0
    monkeypatch.setattr(packet.os, "replace", refused)
    for kept in (0, 100):
        with monkeypatch.context() as m:
            m.setattr(Path, "write_bytes", interrupted_after(kept))
            with pytest.raises(KeyboardInterrupt):
                packet.main(args)
        assert out.stat().st_size == kept
        code, row = run()  # the replace is still refused, so the in-place write runs to its end
        assert (code, row["error"]) == (0, "")
        assert packet.is_packet(out)
        assert out.stat().st_size == row["bytes"]
        assert b"x = 1" in out.read_bytes()

    out.write_bytes(b"my own notes\n")
    code, row = run()
    assert code == 1
    assert "not a packet this script wrote" in row["error"]
    assert out.read_bytes() == b"my own notes\n"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
