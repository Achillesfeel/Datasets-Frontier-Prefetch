import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import bridge


def test_g238_holder_answer_not_usage(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("PREFETCH_LIVE", raising=False)
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    # a holder of another version: rows of three values, not (n, s)
    monkeypatch.setattr(bridge, "call", lambda index, path, payload: {"note": "ok", "lines": [[3, "text", "extra"]]})

    code = bridge.main([str(tmp_path), "lines", "a.md", "1", "5"])
    out = capsys.readouterr().out
    assert code == 4, f"a malformed holder answer was reported as exit {code}"
    assert "unexpected answer from the holder" in out
    assert "bridge.py INDEX status" not in out      # the usage text must not hide the cause

    # a mistyped number is still bad usage: usage text, exit 2
    code = bridge.main([str(tmp_path), "lines", "a.md", "one", "5"])
    out = capsys.readouterr().out
    assert code == 2
    assert "bridge.py INDEX status" in out


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
