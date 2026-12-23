"""Save step for prefetch indexing : progress goes to the SSD in small finished pieces.

Nothing is held in memory beyond one shard (4,096 vectors, about 3 MB, and the text of their chunks). Each full shard
is written to a temporary name and renamed, so a file on disk is always whole. A file's record is written only after
every chunk of it is in a shard the manifest lists. A record found without its chunks is dropped on loading, so that
file is done again.
So a crash or a kill loses at most the shard in progress, and a restart carries on from the last one.
On a normal end, a stop request or Ctrl-C, the part-filled shard is written too (the dump at process end).
The holder writes a small shard at each change. Once MERGE_AT small ones stand at the end of the list they are merged,
in order: new files first, then the manifest, both flushed to the disk, then the old files are removed. A kill in
between loses nothing.

Layout of an index folder:
  manifest.json         model, vector size, shard list, totals: replaced whole each time a shard closes, before the records
  vectors-00001.npy     one shard of vectors (float16), with hashes-00001.txt naming each row's chunk
  texts-00001.json      the text of each row's chunk, in the same row order (one JSON list)
  files.jsonl           one line per finished file: path, size, modified time, and its chunks (first line, last line, hash)
  writer.lock           empty; locked by the one process writing this folder, so a second writer is refused
"""
import atexit
import errno
import json
import os
import weakref
from pathlib import Path

try:
    import fcntl                                 # not on Windows
except ImportError:
    fcntl = None

import numpy as np

SHARD_ROWS = 4096
MERGE_AT = 16             # shards under half of SHARD_ROWS at the end of the list before they are merged


def shard_files(n):
    return f"texts-{n:05d}.json", f"vectors-{n:05d}.npy", f"hashes-{n:05d}.txt"


def to_disk(fd):
    """Force a written file onto the disk. On macOS fsync stops at the drive's cache, so ask for the full one there."""
    if hasattr(fcntl, "F_FULLFSYNC"):
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError:
            pass                                 # a file system without it (a network share): the plain one below
    os.fsync(fd)


_locks = weakref.WeakValueDictionary()    # index folder -> the lock this process holds on it


class _Lock:
    """One writing process per index folder. The system drops the lock when the process ends, however it ends,
    so a kill leaves nothing to clear. The Savers of one process share it; it goes when the last of them closes."""

    def __init__(self, folder):
        self.failed = []                         # Savers of this process whose close failed
        self.fd = os.open(folder / "writer.lock", os.O_RDWR | os.O_CREAT)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(self.fd)
            self.fd = None
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK):
                raise SystemExit(f"{folder} is being written by another process; wait for it to end or use another folder") from None
            raise SystemExit(f"{folder} cannot be locked, so two writers could damage it ({exc}); keep the index on a local disk") from exc

    def __del__(self):
        if getattr(self, "fd", None) is not None:
            os.close(self.fd)


class Saver:
    def __init__(self, folder, model_tag, max_tokens):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        key = os.path.normcase(os.path.realpath(self.dir))
        self.lock = _locks.get(key)              # before anything is read: a second process must not even load the manifest
        if self.lock is None:
            self.lock = _locks[key] = _Lock(self.dir)
        # every plain attribute first: the sweep and the journal repair below call methods that read them
        self.stale = []                          # shard files merged into another one and not removed yet
        self.reservation = None                  # set by the holder: then records and new shards go through it
        self.done = {}                           # relative path -> (size, modified time) of finished files
        self.torn = False                        # the last journal append failed, perhaps in the middle of a record
        self.rows, self.hashes, self.texts, self.pending, self.waiting, self.ready = [], [], [], set(), [], []
        self.held = set()                        # paths with a record in waiting: the list is searched only for these
        self.unlisted = False                    # a shard is on disk that the manifest there does not list yet
        self.seconds = 0.0
        self.closed = False
        self.known = set()                       # hashes of every chunk already on disk
        self.counts = {}                         # shard number -> rows in it
        self.manifest = {"model": model_tag, "max_tokens": max_tokens, "dim": None, "shards": [], "vectors": 0, "files": 0}
        m = self.dir / "manifest.json"
        if m.is_file():
            old = json.loads(m.read_text(encoding="utf-8"))
            if (old.get("model"), old.get("max_tokens")) != (model_tag, max_tokens):
                raise SystemExit(f"{self.dir} was built with {old.get('model')} at {old.get('max_tokens')} tokens; use another folder")
            self.manifest = old
        self._load_hashes()
        # only once this one can open, and before its first write or removal: a refused one must leave the old one its rows
        for old in self.lock.failed:             # this one takes over: a late close of the old one would put its older list back
            old.closed, old.lock = True, None
        self.lock.failed.clear()
        last = max(self.counts, default=0)       # a merge's old shards all have lower numbers than the ones it made
        for name in sorted(os.listdir(self.dir)):    # left by a kill after a merge's manifest, or by a removal that failed
            number = name.split(".")[0].rpartition("-")[2]
            if number.isdecimal() and int(number) < last and int(number) not in self.counts:
                if (name[:-4] if name.endswith(".tmp") else name) in shard_files(int(number)) and not self._remove(name):
                    self.stale.append(name)      # open in another program: tried again after the next write
        self._replay()
        atexit.register(self.close)

    def _load_hashes(self):
        """The chunks of every shard the manifest lists."""
        self.known, self.counts = set(), {}
        for n in self.manifest["shards"]:
            names = (self.dir / shard_files(n)[2]).read_text(encoding="ascii").split()
            self.counts[n] = len(names)
            self.known.update(names)

    def _replay(self):
        """Read the journal of finished files, end a cut-off line and write off the files whose chunks are lost."""
        m, f = self.dir / "manifest.json", self.dir / "files.jsonl"
        if f.is_file():
            line, lost = b"\n", {}               # an empty journal has no cut-off line to end
            with open(f, "rb") as fh:            # line by line: the journal grows with every edit; bytes, as a cut can leave any
                for line in fh:
                    try:
                        r = json.loads(line)
                        lost.pop(r["p"], None)
                        if r.get("deleted"):
                            self.done.pop(r["p"], None)
                        else:
                            self.done[r["p"]] = (r["s"], r["m"])
                            if any(c[2] not in self.known for c in r["c"]):
                                lost[r["p"]] = [c[2] for c in r["c"]]
                    except ValueError:
                        pass                     # a line cut off by a crash: that file is simply done again
            if not line.endswith(b"\n"):         # the last line read
                with open(f, "a", encoding="utf-8") as fh:
                    fh.write("\n")               # end a cut-off line, or it would swallow the next record
            if lost:                             # chunks in no listed shard: removed in the journal too, which holder.py reads
                if m.is_file():                  # another program may have closed a shard since the list was read
                    new = json.loads(m.read_text(encoding="utf-8"))
                    if new["shards"] != self.manifest["shards"]:
                        self.manifest = new
                        self._load_hashes()
                        lost = {path: hashes for path, hashes in lost.items() if not self.known.issuperset(hashes)}
                self._records([{"p": path, "deleted": True} for path in sorted(lost)])
            self.manifest["files"] = len(self.done)

    def add(self, hashes, vectors, texts):
        """Queue newly embedded chunks with their text; a full shard is written at once. The text is kept so a
        restart can reload everything from this folder without opening the project again."""
        for h, v, x in zip(hashes, vectors, texts):
            self.rows.append(v)
            self.hashes.append(h)
            self.texts.append(x)
            self.pending.add(h)
        while len(self.rows) >= SHARD_ROWS:
            self._write(SHARD_ROWS)

    def add_file(self, record):
        """Queue a finished file. It is written once all its chunks are on disk."""
        if record["p"] in self.held:             # an older version still waits: it must not be written after this one
            self.waiting = [r for r in self.waiting if r["p"] != record["p"]]
            self.held.discard(record["p"])
        if any(c[2] in self.pending for c in record["c"]):
            self.waiting.append(record)          # looked at again only when a shard is written
            self.held.add(record["p"])
            return
        self.ready.append(record)                # nothing to wait for: written in small batches
        if len(self.ready) >= 200:
            if self.unlisted:                    # the last manifest write failed: it comes before any record
                self._manifest()
            self._records(self.ready)
            self.ready = []

    def _write(self, count):
        import time
        t = time.perf_counter()
        vec = np.stack(self.rows[:count]).astype(np.float16)
        names = self.hashes[:count]
        n = self._next()
        self._shard(n, vec, names, self.texts[:count])
        del self.rows[:count], self.hashes[:count], self.texts[:count]
        self.known.update(names)
        self.pending.difference_update(names)
        self.manifest["shards"].append(n)
        self.unlisted = True
        self.manifest["vectors"] += len(names)
        self.manifest["dim"] = int(vec.shape[1])
        self._commit()
        self._merge()
        self.seconds += time.perf_counter() - t

    def _next(self):
        n = max(self.counts, default=0) + 1
        while self.reservation and any(f"{kind}-{n:05d}.{end}" in self.reservation.handles
                                       for kind, end in (("texts", "json"), ("vectors", "npy"), ("hashes", "txt"))):
            n += 1                               # a killed write left this number and the holder reserved it: it cannot be replaced
        return n

    def _shard(self, n, vec, names, bodies, flush=True):
        """Write one shard's three files. The manifest is not touched."""
        for name in shard_files(n):
            tmp = self.dir / (name + ".tmp")
            with open(tmp, "wb") as fh:
                if name.endswith(".npy"):
                    np.save(fh, vec)
                elif name.startswith("texts"):
                    # a lone surrogate has no UTF-8 form: it becomes \udXXX, which JSON reads back as the same character
                    fh.write(json.dumps(bodies, ensure_ascii=False).encode("utf-8", "backslashreplace"))
                else:
                    fh.write(("\n".join(names) + "\n").encode("ascii"))
                if flush:
                    fh.flush()
                    to_disk(fh.fileno())
            self._replace(tmp, name)
            if self.reservation:
                self.reservation.hold(name)
        self.counts[n] = len(names)

    def _merge(self):
        """Merge the small shards at the end of the list once there are MERGE_AT. Row order stays the same, so equal
        scores still rank as they did. A merged shard has at least half of SHARD_ROWS, except the last, and never more
        than all. Everything is saved before this starts, so a failure costs nothing: the next write tries again."""
        shards, half = self.manifest["shards"], SHARD_ROWS // 2
        first = len(shards)
        while first and self.counts[shards[first - 1]] < half:
            first -= 1
        old, made = shards[first:], []
        if len(old) >= MERGE_AT:
            groups = [[]]
            for n in old:
                if sum(self.counts[m] for m in groups[-1]) >= half:
                    groups.append([])
                groups[-1].append(n)
            try:
                for group in groups:
                    made.append(self._next())
                    self.counts[made[-1]] = 0    # the number is taken, even if this fails
                    self._shard(made[-1], *self._read(group), flush=True)     # on the disk before the only other copy goes
                self.manifest["shards"] = shards[:first] + made
                self.unlisted = True
                self.stale += [name for n in old for name in shard_files(n)]
                self._manifest()
            except (OSError, ValueError):
                if self.manifest["shards"] is shards:
                    self.stale += [name + end for n in made for name in shard_files(n) for end in ("", ".tmp")]
        if self.stale and not self.unlisted:     # the manifest on disk lists none of them
            self.stale = [name for name in self.stale if not self._remove(name)]

    def _read(self, group):
        """The rows of these shards in order: vectors, hashes, texts."""
        vec, names, bodies = [], [], []
        for n in group:
            texts, vectors, hashes = (self.dir / name for name in shard_files(n))
            vec.append(np.load(vectors))
            names += hashes.read_text(encoding="ascii").split()
            bodies += json.loads(texts.read_text(encoding="utf-8"))
            if not sum(len(v) for v in vec) == len(names) == len(bodies):
                raise ValueError(f"the three files of shard {n} differ in length")
        return np.concatenate(vec), names, bodies

    def _remove(self, name):
        """Remove a merged shard's file. False while another program has it open."""
        handle = self.reservation and self.reservation.handles.pop(name, None)
        if handle:
            self.reservation.k32.CloseHandle(handle)
        try:
            os.unlink(self.dir / name)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        return True

    def _commit(self):
        """The shard list first, then the records that rely on it: a kill in between only means files done again."""
        self._manifest()
        files = self.manifest["files"]
        self._files()
        if self.manifest["files"] != files:
            self._manifest()                     # the file total, known only now

    def _manifest(self):
        tmp = self.dir / "manifest.json.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(self.manifest))
            fh.flush()                           # before the rename: a power cut must not leave an empty list, or one naming removed shards
            to_disk(fh.fileno())
        self._replace(tmp, "manifest.json")
        self.unlisted = False

    def _replace(self, tmp, name):
        import time
        for attempt in range(10):
            try:
                os.replace(tmp, self.dir / name)
                break
            except PermissionError:              # Windows: a reader has the manifest open, or a scanner the new file, for a moment
                if attempt == 9:
                    raise
                time.sleep(0.05)

    def _files(self):
        """Called when a shard is written or the run ends: write every record that no longer waits for a chunk.
        (The first version ran this for every file, which re-read the whole waiting list each time and slowed
        a 160,000-file build to about 85 files a second.)"""
        ready = self.ready + [r for r in self.waiting if not any(c[2] in self.pending for c in r["c"])]
        self._records(ready)
        self.ready = []                          # only once written: a failed append keeps them for the next try
        self.waiting = [r for r in self.waiting if any(c[2] in self.pending for c in r["c"])]
        self.held = {r["p"] for r in self.waiting}

    def remove_files(self, paths):
        """Append removals to the same journal as additions. Keep shared vectors for reuse."""
        gone = set(paths)
        if not gone:
            return
        self.ready = [r for r in self.ready if r["p"] not in gone]
        self.waiting = [r for r in self.waiting if r["p"] not in gone]
        self._records([{"p": path, "deleted": True} for path in sorted(gone)])

    def _records(self, ready):
        if not ready:
            return
        lines = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in ready)
        journal = self.dir / "files.jsonl"
        if self.torn and journal.is_file() and journal.stat().st_size:      # reading is allowed beside the reserved handle
            with open(journal, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":         # end the cut-off line, or it would swallow the first record of this try
                    lines = "\n" + lines
        self.torn = True
        if self.reservation and self.reservation.append_handle:
            self.reservation.append(lines)
        else:
            with open(journal, "a", encoding="utf-8") as fh:
                fh.write(lines)
        self.torn = False
        for r in ready:
            if r.get("deleted"):
                self.done.pop(r["p"], None)
            else:
                self.done[r["p"]] = (r["s"], r["m"])
        self.manifest["files"] = len(self.done)

    def close(self):
        """The dump at process end: write what is left, however the run ended."""
        if self.closed:
            return
        whole = min(len(self.rows), len(self.hashes), len(self.texts))
        del self.rows[whole:], self.hashes[whole:], self.texts[whole:]     # Ctrl-C inside add() left a row without its hash or text: its file is done again
        try:
            try:
                if self.rows:
                    self._write(len(self.rows))
            except Exception:
                self._commit()                   # the last shard failed: the manifest and the ready records are still saved
                raise
            self._commit()
        except BaseException:
            if self.lock and self not in self.lock.failed:
                self.lock.failed.append(self)
            raise
        self.closed = True                       # only once written: a failed close can be tried again
        self.lock = None                         # and only then may another process take the folder
