"""Kill the index save step at every disk step and reopen the folder, with no model and no graphics card."""
import atexit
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
except ImportError:                                  # numpy missing on this machine
    np = None
if np is not None:                                   # with numpy here, a save.py that cannot be imported is an error, not a skip
    import reservation
    import save


class Killed(BaseException):
    """Stands in for a task kill: nothing after it runs, not even the dump at process end."""


def record(name, *hashes, size=1):
    return {"p": name, "s": size, "m": 1, "c": [[1, 2, h] for h in hashes]}


def on_disk(folder):
    """What a restart finds: (chunks in listed shards, the last record of each file)."""
    known, files = set(), {}
    if (folder / "manifest.json").is_file():
        for n in json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["shards"]:
            known.update((folder / f"hashes-{n:05d}.txt").read_text(encoding="ascii").split())
    if (folder / "files.jsonl").is_file():
        for line in (folder / "files.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            files.pop(r["p"], None)
            if not r.get("deleted"):
                files[r["p"]] = r
    return known, files


def missing(folder):
    known, files = on_disk(folder)
    return sorted(p for p, r in files.items() if any(c[2] not in known for c in r["c"]))


@unittest.skipIf(np is None, "save needs numpy")
class KillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def open(self, folder=None):
        s = save.Saver(folder or self.dir, "model", 256)
        atexit.unregister(s.close)
        return s

    def index(self, s, name, *hashes, size=1):
        s.add(hashes, np.ones((len(hashes), 4), dtype=np.float32), [f"{name}\n{h}" for h in hashes])
        s.add_file(record(name, *hashes, size=size))

    def test_kill_at_any_step_leaves_no_record_without_its_vectors(self):
        """P2-7: files.jsonl was appended before manifest.json listed the shard."""
        real_replace, real_records = os.replace, save.Saver._records
        for last in ("_write", "close"):
            for step in range(1, 30):
                folder = self.dir / f"{last}-{step}"
                s = self.open(folder)
                self.index(s, "a.py", "h1", "h2")
                s._write(2)
                self.index(s, "b.py", "h3")
                left = [step]

                def tick(real):
                    def call(*args):
                        left[0] -= 1
                        if left[0] == 0:
                            raise Killed
                        return real(*args)
                    return call

                with mock.patch.object(save.os, "replace", tick(real_replace)), \
                        mock.patch.object(save.Saver, "_records", tick(real_records)):
                    try:
                        s._write(1) if last == "_write" else s.close()
                        killed = False
                    except Killed:
                        killed = True
                with self.subTest(last=last, killed_at_step=step):
                    self.assertEqual(missing(folder), [])
                    again = self.open(folder)
                    self.assertIn("a.py", again.done)
                    self.assertEqual(again.manifest["files"], len(again.done))
                    if "b.py" not in again.done:
                        self.index(again, "b.py", "h3")
                    again.close()
                    self.assertEqual(missing(folder), [])
                    self.assertEqual(sorted(on_disk(folder)[1]), ["a.py", "b.py"])
                if not killed:
                    break
            else:
                self.fail("the step count never ran out")

    def test_a_failed_manifest_write_is_retried_before_records_at_close(self):
        s = self.open()
        self.index(s, "a.py", "h1")
        real = os.replace

        def replace(tmp, dest):                              # by name: the shard files land as in a real run
            if Path(dest).name == "manifest.json":
                raise PermissionError("busy")
            real(tmp, dest)
        with mock.patch.object(save.os, "replace", replace), \
                mock.patch("time.sleep"):                    # the write waits for a busy manifest before it gives up
            with self.assertRaises(PermissionError):
                s._write(1)
        self.assertEqual(sorted(p.name for p in self.dir.glob("*-00001.*")), ["hashes-00001.txt", "texts-00001.json", "vectors-00001.npy"])
        self.assertFalse((self.dir / "manifest.json").exists())
        with mock.patch.object(save.os, "replace", side_effect=Killed), self.assertRaises(Killed):
            s.close()
        s.lock = None                                        # a killed process gives its writer lock up
        self.assertEqual(missing(self.dir), [])

    def test_a_failed_manifest_write_is_retried_before_records_in_add_file(self):
        """The 200-record batch was written with no check that the manifest on disk lists their shard."""
        s = self.open()
        self.index(s, "a.py", "h1")
        real, busy = os.replace, [True]

        def replace(tmp, dest):
            if busy[0] and Path(dest).name == "manifest.json":
                raise PermissionError("busy")
            real(tmp, dest)
        with mock.patch.object(save.os, "replace", replace), mock.patch("time.sleep"):
            with self.assertRaises(PermissionError):
                s._write(1)
            for i in range(250):                            # the holder carries on; the manifest stays busy
                try:
                    s.add_file(record(f"f{i}.py", "h1"))
                except PermissionError:
                    pass
                self.assertEqual(missing(self.dir), [], f"after file {i + 1}")
            busy[0] = False
            s.add_file(record("last.py", "h1"))
        self.assertEqual(missing(self.dir), [])
        self.assertEqual(len(on_disk(self.dir)[1]), 251)    # none of the queued records was lost
        s.close()
        self.assertEqual(missing(self.dir), [])
        self.assertEqual(sorted(self.open().done), sorted(["a.py", "last.py"] + [f"f{i}.py" for i in range(250)]))

    def damage(self, tail=""):
        """The folder an earlier version left after such a kill."""
        s = self.open()
        self.index(s, "a.py", "h1")
        s.close()
        with open(self.dir / "files.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record("lost.py", "h9")) + "\n" + tail)

    def test_an_index_already_damaged_redoes_the_file(self):
        """Both readers must see it: Saver.done (index.py) and the journal itself (holder.py)."""
        for tail in ("", '{"p":"cut'):
            with self.subTest(tail=tail):
                (self.dir / "files.jsonl").unlink(missing_ok=True)
                (self.dir / "manifest.json").unlink(missing_ok=True)
                self.damage(tail)
                s = self.open()
                self.assertEqual(sorted(s.done), ["a.py"])
                self.assertEqual(missing(self.dir), [])
                self.assertEqual(sorted(on_disk(self.dir)[1]), ["a.py"])

    def test_a_sound_index_is_not_written_to_on_load(self):
        s = self.open()
        self.index(s, "a.py", "h1")
        s.close()
        self.index(s := self.open(), "a.py", "h2", size=2)      # an edit: the older record is replaced
        s.close()
        before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
        self.assertEqual(self.open().done, {"a.py": (2, 1)})
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir()}, before)

    @unittest.skipUnless(os.name == "nt", "only Windows reserves files")
    def test_a_reserved_orphan_shard_does_not_block_the_redo(self):
        """The holder reserves every shard file it finds, listed or not, so its number cannot be written again."""
        s = self.open()
        self.index(s, "a.py", "h1")
        s.close()
        (self.dir / "texts-00002.json").write_text("[]", encoding="utf-8")   # killed after the first rename
        s = self.open()
        s.reservation = reservation.Reservation(self.dir)
        self.addCleanup(s.reservation.release)
        s.reservation.hold_all()
        s.reservation.open_append()
        self.index(s, "b.py", "h2")
        s._write(1)
        self.assertEqual(s.manifest["shards"], [1, 3])
        self.assertEqual(missing(self.dir), [])
        self.assertEqual(sorted(self.open().done), ["a.py", "b.py"])


def rows_on_disk(folder):
    """Every row a restart loads, in its order: (hash, text, vector)."""
    out = []
    for n in json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["shards"]:
        names = (folder / f"hashes-{n:05d}.txt").read_text(encoding="ascii").split()
        texts = json.loads((folder / f"texts-{n:05d}.json").read_text(encoding="utf-8"))
        vec = np.load(folder / f"vectors-{n:05d}.npy")
        assert len(names) == len(texts) == len(vec)
        out += zip(names, texts, vec.tolist())
    return out


@unittest.skipIf(np is None, "save needs numpy")
class SmallShardTests(unittest.TestCase):
    """P1-7: every small re-index left one more three-file shard, for good."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.want = []

    def open(self, folder=None):
        s = save.Saver(folder or self.dir, "model", 256)
        atexit.unregister(s.close)
        return s

    def no_sync(self):
        """For long runs of edits in tests about a killed process or the shard count: only a power cut needs the sync."""
        return mock.patch.object(save.os, "fsync", lambda fd: None)

    def edit(self, s, i, rows=1):
        """One small re-index as holder.py does it: queue the new chunks, then write them at once."""
        names = [f"h{i}-{k}" for k in range(rows)]
        texts = [f"f{i}.py\n\u00e9 {h}" for h in names]
        vec = np.random.default_rng(i).random((rows, 4), dtype=np.float32)
        s.add(names, vec, texts)
        s.add_file(record(f"f{i}.py", *names))
        s._write(len(s.rows))
        self.want += zip(names, texts, vec.astype(np.float16).tolist())

    def files(self, folder=None):
        return sorted(p.name for p in (folder or self.dir).iterdir() if p.name.startswith(("vectors-", "hashes-", "texts-")))

    def stamps(self, n):
        """When each of a shard's three files was written, and what is in it."""
        return [(p.stat().st_mtime_ns, p.read_bytes()) for p in (self.dir / name for name in save.shard_files(n))]

    def check(self, s):
        self.assertEqual(rows_on_disk(self.dir), self.want)          # same rows, same order: ties rank as before
        self.assertEqual(missing(self.dir), [])
        self.assertEqual(s.manifest["vectors"], len(self.want))
        self.assertEqual(s.manifest["shards"], sorted(set(s.manifest["shards"])))

    def test_repeated_small_writes_keep_the_shard_count_bounded(self):
        """300 edits: 300 shards and 900 files before, at most 15 shards and 45 files now."""
        s, most = self.open(), 0
        with self.no_sync():
            for i in range(300):
                self.edit(s, i)
                most = max(most, len(s.manifest["shards"]))
        self.assertLess(most, 16, f"{most} shards after 300 small writes")
        self.assertEqual(len(self.files()), 3 * len(s.manifest["shards"]))
        self.check(s)
        self.assertEqual(self.open().done, s.done)

    def test_merged_shards_fill_up_and_are_then_left_alone(self):
        with mock.patch.object(save, "SHARD_ROWS", 64), self.no_sync():
            s, full = self.open(), {}
            for i in range(300):
                self.edit(s, i, rows=1 + i % 5)
                self.assertLess(len(s.manifest["shards"]), len(self.want) / 32 + 16)
                for n in s.manifest["shards"]:               # at half a shard or more it is no longer merged
                    if s.counts[n] >= 32 and n not in full:
                        full[n] = self.stamps(n)
            self.assertLessEqual(max(s.counts.values()), 64)         # never larger than a full shard
            self.assertGreater(len(full), 10)
            self.assertLessEqual(set(full), set(s.manifest["shards"]))
            self.assertEqual({n: self.stamps(n) for n in full}, full, "a full shard was written again")
        self.check(s)

    def test_an_index_with_many_small_shards_is_merged_at_the_next_write(self):
        s = self.open()
        with mock.patch.object(save, "MERGE_AT", 10 ** 9), self.no_sync():           # what an earlier version left
            for i in range(200):
                self.edit(s, i)
        self.assertEqual(len(s.manifest["shards"]), 200)
        s = self.open()
        with mock.patch.object(save, "SHARD_ROWS", 64):
            self.edit(s, 200)
        self.assertEqual(len(s.manifest["shards"]), 7)               # six of 32 rows and the rest
        self.assertEqual(len(self.files()), 21)
        self.check(s)

    def test_kill_at_any_step_of_a_merge_loses_nothing(self):
        steps = ("replace", "unlink")
        for step in range(1, 200):
            folder = self.dir / str(step)
            s, self.want = self.open(folder), []
            with self.no_sync():
                for i in range(15):
                    self.edit(s, i)
            left = [step]

            def tick(real):
                def call(*args, **kw):
                    left[0] -= 1
                    if left[0] == 0:
                        raise Killed
                    return real(*args, **kw)
                return call
            with mock.patch.multiple(save.os, **{name: tick(getattr(os, name)) for name in steps}):
                try:
                    self.edit(s, 15)
                    killed = False
                except Killed:
                    killed = True
            with self.subTest(killed_at_step=step):
                self.assertEqual(missing(folder), [])
                again = self.open(folder)
                self.assertLessEqual({f"f{i}.py" for i in range(15)}, set(again.done))
                self.assertEqual(rows_on_disk(folder)[:15], self.want[:15])
                self.edit(again, 16)
                self.assertEqual(rows_on_disk(folder)[:15], self.want[:15])
                if killed:                                   # one more edit, as any index gets: the merge is done again
                    self.edit(again, 17)
                    self.assertLess(len(again.manifest["shards"]), 16)
                self.assertEqual(len(self.files(folder)), 3 * len(again.manifest["shards"]), "a killed merge left shard files for good")
                self.assertEqual(missing(folder), [])
            if not killed:
                self.assertGreater(step, 40)                         # the merge and its 48 removals were reached
                break
        else:
            self.fail("the step count never ran out")

    def test_the_manifest_is_flushed_before_a_merged_shard_is_removed(self):
        """A power cut keeps only what was flushed. busy: the merge's own manifest write fails and the next edit's lists it."""
        real_sync, real_replace, real_unlink = os.fsync, os.replace, os.unlink
        for busy in (False, True):
            with self.subTest(busy=busy):
                folder = self.dir / str(busy)
                s, self.want = self.open(folder), []
                for i in range(15):
                    self.edit(s, i)
                tmp, flushed, durable, removed = folder / "manifest.json.tmp", [None], [None], []

                def fsync(fd):
                    real_sync(fd)
                    if tmp.exists() and os.path.samestat(os.fstat(fd), os.stat(tmp)):
                        flushed[0] = tmp.read_bytes()

                def replace(src, dest):
                    if Path(dest).name == "manifest.json":
                        if busy and s.counts.get(17) and not s.counts.get(18):
                            raise PermissionError("busy")
                        durable[0] = Path(src).read_bytes() == flushed[0]
                    real_replace(src, dest)

                def unlink(path, *args, **kw):
                    if Path(path).suffix != ".tmp":
                        removed.append((Path(path).name, durable[0]))
                    real_unlink(path, *args, **kw)
                with mock.patch.multiple(save.os, fsync=fsync, replace=replace, unlink=unlink):
                    self.edit(s, 15)
                    if busy:
                        self.assertEqual(removed, [])
                        self.edit(s, 16)
                self.assertEqual(len(removed), 48)
                self.assertEqual([name for name, safe in removed if not safe], [], "removed before the manifest was flushed")
                self.assertEqual(rows_on_disk(folder), self.want)

    def test_a_merge_that_fails_does_not_fail_the_write(self):
        """The new chunks are saved before the merge, which is tried again later."""
        real = os.replace
        for bad in ("vectors-00017.npy", "manifest.json"):
            with self.subTest(bad=bad):
                folder = self.dir / bad
                s, self.want = self.open(folder), []
                for i in range(15):
                    self.edit(s, i)

                def replace(tmp, dest):
                    if Path(dest).name == bad and (folder / "hashes-00016.txt").exists() and s.counts.get(16):
                        if bad != "manifest.json" or s.counts.get(17):
                            raise PermissionError("busy")
                    real(tmp, dest)
                with mock.patch.object(save.os, "replace", replace):
                    self.edit(s, 15)
                self.assertEqual(rows_on_disk(folder), self.want)
                self.assertEqual(missing(folder), [])
                self.edit(s, 16)
                self.assertEqual(rows_on_disk(folder), self.want)
                self.assertEqual(missing(folder), [])
                self.assertLessEqual(len(s.manifest["shards"]), 2)

    @unittest.skipUnless(os.name == "nt", "only Windows reserves files, and only there does a reader block a removal")
    def test_a_reserved_index_is_merged_and_a_file_being_read_is_removed_later(self):
        s = self.open()
        self.edit(s, 0)
        s.reservation = reservation.Reservation(self.dir)
        self.addCleanup(s.reservation.release)
        s.reservation.hold_all()
        s.reservation.open_append()
        with open(self.dir / "texts-00001.json", "rb"):
            for i in range(1, 16):
                self.edit(s, i)
            self.assertEqual(len(s.manifest["shards"]), 1)
            self.assertIn("texts-00001.json", self.files())
        for i in range(16, 31):
            self.edit(s, i)
        self.assertEqual(len(self.files()), 3)
        self.assertEqual(sorted(s.reservation.handles), self.files())      # one handle a piece, none for removed ones
        self.assertTrue(all(reservation.blocked(self.dir / name) for name in self.files()))
        self.check(s)


if __name__ == "__main__":
    unittest.main()
