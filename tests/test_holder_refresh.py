"""The holder's refresh, its keeper threads and its re-indexing, with no model and no graphics card.

The embedder is faked as in test_holder_guard.py: a Held is made with __new__ and given only what each test needs.
"""
import atexit
import json
import os
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count  # noqa: E402

try:
    import numpy as np
except ImportError:                                  # numpy missing on this machine: the holder tests are skipped
    holder = None
else:
    import holder                                    # outside the try: a holder.py that cannot be imported is a failure


class FakeSaver:
    def __init__(self):
        self.rows, self.added, self.records = [], [], []

    def add(self, hashes, vec, texts):
        self.added.extend(hashes)
        self.rows.extend(hashes)

    def add_file(self, r):
        self.records.append(r)

    def _write(self, n):
        self.rows = []

    def remove_files(self, gone):
        pass

    def close(self):
        pass


def bare(root):
    h = holder.Held.__new__(holder.Held)
    h.root = Path(root)
    h.files, h.where, h.small = {}, {}, {}
    h.lock = threading.RLock()
    h.refreshing, h.last_refresh, h.refreshed_at = False, None, None
    h.refresh_lock = threading.Lock()
    h.keeper_error = h.card_keeper_error = None
    h.saver = FakeSaver()
    h.hashes, h.texts, h.row = [], [], {}
    h.vec = np.empty((0, 4), dtype=np.float32)
    return h


def write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


class Tree(unittest.TestCase):
    """A root with one source file, and folders a refresh drops."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write(self.root / "src" / "app.py", "print('hi')\n")
        for i in range(5):
            write(self.root / "node_modules" / f"pkg{i}" / "lib.js", "x = 1\n")
        write(self.root / ".git" / "objects" / "ab" / "cd.py", "x\n")

    def tearDown(self):
        self.tmp.cleanup()


@unittest.skipIf(holder is None, "holder needs numpy")
class PruneTests(Tree):
    """P1-1: a refresh does not descend into folders it would drop anyway."""

    def test_refresh_never_scans_skipped_folders(self):
        h = bare(self.root)
        reads = []
        h._reindex = lambda rels, *unread: reads.extend(rels) or 0
        scanned, real = [], os.scandir

        def spy(path):
            scanned.append(str(path).replace("\\", "/"))
            return real(path)
        with mock.patch("os.scandir", spy):
            out = h.refresh()
        self.assertEqual(reads, ["src/app.py"])
        self.assertEqual(out["changed_files"], 1)
        self.assertFalse([p for p in scanned if "node_modules" in p or ".git" in p], scanned)


class CountWalkTests(Tree):
    """count.walk needs neither numpy nor the holder, so this runs on every machine."""

    def test_count_walk_still_walks_everything_without_a_prune_set(self):
        full = {r for r, *_ in count.walk(str(self.root))}
        self.assertIn("node_modules/pkg0/lib.js", full)              # lane.walk's contract: any kind, every folder
        pruned = {r for r, *_ in count.walk(str(self.root), prune={"node_modules", ".git"})}
        self.assertEqual(pruned, {"src/app.py"})


@unittest.skipIf(holder is None, "holder needs numpy")
class ConcurrentRefreshTests(unittest.TestCase):
    """P1-2: a /refresh that meets a running refresh waits for it, then folds in what changed since."""

    def setUp(self):
        self.h = bare(tempfile.gettempdir())
        self.reads = []
        self.h._reindex = lambda rels, *unread: self.reads.extend(rels) or 0
        self.entered, self.go, self.calls = threading.Event(), threading.Event(), [0]

        def walk(root, **kw):
            self.calls[0] += 1
            if self.calls[0] == 1:                       # the keeper's refresh, started before the edit
                self.entered.set()
                self.go.wait(5)
                return [("a.py", 1, 1, False)]
            return [("a.py", 1, 1, False), ("b.py", 2, 2, False)]   # b.py was written while it ran
        self.patch = mock.patch.object(holder.count, "walk", walk)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.go.set()

    def test_a_caller_waits_for_the_running_refresh_then_runs_its_own(self):
        first = threading.Thread(target=self.h.refresh)
        first.start()
        self.assertTrue(self.entered.wait(5))
        got = {}
        second = threading.Thread(target=lambda: got.update(self.h.refresh()))
        second.start()
        time.sleep(0.3)
        self.go.set()
        first.join(5)
        second.join(5)
        self.assertNotIn("already_refreshing", got)
        self.assertIn("changed_files", got)
        self.assertIn("b.py", self.reads)
        self.assertEqual(self.calls[0], 2)

    def test_the_wait_is_bounded(self):
        first = threading.Thread(target=self.h.refresh)
        first.start()
        self.assertTrue(self.entered.wait(5))
        with mock.patch.object(holder, "REFRESH_WAIT", 0.2):
            t = time.monotonic()
            out = self.h.refresh()
        self.assertEqual(out, {"already_refreshing": True})
        self.assertLess(time.monotonic() - t, 3)
        self.go.set()
        first.join(5)

    def test_the_keeper_does_not_wait(self):
        first = threading.Thread(target=self.h.refresh)
        first.start()
        self.assertTrue(self.entered.wait(5))
        t = time.monotonic()
        self.assertEqual(self.h.refresh(wait=False), {"already_refreshing": True})
        self.assertLess(time.monotonic() - t, 1)
        self.go.set()
        first.join(5)


@unittest.skipIf(holder is None, "holder needs numpy")
class ReindexRaceTests(unittest.TestCase):
    """P1-4: two re-indexes of one file at once add each new chunk once."""

    def test_a_reindex_that_finishes_during_another_ones_embed_adds_no_duplicate(self):
        with tempfile.TemporaryDirectory() as folder:
            write(Path(folder) / "a.py", "def a():\n    return 1\n")
            h = bare(folder)
            calls = [0]

            def embed(texts):
                calls[0] += 1
                if calls[0] == 1:                        # the other caller embeds and stores while this one waits
                    h._reindex(["a.py"])
                return np.ones((len(texts), 4), dtype=np.float32)
            h.embed = embed
            h._reindex(["a.py"])
            self.assertTrue(h.hashes)
            self.assertEqual(len(h.hashes), len(set(h.hashes)))
            self.assertEqual(len(h.saver.added), len(set(h.saver.added)))
            self.assertEqual(h.vec.shape[0], len(h.hashes))
            self.assertEqual([h.row[x] for x in h.hashes], list(range(len(h.hashes))))


@unittest.skipIf(holder is None, "holder needs numpy")
class KeeperTests(unittest.TestCase):
    """P1-3: a failing tick does not end the keeper or the card keeper, and status shows the last error and its age."""

    def test_keepers_survive_a_failing_tick(self):
        with tempfile.TemporaryDirectory() as folder:
            index = Path(folder) / "index"
            index.mkdir()
            h = bare(folder)
            h.asked, h.device, h.gpu, h.gpu_used, h.load_seconds = 0, "cpu", None, time.monotonic(), 0.0
            h.gpu_load_seconds, h.gpu_releases, h.embedding = [], 0, None
            refreshes, releases = [0], [0]

            def refresh(wait=True):
                refreshes[0] += 1
                if refreshes[0] == 1:
                    raise RuntimeError("the card was reset")
                h.last_refresh, h.refreshed_at, h.refreshed_wall = time.strftime("%Y-%m-%d %H:%M:%S"), time.monotonic(), time.time()
                return {"changed_files": 0, "deleted_files": 0, "new_chunks": 0, "seconds": 0}

            def release_gpu(idle):
                releases[0] += 1
                if releases[0] == 1:
                    raise OSError("the disk is full")
                return False
            h.refresh, h.release_gpu = refresh, release_gpu
            a = SimpleNamespace(root=folder, index=str(index), model=folder, count=None, every=0.2, ram_mb=3000, port=0,
                                gpu_idle=0.1, card_timeout=60, reserve=False)
            with mock.patch.object(holder, "Held", lambda *x, **k: h):
                server = threading.Thread(target=holder.start, args=(a,), daemon=True)
                server.start()
                end = time.monotonic() + 10
                while (refreshes[0] < 3 or releases[0] < 3) and time.monotonic() < end:
                    time.sleep(0.05)
                self.assertGreaterEqual(refreshes[0], 3, "the keeper died on its first error")
                self.assertGreaterEqual(releases[0], 3, "the card keeper died on its first error")
                status = h.status()
                self.assertIn("the card was reset", status["keeper_error"])
                self.assertIn("the disk is full", status["card_keeper_error"])
                self.assertIsNotNone(status["last_refresh_age_seconds"])
                live = json.loads((index / "LIVE.json").read_text(encoding="utf-8"))
                req = urllib.request.Request(f"http://127.0.0.1:{live['port']}/stop", data=b"{}", method="POST",
                                             headers={"X-Token": live["token"]})
                urllib.request.urlopen(req, timeout=5).read()
                server.join(10)
                self.assertFalse(server.is_alive())

    def test_status_shows_no_age_before_the_first_refresh(self):
        h = bare(tempfile.gettempdir())
        h.asked, h.device, h.gpu, h.gpu_used, h.gpu_load_seconds, h.gpu_releases = 0, None, None, time.monotonic(), [], 0
        s = h.status()
        self.assertIsNone(s["last_refresh_age_seconds"])
        self.assertIsNone(s["keeper_error"])


@unittest.skipIf(holder is None or os.name != "nt", "a reader blocks a replace only on Windows")
class ReplaceTests(unittest.TestCase):
    def test_live_json_is_replaced_once_a_brief_reader_lets_go(self):
        with tempfile.TemporaryDirectory() as folder:
            dest, tmp = Path(folder) / "LIVE.json", Path(folder) / "LIVE.json.tmp"
            dest.write_text("old", encoding="utf-8")
            tmp.write_text("new", encoding="utf-8")
            fh = open(dest, encoding="utf-8")
            threading.Timer(0.2, fh.close).start()
            holder.replace_file(tmp, dest)
            self.assertEqual(dest.read_text(encoding="utf-8"), "new")


@unittest.skipIf(holder is None, "holder needs numpy")
class LivePacketFillTests(unittest.TestCase):
    """ranked counted the lines overlapping chunks share, stopped early, and left render short of chunks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "proj"
        self.source = {f"m{f}.py": [f"average_{f}_{i} = rows[{i}]" + " + 1" * (i * f % 7) for i in range(1, 301)] for f in range(8)}
        for rel, lines in self.source.items():
            write(self.root / rel, "\n".join(lines) + "\n")
        write(self.base / "LIVE.json", json.dumps({"root": str(self.root), "card": "fake"}))
        write(self.base / "q.md", "average rows")
        self.h = bare(self.root)
        self.h.device, self.h.terms = "fake", holder.mp.TermCounts(holder.TERM_CHARS)
        self.h.embed = lambda texts: np.ones((len(texts), 4), dtype=np.float32)   # ties: neighbours rank together
        self.h.refresh()

    def packet(self, limit, wide=0):
        """The packets of --live-index: the real client and the real ranked, with only the HTTP call left out."""
        def ask(index, path, payload):
            out = {"/refresh": lambda: {"changed_files": 0},
                   "/chunks": lambda: self.h.ranked(payload["report"], payload["max_bytes"], payload["code_first"])}[path]()
            return json.loads(json.dumps(out))
        out = self.base / "out"
        with mock.patch.object(holder.mp, "ask_holder", ask), mock.patch.object(count, "bind_root", return_value=self.root):
            row = holder.mp.build_live(self.root, self.base, [self.base / "q.md"], out, limit, wide)[0]
        self.assertTrue(row["ok"], row)
        return [p.read_text(encoding="utf-8") for p in [out / "q.md"] + ([out / "wide" / "q.md"] if wide else [])]

    def check(self, text, limit):
        shown, rel = [], None
        for line in text.split("## Code chosen", 1)[1].split("\n")[1:]:
            if line.startswith("### "):
                rel = line[4:].split(" lines ")[0]
            elif line:
                shown.append((rel, int(line[:5])))
                self.assertEqual(line[7:], self.source[rel][shown[-1][1] - 1])
        self.assertEqual(len(shown), len(set(shown)), "a source line is shown twice")
        chunk = max(len(t.encode("utf-8")) + 8 * 40 + 40 for t in self.h.texts)      # the largest, numbered and headed
        size = len(text.encode("utf-8"))
        self.assertLessEqual(size, limit)
        self.assertGreater(size, limit - chunk, f"{size} of {limit} bytes used; the largest chunk is {chunk}")

    def test_a_live_packet_is_filled_to_within_one_chunk_of_the_limit(self):
        for candidates in (holder.CANDIDATES, 70):              # every chunk ranked, and the table of a larger corpus
            for limit in (8_000, 24_000, 60_000):
                with self.subTest(limit=limit, candidates=candidates), mock.patch.object(holder, "CANDIDATES", candidates):
                    self.h.small = {}
                    self.check(self.packet(limit)[0], limit)

    def test_narrow_and_wide_live_packets_are_both_filled(self):
        for text, limit in zip(self.packet(8_000, 24_000), (8_000, 24_000)):
            with self.subTest(limit=limit):
                self.check(text, limit)

    def test_ranked_still_sends_whole_chunks(self):
        """A chunk render passes over is not shown, so its neighbour must still carry the lines they share."""
        spans = {(rel, a, b) for rel, r in self.h.files.items() for a, b, _ in r["c"]}
        self.assertEqual({tuple(c[:3]) for c in self.h.ranked("average rows", 24_000)["chunks"]} - spans, set())


class MeasuredLock:
    """An RLock that notes the most memory newly allocated while it was held (numpy reports its arrays to tracemalloc)."""

    def __init__(self):
        self.lock, self.depth, self.most = threading.RLock(), 0, 0

    def __enter__(self):
        self.lock.acquire()
        self.depth += 1
        if self.depth == 1:
            tracemalloc.reset_peak()
            self.start = tracemalloc.get_traced_memory()[0]

    def __exit__(self, *exc):
        if self.depth == 1:
            self.most = max(self.most, tracemalloc.get_traced_memory()[1] - self.start)
        self.depth -= 1
        self.lock.release()


@unittest.skipIf(holder is None, "holder needs numpy")
class SmallReindexCostTests(unittest.TestCase):
    """P1-7: a re-index of one file copied every vector while it held the lock, and left one more shard."""
    DIM = 64

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.index = Path(self.tmp.name) / "proj", Path(self.tmp.name) / "index"
        write(self.root / "a.py", "start = 0\n")

    def embed(self, texts):
        out = np.stack([np.random.default_rng(list(t.encode("utf-8"))).random(self.DIM, dtype=np.float32) for t in texts])
        return (out / np.linalg.norm(out, axis=1, keepdims=True)).astype(np.float16)

    def held(self):
        """A real Held on a real index folder; only the embedder is faked."""
        with mock.patch.object(holder.Held, "embed", lambda _, texts: self.embed(texts)):
            h = holder.Held(self.root, self.index, "model")
        atexit.unregister(h.saver.close)
        h.embed, h.device = self.embed, "fake"
        return h

    def start(self, rows):
        s = holder.save.Saver(self.index, "model", 256)
        atexit.unregister(s.close)
        count.bind_root(self.root, self.index)
        vec = np.random.default_rng(1).random((rows, self.DIM), dtype=np.float32)
        s.add([f"old{i}" for i in range(rows)], vec, [f"old.py\nold {i}" for i in range(rows)])
        s.close()
        return self.held()

    def edit(self, h, i):
        write(self.root / "a.py", f"value_{i} = {i}\n" + "x = 1\n" * (i % 7))
        h.refresh()

    def answers(self, h):
        return [h.ranked("value_3 = 3", 4000), {**h.ask("value_5 = 5", 4000), "seconds": 0}, h.find("value_"), h.lines("a.py", 1, 9)]

    def test_a_small_reindex_does_not_copy_the_matrix_under_the_lock(self):
        """20,000 rows of 64 are 5.1 MB: that much was copied under the lock at each edit, now well under 1/20 of it."""
        h = self.start(20_000)
        h.lock = MeasuredLock()
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        for i in range(3):
            self.edit(h, i)
        self.assertLess(h.lock.most, h.vec.nbytes / 20, f"{h.lock.most:,} bytes allocated under the lock; the matrix is {h.vec.nbytes:,}")
        # also at the edit that needs a larger array: the spare rows are used up first
        with mock.patch.object(holder, "SPARE_ROWS", 0), mock.patch.object(holder, "SPARE_SHARE", 10 ** 9):
            h.store, h.lock.most = None, 0
            self.edit(h, 3)
        self.assertLess(h.lock.most, h.vec.nbytes / 20, f"{h.lock.most:,} bytes allocated under the lock while growing")

    def test_answers_and_shards_after_many_small_reindexes(self):
        """60 edits: 61 shards before, at most 16 now, and every answer is the one a full copy of the matrix gives."""
        with mock.patch.object(holder, "SPARE_ROWS", 5):              # grows many times
            h = self.start(200)
            plain = h.vec.copy()
            for i in range(60):
                before = len(h.hashes)
                self.edit(h, i)
                plain = np.vstack([plain, self.embed(h.texts[before:]).astype(np.float32)])     # the way it was done
                self.assertTrue(np.array_equal(h.vec, plain))
                got, grown = self.answers(h), h.vec
                h.vec, h.small = plain, {}
                self.assertEqual(self.answers(h), got)
                h.vec, h.small = grown, {}
        self.assertLessEqual(len(h.saver.manifest["shards"]), 16)
        again = self.held()                                           # a restart reads the same rows in the same order
        self.assertEqual((again.hashes, again.texts), (h.hashes, h.texts))
        self.assertTrue(np.array_equal(again.vec, h.vec))
        self.assertEqual(self.answers(again), self.answers(h))

    def test_rows_added_by_another_reindex_while_the_array_grows_are_kept(self):
        h = bare(self.root)
        h.embed = lambda texts: self.embed(texts)[:, :4]
        for name in "bcd":
            write(self.root / f"{name}.py", f"{name} = 1\n")
        h._reindex(["a.py"])
        real, nested = np.empty, ["c.py", "b.py"]

        def empty(*args, **kw):                                       # the copy runs without the lock, so another one can finish
            out = real(*args, **kw)
            if nested:
                h._reindex([nested.pop()])
            return out
        with mock.patch.object(holder, "SPARE_ROWS", 0), mock.patch.object(holder.np, "empty", empty):
            h.store = None
            h._reindex(["d.py"])
        self.assertEqual(len(h.hashes), 4)
        self.assertEqual(sorted(h.files), ["a.py", "b.py", "c.py", "d.py"])
        self.assertTrue(np.array_equal(h.vec, h.embed(h.texts).astype(np.float32)))


if __name__ == "__main__":
    unittest.main()
