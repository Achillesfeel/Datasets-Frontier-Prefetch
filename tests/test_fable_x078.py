import unittest

import direct_run

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import bridge

PACKET = "# packet\ngo here \u2192 then there\n"


def test_x078_ask_out_writes_on_python_before_310(tmp_path, monkeypatch, capsys):
    # Python 3.8 and 3.9 (Ubuntu 20.04, Debian 11, stock macOS): Path.write_text has no newline= argument.
    def old_write_text(self, data, encoding=None, errors=None):
        with self.open("w", encoding=encoding, errors=errors) as f:
            return f.write(data)

    monkeypatch.setattr(Path, "write_text", old_write_text)
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    monkeypatch.setattr(bridge, "call", lambda index, path, payload: {"packet": PACKET, "files": 1})
    target = tmp_path / "packet.md"

    code = bridge.main([str(tmp_path), "ask", "where is retry handled", "--out", str(target)])

    assert code == 0
    assert target.read_bytes() == PACKET.encode("utf-8")      # UTF-8, and \n stays \n on every system
    assert json.loads(capsys.readouterr().out) == {"files": 1}


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
