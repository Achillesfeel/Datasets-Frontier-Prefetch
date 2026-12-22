import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import bridge


def test_h067_out_write_error_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    monkeypatch.setattr(bridge, "call", lambda index, path, payload: {"packet": "a\nb\n", "bytes": 4})

    # An --out path that cannot be written: a one-line note and exit 2, not a traceback.
    bad = tmp_path / "no_such_dir" / "packet.md"
    code = bridge.main([str(tmp_path), "ask", "plain words", "--out", str(bad)])
    printed = capsys.readouterr().out
    assert code == 2
    assert "--out" in printed and "packet.md" in printed
    assert not bad.exists()

    # A writable path still gets the packet with LF line endings and exit 0.
    good = tmp_path / "packet.md"
    code = bridge.main([str(tmp_path), "ask", "plain words", "--out", str(good)])
    printed = capsys.readouterr().out
    assert code == 0
    assert good.read_bytes() == b"a\nb\n"
    assert '"bytes": 4' in printed and "packet" not in printed


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
