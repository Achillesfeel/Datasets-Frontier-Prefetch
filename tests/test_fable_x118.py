"""A SIGTERM (`kill <pid from LIVE.json>`) must run the holder's clean-up, then end it with the signal's own status."""

import unittest

import direct_run

import argparse
import os
import signal
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder  # noqa: E402


class Saver:
    closed = False
    def close(self):
        Saver.closed = True


class Held:
    def __init__(self, *a):
        self.saver, self.lock = Saver(), threading.RLock()
        self.files, self.hashes, self.device, self.load_seconds = {}, [], "cpu", 0.0
    def ram_mb(self): return 1.0
    def status(self): return {"live": True}
    def stalled(self, base, per_text): return 0, 0
    def release_gpu(self, idle): return False


class Res:
    released = False
    def __init__(self, index): self.notes = []
    def release(self): Res.released = True


def test_x118_sigterm_runs_clean_up(tmp_path, monkeypatch):
    handlers, kills, seen = {}, [], []

    class Server(ThreadingHTTPServer):
        def service_actions(self):                # the moment a POSIX `kill <pid>` arrives while the holder serves
            if seen:
                return
            seen.append((tmp_path / "LIVE.json").exists())
            h = handlers.get(signal.SIGTERM)
            assert callable(h), "no SIGTERM handler: the holder would die without closing the saver or removing LIVE.json"
            h(signal.SIGTERM, None)

    monkeypatch.setattr(signal, "signal", lambda s, h: handlers.__setitem__(s, h))
    monkeypatch.setattr(signal, "getsignal", lambda s: signal.SIG_DFL)
    monkeypatch.setattr(os, "kill", lambda pid, s: kills.append((pid, s)))
    monkeypatch.setattr(holder, "listen", lambda port: Server(("127.0.0.1", 0), None))
    monkeypatch.setattr(holder, "Held", Held)
    monkeypatch.setattr(holder.reservation, "Reservation", Res)
    holder.start(argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0, reserve=False,
                                    every=0, ram_mb=3000, gpu_idle=0, card_timeout=60))
    assert seen == [True]
    assert not (tmp_path / "LIVE.json").exists()
    assert Saver.closed and Res.released
    assert handlers[signal.SIGTERM] == signal.SIG_DFL and kills == [(os.getpid(), signal.SIGTERM)]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
