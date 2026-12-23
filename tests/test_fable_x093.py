import unittest

import direct_run

import errno
import io
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count


class PosixPipe(io.FileIO):
    """A real pipe that reports a missing reader as POSIX does (EPIPE), on Windows too."""

    def write(self, data):
        try:
            return super().write(data)
        except OSError:
            raise BrokenPipeError(errno.EPIPE, "Broken pipe") from None


def run_without_reader(monkeypatch, raw, line_buffering, *argv):
    reader, writer = os.pipe()
    os.close(reader)
    out = io.TextIOWrapper(io.BufferedWriter(raw(writer, "w")), encoding="utf-8", line_buffering=line_buffering)
    code = 0
    with monkeypatch.context() as m:
        m.setattr(sys, "argv", ["count.py", *argv])
        m.setattr(sys, "stdout", out)
        try:
            count.main()
        except SystemExit as stop:
            code = stop.code
    return code, out


def test_x093_closed_pipe_does_not_stop_the_work(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tree"
    for rel in ("a/one.txt", "b/copy.txt"):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text("same words here", encoding="utf-8")
    cases = [(raw, lines) for raw in (PosixPipe, io.FileIO) for lines in (True, False)]
    for i, (raw, lines) in enumerate(cases):
        index = tmp_path / f"index{i}"
        code, out = run_without_reader(monkeypatch, raw, lines, "build", str(root), str(index), "--threads", "1")
        err = capsys.readouterr().err
        assert code == 0 and err == "", (code, err)
        out.close()  # the flush at exit must not fail either
        assert set(count.read_hashes(index / "hashes.tsv")) == {"a/one.txt", "b/copy.txt"}

        code, out = run_without_reader(monkeypatch, raw, lines, "report", str(index))
        err = capsys.readouterr().err
        assert code == 0 and err == "", (code, err)
        out.close()
        assert set(json.loads((index / "report.json").read_text(encoding="utf-8"))) == {"a", "b"}


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
