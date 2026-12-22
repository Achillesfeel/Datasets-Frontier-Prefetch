"""X186: two runs with the same PID (separate PID namespaces) must not share a temp file."""

import unittest

import direct_run

import importlib.util
import os
from pathlib import Path

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/packet.py"
spec = importlib.util.spec_from_file_location("packet", script)
packet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packet)


def test_x186_same_pid_runs_do_not_share_temp_file(tmp_path, monkeypatch):
    # Two containers on one bind-mounted folder can both run as PID 7.
    monkeypatch.setattr(os, "getpid", lambda: 7)
    out_a, out_b = tmp_path / "a.md", tmp_path / "b.md"
    real_replace = os.replace
    state = {"nested": False}

    def replace(src, dst):
        # Just before run A moves its temp file into place, run B (same PID) does a whole write in the same folder.
        if not state["nested"]:
            state["nested"] = True
            packet.write_packet(out_b, b"packet B")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    packet.write_packet(out_a, b"packet A")  # FileNotFoundError before the fix: B took A's temp file

    assert out_a.read_bytes() == b"packet A"
    assert out_b.read_bytes() == b"packet B"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.md", "b.md"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
