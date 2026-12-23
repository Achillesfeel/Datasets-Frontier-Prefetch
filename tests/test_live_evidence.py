"""Current file confirmations, independent of the saved timestamp or embedding device."""
from pathlib import Path
import os
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/datasets-frontier-prefetch/scripts'))
try:
    import holder
except ModuleNotFoundError as exc:
    if exc.name != "numpy":
        raise
    holder = None


class Evidence(unittest.TestCase):
    @unittest.skipUnless(holder, "holder requires numpy")
    def test_confirm_uses_disk_when_metadata_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            h = holder.Held.__new__(holder.Held)
            h.root = Path(folder) / "proj"
            h.root.mkdir()
            file = h.root / "units.py"
            file.write_text("limit = 10\n", encoding="utf8")
            stamp = file.stat()
            h.files = {file.name: {"s": stamp.st_size, "m": stamp.st_mtime_ns, "c": []}}
            file.write_text("limit = 20\n", encoding="utf8")
            os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertTrue(h.confirm(file.name, 1, "limit = 20")["on_that_exact_line"])
            self.assertFalse(h.confirm(file.name, 1, "limit = 10")["confirmed"])
            # The same line sits just outside the root, so only the root guard keeps this unconfirmed.
            (Path(folder) / "units.py").write_text("limit = 20\n", encoding="utf8")
            self.assertFalse(h.confirm("../units.py", 1, "limit = 20")["confirmed"])


if __name__ == "__main__":
    unittest.main()
