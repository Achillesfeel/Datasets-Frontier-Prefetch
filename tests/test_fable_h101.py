import unittest

import direct_run

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


class BusyLock:
    """A lock that a writer still holds at the first try, and has released by the second."""
    def __init__(self):
        self.calls, self.held = 0, False

    def acquire(self, blocking=True, timeout=-1):
        self.calls += 1
        self.held = self.calls > 1
        return self.held

    def release(self):
        self.held = False


def test_h101_stop_waits_for_the_lock(tmp_path, monkeypatch):
    lock, closed_with = BusyLock(), []

    class Saver:
        def close(self):
            closed_with.append(lock.held)

    class FakeHeld:
        def __init__(self, *args):
            self.lock, self.saver = lock, Saver()
            self.files, self.hashes, self.load_seconds, self.device = {}, [], 0.0, "cpu"
        ram_mb = lambda self: 0.0
        status = lambda self: {}
        stalled = lambda self, base, per_text: (0, 0)
        release_gpu = lambda self, idle: False

    class FakeServer:
        server_address = ("127.0.0.1", 1)
        RequestHandlerClass = None
        serve_forever = lambda self: None
        server_close = lambda self: None

    class FakeReservation:
        def __init__(self, index):
            self.notes = []
        release = lambda self: None

    monkeypatch.setattr(holder, "listen", lambda port: FakeServer())
    monkeypatch.setattr(holder, "Held", FakeHeld)
    monkeypatch.setattr(holder.reservation, "Reservation", FakeReservation)
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0, reserve=False,
                           every=0, ram_mb=3000, gpu_idle=0, card_timeout=60)
    holder.start(a)
    assert closed_with == [True], "the saver was closed while a writer still held the lock"
    assert not (tmp_path / "LIVE.json").exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
