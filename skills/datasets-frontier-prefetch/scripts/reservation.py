"""Reservation : keep what the holder holds from being overwritten or paged out.

Three things, all released when the holder's process ends:
  - Files. Every finished piece of the index (vectors, hashes, text) is opened so that other processes may read it
    but none may write, rename or delete it. The file records are appended through the one handle held here.
    So the only way to change the index is through the holder, which is reached through the tunnel.
  - Memory. The process's minimum working set is raised to what it holds, so Windows keeps it in RAM and does
    not page it out while other work runs.
  - Sleep. The computer is asked not to sleep while the holder is live.
On systems that are not Windows it reserves nothing and says so. File records are still appended, without a lock.
"""
import ctypes
import errno
import os
import threading
from pathlib import Path

GENERIC_READ, FILE_APPEND_DATA = 0x80000000, 0x0004
SHARE_READ = 0x1
DELETE, SHARE_ALL, SHARING_VIOLATION = 0x00010000, 0x7, 32
OPEN_EXISTING, OPEN_ALWAYS = 3, 4
INVALID = ctypes.c_void_p(-1).value
QUOTA_LIMITS_HARDWS_MIN_ENABLE, QUOTA_LIMITS_HARDWS_MAX_DISABLE = 0x1, 0x8
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x1


class Reservation:
    def __init__(self, folder):
        self.dir = Path(folder)
        self.handles = {}
        self.windows = os.name == "nt"
        self.append_handle = None
        self.append_name = "files.jsonl"
        self.unheld = {}                        # file name -> its current "is not reserved" note
        self.awake = None                       # (thread, stop event) while the sleep request is in force
        self.notes = []                         # what took effect and what did not; the holder shows it in LIVE.json
        if self.windows:
            self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self.k32.CreateFileW.restype = ctypes.c_void_p
            self.k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                             ctypes.c_uint32, ctypes.c_void_p]
            self.k32.GetCurrentProcess.restype = ctypes.c_void_p
            self.k32.SetProcessWorkingSetSizeEx.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint32]
            self.k32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
            self.k32.CloseHandle.argtypes = [ctypes.c_void_p]
        else:
            self.notes.append("not Windows: nothing is reserved")

    def hold(self, name):
        """Others may read this file; nobody may write, rename or delete it while this process lives."""
        if not self.windows or name in self.handles:
            return
        h = self.k32.CreateFileW(str(self.dir / name), GENERIC_READ, SHARE_READ, None, OPEN_EXISTING, 0, None)
        code = ctypes.get_last_error()
        old = self.unheld.pop(name, None)       # a retry replaces what the last try said
        if old in self.notes:
            self.notes.remove(old)
        if h and h != INVALID:
            self.handles[name] = h
        else:
            self.unheld[name] = f"{name} is not reserved (Windows error {code}): other programs can change it"
            self.notes.append(self.unheld[name])

    def hold_all(self):
        for p in sorted(self.dir.iterdir()):
            if p.name.startswith(("vectors-", "hashes-", "texts-")) and not p.name.endswith(".tmp"):
                self.hold(p.name)
        return len(self.handles)

    def open_append(self, name="files.jsonl"):
        """The single handle through which file records are added. Others may read the file, none may write it."""
        self.append_name = name
        if not self.windows:
            return
        h = self.k32.CreateFileW(str(self.dir / name), FILE_APPEND_DATA, SHARE_READ, None, OPEN_ALWAYS, 0, None)
        if h and h != INVALID:
            self.append_handle = h
        else:
            self.notes.append(f"{name} is not reserved (Windows error {ctypes.get_last_error()}): records are added without a lock")

    def append(self, text):
        data = text.encode("utf-8")
        if self.append_handle is None:          # nothing reserved (not Windows, or the open failed): add the record without a lock
            with open(self.dir / self.append_name, "ab") as f:
                f.write(data)
            return
        done = ctypes.c_uint32(0)
        if not self.k32.WriteFile(self.append_handle, data, len(data), ctypes.byref(done), None):
            code = ctypes.get_last_error()
            raise ctypes.WinError(code, f"the reserved append failed: {ctypes.FormatError(code).strip()}")
        if done.value != len(data):
            raise OSError(errno.EIO, f"the reserved append failed: wrote {done.value} of {len(data)} bytes")

    def pin_memory(self, megabytes):
        """Ask Windows to keep this much of the process in RAM."""
        if not self.windows:
            return False
        low = int(megabytes * 1024 * 1024)
        ok = bool(self.k32.SetProcessWorkingSetSizeEx(self.k32.GetCurrentProcess(), low, low * 2 + (512 << 20),
                                                      QUOTA_LIMITS_HARDWS_MIN_ENABLE | QUOTA_LIMITS_HARDWS_MAX_DISABLE))
        self.notes.append(f"memory: {megabytes:,.0f} MB kept in RAM" if ok else f"memory: Windows refused to pin {megabytes:,.0f} MB (error {ctypes.get_last_error()})")
        return ok

    def stay_awake(self):
        """Windows ties the request to the thread that makes it, so one thread of our own makes, keeps and clears it."""
        if not self.windows or self.awake:
            return
        ready, stop, accepted = threading.Event(), threading.Event(), []

        def keep():
            accepted.append(bool(self.k32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)))
            ready.set()
            if accepted[0]:
                stop.wait()
                self.k32.SetThreadExecutionState(ES_CONTINUOUS)

        thread = threading.Thread(target=keep, name="stay-awake", daemon=True)
        thread.start()
        ready.wait()
        if accepted[0]:
            self.awake = (thread, stop)
            self.notes.append("sleep: the computer will not sleep while the holder is live")
        else:
            self.notes.append("sleep: Windows refused the request: the computer can sleep while the holder is live")

    def release(self):
        if not self.windows:
            return
        for h in list(self.handles.values()) + ([self.append_handle] if self.append_handle else []):
            self.k32.CloseHandle(h)
        self.handles, self.append_handle = {}, None
        if self.awake:
            thread, stop = self.awake
            self.awake = None
            stop.set()
            thread.join(5)


def blocked(path):
    """True when writing to this existing file is refused and an open handle also bars rename and delete: the test that
    a reservation holds. A file that is only read-only is not reserved. Windows does not say whose handle it is.
    It creates, changes and deletes nothing."""
    if not Path(path).is_file():
        return False
    try:
        with open(path, "r+b"):
            return False
    except OSError:
        if os.name != "nt":                     # nothing is ever reserved here: the refusal is only a permission
            return False
    # open() hides the Windows error code, so ask directly. DELETE access is what a rename or delete needs, and a
    # read-only attribute does not refuse it; opening with it deletes nothing.
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                ctypes.c_uint32, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.CreateFileW(str(path), DELETE, SHARE_ALL, None, OPEN_EXISTING, 0, None)
    if h and h != INVALID:
        k32.CloseHandle(h)
        return False
    return ctypes.get_last_error() == SHARING_VIOLATION
