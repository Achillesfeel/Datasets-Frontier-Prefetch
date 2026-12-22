import unittest

import direct_run

import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"


class ClosedPipe:
    """Stands in for stdout after the reader (for example head -n 1) has closed the pipe on POSIX."""

    def write(self, text):
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")


def test_x197_closed_pipe_stops_quietly(tmp_path, monkeypatch):
    for name in ("gh", "gh.exe"):
        fake = tmp_path / name
        fake.write_bytes(b"")
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))

    def reply(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, b"{}", b"")

    def leave(code):
        raise SystemExit(code)

    monkeypatch.setattr(subprocess, "run", reply)
    monkeypatch.setattr(os, "_exit", leave)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", [str(script), "--jsonl", "repos/a/b", "repos/c/d"])
    monkeypatch.setattr(sys, "stdout", ClosedPipe())
    # Before the fix the BrokenPipeError escapes the entry point as a traceback instead of a quiet exit.
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(script), run_name="__main__")
    assert stopped.value.code == 141


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
