import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import bridge


def test_h068_ask_out_lone_surrogate(tmp_path, monkeypatch):
    # The holder's JSON carried a \udc80 escape, so the packet holds a lone surrogate after json.loads.
    packet = "before \udc80 after\n"
    monkeypatch.setattr(bridge, "call", lambda index, path, payload: {"packet": packet, "files": 1})
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    out = tmp_path / "p.md"
    code = bridge.main([str(tmp_path), "ask", "plain words", "--out", str(out)])
    assert code == 0, "a valid ask --out command must not be reported as bad usage"
    assert out.read_bytes() == b"before ? after\n"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
