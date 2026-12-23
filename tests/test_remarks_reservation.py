import unittest

import direct_run

import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import reservation

pytestmark = pytest.mark.skipif(os.name != "nt", reason="reservations exist only on Windows")


class FakeKernel:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def SetThreadExecutionState(self, flags):
        self.calls.append((threading.current_thread(), flags))
        return self.result


def unreserved(r):
    return [n for n in r.notes if "is not reserved" in n]


def test_failed_hold_is_noted_once_and_cleared_when_it_succeeds(tmp_path):
    path = tmp_path / "vectors-0.bin"
    path.write_bytes(b"abc")
    r = reservation.Reservation(tmp_path)
    try:
        with open(path, "r+b"):
            for _ in range(3):
                assert r.hold_all() == 0
            assert unreserved(r) == [
                "vectors-0.bin is not reserved (Windows error 32): other programs can change it"]
        assert r.hold_all() == 1
        assert unreserved(r) == []
    finally:
        r.release()


def test_sleep_request_outlives_the_caller_and_is_cleared_by_its_own_thread(tmp_path):
    r = reservation.Reservation(tmp_path)
    r.k32 = fake = FakeKernel(1)
    caller = threading.Thread(target=r.stay_awake)
    caller.start()
    caller.join(10)
    assert not caller.is_alive()
    try:
        owner, flags = fake.calls[0]
        assert flags == reservation.ES_CONTINUOUS | reservation.ES_SYSTEM_REQUIRED
        assert owner.is_alive()
        assert "sleep: the computer will not sleep while the holder is live" in r.notes
    finally:
        r.release()
    assert fake.calls[1:] == [(owner, reservation.ES_CONTINUOUS)]
    assert not owner.is_alive()


def test_refused_sleep_request_is_noted(tmp_path):
    r = reservation.Reservation(tmp_path)
    r.k32 = FakeKernel(0)
    r.stay_awake()
    r.release()
    assert not any("will not sleep" in n for n in r.notes)
    assert any(n.startswith("sleep:") and "refused" in n for n in r.notes)


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
