import unittest

import direct_run

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import reservation


def test_x205_append_without_reserved_handle(tmp_path, monkeypatch):
    # Simulate Linux/macOS: the module only branches on os.name, so give it a stand-in os.
    monkeypatch.setattr(reservation, "os", types.SimpleNamespace(name="posix"))
    r = reservation.Reservation(tmp_path)
    assert r.windows is False
    assert not hasattr(r, "k32")
    assert r.notes == ["not Windows: nothing is reserved"]
    r.open_append()
    assert r.append_handle is None
    first = '{"path": "a.md"}\n'
    second = '{"path": "b \u2192 c.md"}\n'
    r.append(first)      # raised AttributeError: 'Reservation' object has no attribute 'k32'
    r.append(second)
    assert (tmp_path / "files.jsonl").read_bytes() == (first + second).encode("utf-8")
    r.release()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
