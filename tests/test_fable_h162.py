import unittest

import direct_run

import concurrent.futures
import importlib.util
import json
from pathlib import Path
import threading

import pytest

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("prefetch", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


def test_h162_interrupt_prints_finished_rows(monkeypatch, capsys):
    release = threading.Event()

    def fake_read_one(gh, path, *args):
        if path == "b":
            release.wait(30)  # stands in for a row waiting out a rate-limit hold
        return {"path": path, "ok": True, "exit": 0, "data": 1}

    def fake_as_completed(pending, timeout=None):
        done, _ = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
        yield from done
        raise KeyboardInterrupt  # Ctrl-C arrives while the last row is still waiting

    monkeypatch.setattr(batch, "find_gh", lambda: "gh")
    monkeypatch.setattr(batch, "read_one", fake_read_one)
    monkeypatch.setattr(batch, "as_completed", fake_as_completed)
    try:
        with pytest.raises(KeyboardInterrupt):
            batch.main(["a", "b"])
    finally:
        release.set()
    out = capsys.readouterr().out
    assert out.strip(), "the finished rows were discarded on interrupt"
    rows = json.loads(out)
    assert rows[0] == {"path": "a", "ok": True, "exit": 0, "data": 1}
    assert rows[1]["path"] == "b"
    assert rows[1]["ok"] is False
    assert rows[1]["data"] is None
    assert rows[1]["error"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
