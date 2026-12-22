"""bridge.py must leave quietly, with its documented exit code, when the reader closes the pipe early (`| head`)."""

import unittest

import direct_run

import io
import json
import os
import runpy
import sys
from pathlib import Path

import pytest

BRIDGE = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts" / "bridge.py"
BODY = json.dumps({"packet": "# packet\n" + "line\n" * 50000}).encode("utf-8")
ANSWER = b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(BODY)).encode("ascii") + b"\r\n\r\n" + BODY


class Sock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def sendall(self, data):
        pass

    def makefile(self, mode):
        return io.BytesIO(ANSWER)


class ClosedPipe:
    """Stands in for stdout after the reader has gone: what Linux and macOS give once `head` exits."""
    def __init__(self, fd):
        self.fd = fd

    def write(self, text):
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")

    def fileno(self):
        return self.fd


def test_x079_reader_closes_pipe_early(tmp_path, monkeypatch):
    (tmp_path / "LIVE.json").write_text(json.dumps({"port": 9, "token": "t"}), encoding="utf-8")
    fd = os.open(str(tmp_path / "pipe.txt"), os.O_WRONLY | os.O_CREAT)
    monkeypatch.setattr("socket.create_connection", lambda *a, **k: Sock())
    monkeypatch.setattr(sys, "argv", [str(BRIDGE), str(tmp_path), "ask", "plain words"])
    monkeypatch.setattr(sys, "stdout", ClosedPipe(fd))
    try:
        with pytest.raises(SystemExit) as done:      # before the fix BrokenPipeError came out here instead
            runpy.run_path(str(BRIDGE), run_name="__main__")
        os.write(fd, b"late")                        # stdout now points at the null device
    finally:
        os.close(fd)
    assert done.value.code == 0
    assert (tmp_path / "pipe.txt").stat().st_size == 0


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
