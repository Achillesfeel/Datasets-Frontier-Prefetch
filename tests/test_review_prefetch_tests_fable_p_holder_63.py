"""Review of the tests themselves: the helpers they lean on, and one fault they could not see. Offline, no model."""
import ctypes
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import reservation  # noqa: E402
import test_fable_p_lane as lane_tests  # noqa: E402

try:
    import save
except ModuleNotFoundError as exc:
    if exc.name != "numpy":
        raise
    save = None

WINDOWS = os.name == "nt"


class EndedHolderId(unittest.TestCase):
    @unittest.skipUnless(WINDOWS, "only Windows gives an id out again as soon as the last handle on it closes")
    def test_the_id_of_an_ended_holder_cannot_go_to_another_process(self):
        """C635: while a handle on the ended process is open, Windows still knows the id as that process."""
        pid = lane_tests.ended_pid()
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k.WaitForSingleObject.argtypes, k.CloseHandle.argtypes = [ctypes.c_void_p, ctypes.c_uint32], [ctypes.c_void_p]
        handle = k.OpenProcess(0x00100000, False, pid)             # SYNCHRONIZE
        self.assertTrue(handle, f"process {pid} is gone (error {ctypes.get_last_error()}): its id is free for any process")
        self.addCleanup(k.CloseHandle, handle)
        self.assertEqual(k.WaitForSingleObject(handle, 0), 0)      # and it is the ended one, not a newcomer


@unittest.skipIf(save is None, "save needs numpy")
@unittest.skipUnless(WINDOWS, "reservations exist on Windows only")
class HalfWrittenReservedAppend(unittest.TestCase):
    # C642: as the plain journal path does, the reserved one ends a cut-off line before it tries again. Without that
    # the record joins the half line and is not read back.
    def test_a_record_cut_off_by_a_full_disk_is_whole_after_the_retry(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        folder = Path(scratch.name)
        with mock.patch.object(save.atexit, "register"):
            saver = save.Saver(folder, "model", 128)
            saver.add_file({"p": "a.py", "s": 1, "m": 2, "c": []})
            held = reservation.Reservation(folder)
            self.addCleanup(held.release)
            held.open_append()
            self.assertTrue(held.append_handle, held.notes)
            real, cut = held.k32.WriteFile, []

            def write(handle, data, size, done, overlapped):
                if cut:
                    return real(handle, data, size, done, overlapped)
                cut.append(size)
                real(handle, data, size // 2, done, overlapped)     # the disk filled in the middle of the line
                ctypes.set_last_error(112)                          # ERROR_DISK_FULL
                return 0
            held.k32.WriteFile = write
            saver.reservation = held
            with self.assertRaises(OSError):
                saver._commit()
            self.assertEqual((folder / "files.jsonl").read_bytes(), b'{"p":"a.py","s":')
            saver.close()                                           # room again: the same reservation
            held.release()
            again = save.Saver(folder, "model", 128)
            again.close()
        self.assertEqual(again.done, {"a.py": (1, 2)})


if __name__ == "__main__":
    unittest.main()
