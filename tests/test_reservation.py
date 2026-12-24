"""Tests for reservation.py. Offline."""
import ctypes
import errno
import os
import threading
import types

import pytest

import reservation


class FakeK32:
    """Stands in for kernel32: WriteFile returns `ok` and reports `written` bytes."""

    def __init__(self, ok, written):
        self.ok, self.written = ok, written

    def WriteFile(self, handle, data, size, done, overlapped):
        done._obj.value = self.written
        return self.ok


def test_append_error_is_not_a_c_errno(tmp_path, monkeypatch):
    r = reservation.Reservation(tmp_path)
    r.append_handle = 1

    # A short write that succeeded: the stale last error (2) must not become FileNotFoundError.
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 2, raising=False)
    r.k32 = FakeK32(ok=1, written=3)
    with pytest.raises(OSError) as short:
        r.append("abcdef")
    assert not isinstance(short.value, FileNotFoundError)
    assert short.value.errno == errno.EIO
    assert "the reserved append failed" in str(short.value)

    if os.name == "nt":
        # Windows error 5 is access denied: it must arrive as winerror 5, not as errno 5 (EIO).
        monkeypatch.setattr(ctypes, "get_last_error", lambda: 5)
        r.k32 = FakeK32(ok=0, written=0)
        with pytest.raises(OSError) as denied:
            r.append("abcdef")
        assert denied.value.winerror == 5
        assert isinstance(denied.value, PermissionError)
        assert denied.value.errno == errno.EACCES
        assert "the reserved append failed" in str(denied.value)


def test_read_only_file_is_not_a_reservation(tmp_path, monkeypatch):
    shard = tmp_path / "vectors-000.bin"
    shard.write_bytes(b"abc")
    held = reservation.Reservation(tmp_path)
    if os.name != "nt":
        # root may write to a 0444 file, so give the refusal an ordinary user gets
        def refuse(*args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(reservation, "open", refuse, raising=False)
    os.chmod(shard, 0o444)
    try:
        assert reservation.blocked(shard) is False, "a read-only file nobody holds was reported as reserved"
        if os.name == "nt":
            # real handles: a reservation must be seen on a read-only file and on a writable one
            held.hold(shard.name)
            assert shard.name in held.handles, held.notes
            assert reservation.blocked(shard) is True
            held.release()
            assert reservation.blocked(shard) is False

            os.chmod(shard, 0o666)
            held.hold(shard.name)
            assert shard.name in held.handles, held.notes
            assert reservation.blocked(shard) is True
            held.release()
            assert reservation.blocked(shard) is False

            held.open_append()
            assert held.append_handle is not None, held.notes
            assert reservation.blocked(tmp_path / "files.jsonl") is True
    finally:
        held.release()
        os.chmod(shard, 0o666)
    assert shard.read_bytes() == b"abc"
    assert reservation.blocked(tmp_path / "missing.bin") is False


def test_append_without_reserved_handle(tmp_path, monkeypatch):
    # Simulate Linux/macOS: the module only branches on os.name, so give it a stand-in os.
    monkeypatch.setattr(reservation, "os", types.SimpleNamespace(name="posix"))
    r = reservation.Reservation(tmp_path)
    assert r.windows is False
    assert not hasattr(r, "k32")
    assert r.notes == ["not Windows: nothing is reserved"]
    r.open_append()
    assert r.append_handle is None
    first = '{"path": "a.md"}\n'
    second = '{"path": "b \u2192 c.md"}\n'
    r.append(first)      # raised AttributeError: 'Reservation' object has no attribute 'k32'
    r.append(second)
    assert (tmp_path / "files.jsonl").read_bytes() == (first + second).encode("utf-8")
    r.release()


windows_only = pytest.mark.skipif(os.name != "nt", reason="reservations exist only on Windows")


class FakeKernel:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def SetThreadExecutionState(self, flags):
        self.calls.append((threading.current_thread(), flags))
        return self.result


def unreserved(r):
    return [n for n in r.notes if "is not reserved" in n]


@windows_only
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


@windows_only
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


@windows_only
def test_refused_sleep_request_is_noted(tmp_path):
    r = reservation.Reservation(tmp_path)
    r.k32 = FakeKernel(0)
    r.stay_awake()
    r.release()
    assert not any("will not sleep" in n for n in r.notes)
    assert any(n.startswith("sleep:") and "refused" in n for n in r.notes)
