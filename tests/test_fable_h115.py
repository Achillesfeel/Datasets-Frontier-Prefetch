import unittest

import direct_run

import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane
import packet


def test_h115_disk_check_refuses_resolved_secret_pipe_and_endless_line(tmp_path, monkeypatch):
    seen = {}

    # A name only looks_secret refuses, reached through another spelling of it.
    (tmp_path / "held.txt").write_text("hidden\n", encoding="utf-8")
    monkeypatch.setattr(packet, "looks_secret", lambda name: name == "held.txt")
    if os.name == "nt":
        typed = "held.txt."  # Windows drops the last dot; a link may need extra rights
    else:
        typed = "notes.txt"
        os.symlink(tmp_path / "held.txt", tmp_path / typed)
    seen["secret"] = lane.disk_lines(str(tmp_path), typed, [1])

    # A line longer than the limit is refused when needed, and passed over when not.
    monkeypatch.setattr(lane, "LINE_MAX", 10, raising=False)
    (tmp_path / "long.txt").write_text("a" * 55 + "\n2\n3\n4\n5\nsix\n", encoding="utf-8")
    seen["long"] = lane.disk_lines(str(tmp_path), "long.txt", [1])
    seen["after long"] = lane.disk_lines(str(tmp_path), "long.txt", [6])

    # A pipe that takes the file's place after is_file has said yes.
    pipe = tmp_path / "build.log"
    real_is_file, real_open = Path.is_file, os.open
    monkeypatch.setattr(Path, "is_file", lambda self, **k: self.name == "build.log" or real_is_file(self, **k))
    if hasattr(os, "mkfifo"):
        os.mkfifo(pipe)
    else:  # no named pipe in a folder here: the open gives the handle of a real, unnamed one
        pipe.write_text("x\n", encoding="utf-8")
        r, w = os.pipe()
        os.close(w)
        monkeypatch.setattr(os, "open", lambda f, *a, **k: r if str(f).endswith("build.log") else real_open(f, *a, **k))
    seen["pipe"] = "still waiting"

    def read_pipe():
        seen["pipe"] = lane.disk_lines(str(tmp_path), "build.log", [1])

    thread = threading.Thread(target=read_pipe, daemon=True)
    thread.start()
    thread.join(10)

    assert seen == {
        "secret": (None, "refused: outside the root, or a secret"),
        "long": ({1: None, 2: "2", 3: "3", 4: "4"}, None),        # only findings whose window holds line 1 are refused
        "after long": ({3: "3", 4: "4", 5: "5", 6: "six"}, None),
        "pipe": (None, "the file is not on disk"),
    }


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
