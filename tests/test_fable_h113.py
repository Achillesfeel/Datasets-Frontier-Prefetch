import unittest

import direct_run

import ctypes
import struct
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


class Entry(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("parent", ctypes.c_uint32)]


def test_h113_unopenable_older_process_not_blamed(monkeypatch):
    pid_at = 80 if ctypes.sizeof(ctypes.c_void_p) == 8 else 68      # UniqueProcessId; CreateTime is at 32

    def left(start_of_4, status=0):
        dead, rows, sizes = set(), [], []

        def next_row(snap, ref):
            if not rows:
                return 0
            ref._obj.pid, ref._obj.parent = rows.pop(0)
            return 1

        def first_row(snap, ref):
            rows[:] = [(100, 1), (4, 100)]      # process 4 names the holder, 100, as its parent
            return next_row(snap, ref)

        def query(kind, buf, size, needed):
            sizes.append(size)
            if status:
                return status
            if len(sizes) == 1:
                return 0xC0000004 - (1 << 32)      # too small: ask again with more room
            for at, following, pid, born in ((0, 256, 100, 1000), (256, 0, 4, start_of_4)):
                struct.pack_into("<I", buf, at, following)
                struct.pack_into("<q", buf, at + 32, born)
                struct.pack_into("<I", buf, at + pid_at, pid)
            return 0

        k = types.SimpleNamespace(
            CreateToolhelp32Snapshot=lambda flags, pid: 1, Process32FirstW=first_row, Process32NextW=next_row,
            OpenProcess=lambda access, inherit, pid: 0 if pid == 4 else pid,      # denied whatever access is asked for
            TerminateProcess=lambda handle, code: dead.add(handle) or 1,
            WaitForSingleObject=lambda handle, ms: 0 if handle in dead else 258, CloseHandle=lambda handle: 1)
        monkeypatch.setattr(lane, "windows_kernel", lambda: (k, Entry))
        monkeypatch.setattr(lane, "started_at", lambda kernel, handle: 1000)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
        monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: types.SimpleNamespace(NtQuerySystemInformation=query), raising=False)
        return lane.stop_tree_windows(types.SimpleNamespace(pid=100, kill=lambda: None))

    monkeypatch.setattr(lane, "KILL_WAIT", 0.3)
    assert left(500) == []      # older than its supposed parent: a reused id
    assert left(2000) == [4]      # may be the holder's child: still reported
    assert left(500, status=-1) == [4]      # no start time to be had: still reported


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
