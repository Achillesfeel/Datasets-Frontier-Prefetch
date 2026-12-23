"""Review items C586 to C591 on save.py: each test fails on the code before its fix. No model and no graphics card."""
import errno
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
try:
    import numpy as np
    import reservation
    import save
except ImportError:                                  # numpy missing on this machine
    save = None

# every plain attribute a Saver has once it is built
PLAIN = ("stale", "reservation", "done", "torn", "rows", "hashes", "texts", "pending", "waiting", "ready", "held",
         "unlisted", "seconds", "closed", "known", "counts", "manifest")


def record(name, *hashes):
    return {"p": name, "s": 1, "m": 1, "c": [[1, 2, h] for h in hashes]}


def journal(folder):
    """Each line of files.jsonl, parsed; None for a line that cannot be read."""
    out = []
    for line in (folder / "files.jsonl").read_bytes().split(b"\n")[:-1]:
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append(None)
    return out


@unittest.skipIf(save is None, "save needs numpy")
class Review(unittest.TestCase):
    def setUp(self):
        # a Saver whose close failed keeps writer.lock open, so Windows cannot delete the folder yet
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        patch = mock.patch.object(save.atexit, "register", lambda f: f)
        patch.start()
        self.addCleanup(patch.stop)

    def build(self, *names, model="model"):
        """One closed run: a one-row shard per call, and a finished file for each name."""
        s = save.Saver(self.dir, model, 8)
        s.add(list(names), [np.ones(4, dtype=np.float32)] * len(names), ["text of " + n for n in names])
        for n in names:
            s.add_file(record(n + ".py", n))
        s.close()
        return s

    def test_c586_methods_run_only_on_a_saver_with_every_attribute(self):
        """Structural: the stale sweep and the journal repair call methods from the constructor, so every plain
        attribute has to be there by then."""
        self.build("a")
        (self.dir / "texts-00000.json").write_text("[]", encoding="utf-8")          # left by a kill after a merge
        with open(self.dir / "files.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record("lost.py", "never-saved")) + "\n")           # its chunks are in no shard
        seen = {}
        real_remove, real_records = save.Saver._remove, save.Saver._records

        def remove(self, name):
            seen["_remove"] = [a for a in PLAIN if not hasattr(self, a)]
            return real_remove(self, name)

        def records(self, ready):
            seen["_records"] = [a for a in PLAIN if not hasattr(self, a)]
            return real_records(self, ready)

        with mock.patch.object(save.Saver, "_remove", remove), mock.patch.object(save.Saver, "_records", records):
            s = save.Saver(self.dir, "model", 8)
        self.assertEqual(sorted(seen), ["_records", "_remove"], "the recovery path did not run")
        self.assertEqual(seen, {"_remove": [], "_records": []})
        self.assertFalse((self.dir / "texts-00000.json").exists())
        self.assertNotIn("lost.py", s.done)
        s.close()

    def test_c587_refused_second_saver_leaves_the_failed_one_its_rows(self):
        self.build("a")
        first = save.Saver(self.dir, "model", 8)
        first.add(["b"], [np.ones(4, dtype=np.float32)], ["text of b"])
        first.add_file(record("b.py", "b"))
        with mock.patch.object(save.os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError):
                first.close()                        # the disk is full: its rows stay in memory
        with self.assertRaises(SystemExit):
            save.Saver(self.dir, "another-model", 8)     # refused: it never takes the folder over
        self.assertFalse(first.closed, "a Saver that was refused closed the one holding unsaved rows")
        first.close()
        self.assertEqual(json.loads((self.dir / "manifest.json").read_text(encoding="utf-8"))["shards"], [1, 2])
        self.assertIn(record("b.py", "b"), journal(self.dir))

    def test_c587_second_saver_that_opens_still_takes_over(self):
        self.build("a")
        first = save.Saver(self.dir, "model", 8)
        first.add(["b"], [np.ones(4, dtype=np.float32)], ["text of b"])
        with mock.patch.object(save.os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError):
                first.close()
        second = save.Saver(self.dir, "model", 8)
        self.assertTrue(first.closed)
        self.assertIsNone(first.lock)
        second.close()

    def test_c588_bytes_that_are_not_utf8_in_the_journal_are_a_cut_off_line(self):
        self.build("a")
        with open(self.dir / "files.jsonl", "ab") as fh:
            fh.write(b'{"p":"mid\xff\xfe.py","s":1\n')                      # garbage in the middle
            fh.write(json.dumps(record("after.py")).encode("ascii") + b"\n")
            fh.write(b'{"p":"tail.py","s":1,"m":1,"c":[[1,2,"\xc3')        # the tail a power cut left
        s = save.Saver(self.dir, "model", 8)         # before the fix: UnicodeDecodeError here, on every start
        self.assertEqual(sorted(s.done), ["a.py", "after.py"])
        s.remove_files(["after.py"])
        s.close()
        self.assertEqual(journal(self.dir)[-1], {"p": "after.py", "deleted": True}, "the cut-off tail swallowed the next record")
        again = save.Saver(self.dir, "model", 8)
        self.assertEqual(sorted(again.done), ["a.py"])
        again.close()

    def other_names(self):
        """Another naming of the hashes file: every load has to follow shard_files."""
        patch = mock.patch.object(save, "shard_files", lambda n: (f"texts-{n:05d}.json", f"vectors-{n:05d}.npy", f"names-{n:05d}.txt"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_c589_hashes_are_loaded_by_the_name_shard_files_gives(self):
        self.other_names()
        self.build("a")
        self.assertTrue((self.dir / "names-00001.txt").is_file())
        s = save.Saver(self.dir, "model", 8)         # before the fix: hashes-00001.txt is not found
        self.assertEqual((s.known, s.counts), ({"a"}, {1: 1}))
        s.close()

    def test_c589_reload_after_the_manifest_changed_uses_the_same_name(self):
        self.other_names()
        self.build("a")
        older = (self.dir / "manifest.json").read_bytes()
        self.build("b")
        newer = (self.dir / "manifest.json").read_bytes()
        (self.dir / "manifest.json").write_bytes(older)      # the list as it was before another program closed shard 2
        real = open

        def opened(file, *args, **kwargs):
            if Path(file).name == "files.jsonl":
                (self.dir / "manifest.json").write_bytes(newer)      # shard 2 is listed while the journal is read
            return real(file, *args, **kwargs)

        with mock.patch.object(save, "open", opened, create=True):
            s = save.Saver(self.dir, "model", 8)
        self.assertEqual((s.known, s.counts), ({"a", "b"}, {1: 1, 2: 1}))
        self.assertEqual(sorted(s.done), ["a.py", "b.py"])
        s.close()
        self.assertNotIn({"p": "b.py", "deleted": True}, journal(self.dir), "an intact file was written off")

    def test_c590_shard_rename_is_retried_while_a_scanner_has_the_new_file(self):
        real, fails, sleeps = os.replace, [], []

        def replace(src, dst):
            # a scanner opens the fresh vectors file for the first two attempts, as on Windows
            if Path(dst).name == "vectors-00001.npy" and len(fails) < 2:
                fails.append(1)
                raise PermissionError(13, "Access is denied")
            return real(src, dst)

        s = save.Saver(self.dir, "model", 8)
        s.add(["a"], [np.ones(4, dtype=np.float32)], ["text of a"])
        s.add_file(record("a.py", "a"))
        with mock.patch.object(save.os, "replace", replace), mock.patch("time.sleep", sleeps.append):
            s.close()                                # before the fix: PermissionError ends the run here
        self.assertEqual((len(fails), len(sleeps)), (2, 2))
        self.assertTrue(s.closed)
        again = save.Saver(self.dir, "model", 8)
        self.assertEqual((again.known, sorted(again.done)), ({"a"}, ["a.py"]))
        again.close()

    @unittest.skipUnless(os.name == "nt", "only Windows appends through a reserved handle")
    def test_c591_reserved_append_after_a_cut_off_one_keeps_its_first_record(self):
        first = save.Saver(self.dir, "model", 8)
        first.add_file(record("a.py"))
        first.add_file(record("b.py"))
        first.close()
        s = save.Saver(self.dir, "model", 8)
        res = reservation.Reservation(self.dir)
        self.addCleanup(res.release)
        res.open_append()
        self.assertIsNotNone(res.append_handle, res.notes)
        s.reservation = res
        whole = res.append

        def part(text):
            whole(text[:len(text) // 2])             # some bytes land, then the disk is full
            raise OSError(errno.EIO, "the reserved append failed: wrote 13 of 27 bytes")

        with mock.patch.object(res, "append", part):
            with self.assertRaises(OSError):
                s.remove_files(["a.py"])
        self.assertFalse((self.dir / "files.jsonl").read_bytes().endswith(b"\n"), "the test left no cut-off line")
        s.remove_files(["b.py"])                     # the next try, through the same handle
        self.assertNotIn("b.py", s.done)
        s.close()
        res.release()
        self.assertEqual(journal(self.dir)[-1], {"p": "b.py", "deleted": True}, "the record was glued to the cut-off line")
        again = save.Saver(self.dir, "model", 8)
        self.assertNotIn("b.py", again.done, "the removed file is back in the index")
        again.close()


if __name__ == "__main__":
    unittest.main()
