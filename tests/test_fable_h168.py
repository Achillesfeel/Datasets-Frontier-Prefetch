import unittest

import direct_run

import ctypes
import errno
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import reservation


class FakeK32:
    """Stands in for kernel32: WriteFile returns `ok` and reports `written` bytes."""

    def __init__(self, ok, written):
        self.ok, self.written = ok, written

    def WriteFile(self, handle, data, size, done, overlapped):
        done._obj.value = self.written
        return self.ok


def test_h168_append_error_is_not_a_c_errno(tmp_path, monkeypatch):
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
