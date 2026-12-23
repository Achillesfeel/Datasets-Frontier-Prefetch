import unittest

import direct_run

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


class Stand:
    """A module as lane.py alone sees it: pathlib and pytest keep the real one."""
    def __init__(self, real, **own):
        self.__dict__.update(own, real=real)

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_x154_posix_close_waits_for_keeper(tmp_path, monkeypatch, capsys):
    root, home, stat = tmp_path / "root", tmp_path / "lane", tmp_path / "proc" / "4242" / "stat"
    for folder in (root, home / "index", home / "count-open", stat.parent):
        folder.mkdir(parents=True)
    (home / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    note, now = home / "index" / "LIVE.json", {"clock": 0.0}

    def kill(pid, sig):
        assert (pid, sig) == (4242, 0)
        if now["error"]:
            raise now["error"]

    def waitpid(pid, flags):
        if not now["child"]:
            raise ChildProcessError()
        now.update(child=False, error=ProcessLookupError())
        return pid, 0

    def case(error=None, state="S", age="02:00:00", child=False):
        now.update(error=error, age=age, child=child)
        stat.write_text(f"4242 (python3) {state} 1 4242 4242", encoding="utf-8")
        info = {"root": str(root), "state": "open", "held": True, "holder_pid": 4242}
        (home / "LANE.json").write_text(json.dumps(info), encoding="utf-8")
        os.utime(home / "LANE.json", (time.time() - 3600,) * 2)
        note.write_text(json.dumps({"root": str(root), "pid": 4243}), encoding="utf-8")

    def close():
        code = lane.main(["close", str(home)])
        return code, json.loads(capsys.readouterr().out).get("holder_stopped")

    with monkeypatch.context() as m:
        m.setattr(lane, "PROC", str(tmp_path / "proc"))
        m.setattr(lane, "ask_holder", lambda *a: note.unlink() or {})
        m.setattr(lane, "os", Stand(os, name="posix", kill=kill, waitpid=waitpid, WNOHANG=1))
        m.setattr(lane, "time", Stand(time, monotonic=lambda: now["clock"], sleep=lambda s: now.update(clock=now["clock"] + s)))
        m.setattr(lane, "subprocess", Stand(subprocess, run=lambda *a, **k: SimpleNamespace(stdout=now["age"])))
        case()
        assert close() == (7, None), "a holder that still runs was reported as stopped"
        assert not note.exists() and close() == (7, None), "a second close skipped the wait"
        now["error"] = ProcessLookupError()
        assert close() == (0, True)
        case(error=PermissionError())
        assert close() == (7, None)
        for ended in ({"state": "Z"}, {"child": True}, {"age": "00:05"}, {"age": "00:05", "error": PermissionError()}):
            case(**ended)
            assert close() == (0, True), ended
    if os.name != "nt":                               # a real process, where there is a real POSIX system
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as real:
            lingering = lane.wait_for_keeper(real.pid, None, 100)
            real.kill()
            assert (lingering, lane.wait_for_keeper(real.pid)) == (False, True)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
