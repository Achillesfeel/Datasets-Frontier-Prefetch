"""Holder : keep a directory's index warm in RAM, fold changes in, and answer exact questions.

  holder.py start ROOT INDEX --model DIR [--count COUNT_INDEX] [--every 300] [--ram-mb 3000] [--port 0]
                  [--gpu-idle 30] [--card-timeout 60] [--reserve] [--opening WORD]
  holder.py keep  (the same arguments)     run start, and start it again after an unexpected failure; not after a
                                           stop through the bridge, nor after an error that every start would
                                           repeat. A signal such as kill counts as a failure: keep starts it again

It loads the index from its SSD copy (never the project), then stays up. While it runs:
  - LIVE.json in INDEX is the notice: process, port, token, what is held, since when, and whether it is refreshing.
    It is written and removed only under the lock in LIVE.lock beside it, which a lane's close shares. A holder that
    cannot take that lock for its first notice does not start. --opening is the word of the lane open that started
    this holder; it is published in the notice so that lane's close knows its own holder.
  - Every --every seconds, and when asked, it walks ROOT (nothing opened), re-reads only files whose size or
    modified time changed, embeds only chunks it has never seen, and writes them to the SSD copy as well.
  - Each answer about a file first checks that one file's size and time on disk. A changed file is re-read then
    and there, and the answer says so. A same-size edit with an unchanged timestamp can evade this check, so
    confirm does not rely on it: it reads the file itself every time, without embedding anything.
It listens on this computer only, needs the token from LIVE.json, changes nothing in ROOT, and never loads a file
that looks like a secret. Use bridge.py to talk to it.
On Windows, LIVE.json and its token are protected only by the access rights of the INDEX folder: keep INDEX where
other users of the computer cannot read. Elsewhere the file is readable by its owner only.
"""
import argparse
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import secrets
import signal
import socket
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path, PureWindowsPath

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge  # noqa: E402     (standard library only: the lock on LIVE.json that every writer of it shares)
import count  # noqa: E402
import embed as gpu  # noqa: E402
import index as indexer  # noqa: E402
import meaning_packet as mp  # noqa: E402
import reservation  # noqa: E402
import save  # noqa: E402

CANDIDATES = 2000
CACHE_CHARS = 4_000_000                   # most chunk text one cached keyword index may cover
TABLE_CHUNKS = 10_000                     # most chunks one keyword table may cover, when they are more than CANDIDATES
TABLE_CHARS = 8_000_000                   # and most text, paths included
TERM_CHARS = 8_000_000                    # most text the word counts kept for ask and for larger corpora may cover
BATCH_SECONDS = 2.0                      # a batch starts no further report after this long
SPARE_ROWS, SPARE_SHARE = 1024, 8        # spare rows in the vector array: this many, or one for every 8 held if that is more
REFRESH_WAIT = 240.0                     # longest a /refresh waits for a running refresh before it gives up
DRAIN_BYTES = 64_000_000                 # most of a refused body that is read and dropped so the client can read the error
# A notice draft a holder writes, so one a killed holder left may be cleared: LIVE.json.tmp from earlier versions, and
# LIVE.json.<8 hex>.tmp (tmp_name). No other name: a file a person or another tool put beside the notice is theirs.
OLD_NOTE_DRAFT = re.compile(r"LIVE\.json(?:\.[0-9a-f]{8})?\.tmp")


def replace_file(tmp, dest, tries=20, pause=0.05):
    """os.replace, tried again for about a second: on Windows a reader holding dest open makes it fail for a moment."""
    for n in range(tries):
        try:
            return os.replace(tmp, dest)
        except PermissionError:
            if os.name != "nt" or n == tries - 1:     # elsewhere a refusal is permanent: no wait
                raise
            time.sleep(pause)


def body_of(text):
    return text.split("\n", 1)[1] if "\n" in text else text


class Held:
    store = None                          # the array self.vec is the filled part of; None until spare rows are needed

    def __init__(self, root, index, model, count_index=None):
        t = time.perf_counter()
        self.root, self.dir = count.bind_root(root, index, create=False), Path(index)
        self.lock = threading.RLock()
        made = json.loads((self.dir / "manifest.json").read_text(encoding="utf-8"))
        name = Path(os.path.abspath(model)).name            # `.` has no name of its own; the manifest's spelling stays, where it is this folder
        kept = PureWindowsPath(str(made.get("model") or "")).name
        if kept and (kept.casefold() == name.casefold() if os.name == "nt" else kept == name):
            name = made["model"]
        self.saver = save.Saver(self.dir, name, made["max_tokens"])
        m = self.saver.manifest
        self.vec, sizes = None, []
        if m["shards"]:
            parts = [np.load(self.dir / f"vectors-{n:05d}.npy") for n in m["shards"]]
            sizes = [len(p) for p in parts]
            rows = sum(sizes)
            self.store = self._array(rows, parts[0].shape[-1])
            self.vec = np.concatenate(parts, out=self.store[:rows])
            del parts
        hashes = [(self.dir / f"hashes-{n:05d}.txt").read_text(encoding="ascii").split() for n in m["shards"]]
        texts = [json.loads((self.dir / f"texts-{n:05d}.json").read_text(encoding="utf-8")) for n in m["shards"]]
        for n, size, h, x in zip(m["shards"], sizes, hashes, texts):
            if not size == len(h) == len(x):               # a cut-off write or a restored file: every later row would be another chunk's
                raise ValueError(f"shard {n:05d} of the index does not agree with itself: {size} vectors, {len(h)} hashes "
                                 f"and {len(x)} texts; build the index again")
        self.hashes = [h for part in hashes for h in part]
        self.texts = [x for part in texts for x in part]
        self.row = {h: i for i, h in enumerate(self.hashes)}
        self.files, self.where = {}, {}
        # code_first -> (rows, chunks, Keywords) of a small corpus, ("table", code_first) -> _table() of a larger one.
        self.small = {}                                    # replaced on any change
        self.terms = mp.TermCounts(TERM_CHARS)             # keyed by content, so it outlives changes
        if (self.dir / "files.jsonl").exists():
            self._load_files()
        self.copies = None                                 # None: no count index was loaded; one with no copies gives {}
        self.copy_stamps = {}
        if count_index:
            count.bind_root(root, count_index, create=False)
            files, hashes = count.load(count_index)
            groups = {}
            for rel, size, mtime, secret in files:
                row = hashes.get(rel)
                if not secret and row and row[:2] == (size, mtime):
                    self.copy_stamps[rel] = row[:2]
                    groups.setdefault(row[2], []).append(rel)
            self.copies = {rel: members for members in groups.values() if len(members) > 1 for rel in members}
        self.model, self.max_tokens = model, m["max_tokens"]
        self.gpu_lock, self.gpu, self.device = threading.Lock(), None, None
        self.gpu_loads, self.gpu_releases, self.gpu_load_seconds, self.gpu_used = [], 0, [], time.monotonic()
        self.embedding = None
        warm = self.embed(["warm up"])
        if self.vec is None:
            self.vec = np.empty((0, warm.shape[1]), dtype=np.float32)
        self.load_seconds = time.perf_counter() - t
        self.asked, self.refreshing, self.last_refresh, self.refreshed_at = 0, False, None, None
        self.refreshed_wall = None                         # wall-clock time of that refresh: monotonic stops while the computer sleeps
        self.refresh_lock = threading.Lock()               # one refresh at a time; a caller that meets one waits for it
        self.keeper_error = self.card_keeper_error = None  # the last error each keeper thread survived, with its time

    def _load_files(self):
        with open(self.dir / "files.jsonl", encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                self._set_file(r)

    def embed(self, texts):
        """Embed on the card, loading the model first if it was released. Every load is timed."""
        with self.gpu_lock:
            self.embedding = (time.monotonic(), len(texts))    # set before the load: a stuck load must show in stalled() too
            try:
                if self.gpu is None:
                    t = time.perf_counter()
                    self.gpu = gpu.Gpu(self.model, device="auto", max_tokens=self.max_tokens, token_budget=4096)
                    self.device = self.gpu.device
                    self.gpu_load_seconds.append(round(time.perf_counter() - t, 2))
                    self.embedding = (time.monotonic(), len(texts))    # the embedding gets its whole allowance after a load
                try:
                    return self.gpu.embed(texts)
                finally:
                    self.gpu_used = time.monotonic()
            finally:
                self.embedding = None

    def stalled(self, base, per_text):
        """Seconds an embedding has run past its allowance (base + per_text per text), or 0. Read without the lock."""
        e = self.embedding
        if not e:
            return 0, 0
        over = time.monotonic() - e[0] - (base + per_text * e[1])
        return (over, e[1]) if over > 0 else (0, 0)

    def release_gpu(self, idle):
        """Free the card's memory when nothing was embedded for `idle` seconds. The index stays in RAM; only
        a question that needs a new embedding (ask, or a changed file) pays one reload."""
        if not self.gpu_lock.acquire(blocking=False):      # an embedding is running: nothing to release, and the
            return False                                   # watchdog must never wait behind a card that may be stuck
        try:
            if self.gpu is not None and time.monotonic() - self.gpu_used >= idle:
                self.gpu = None
                import gc
                gc.collect()
                self.gpu_releases += 1
                return True
            return False
        finally:
            self.gpu_lock.release()

    def _set_file(self, r):
        self.small = {}
        old = self.files.get(r["p"])
        if old:
            for a, b, h in old["c"]:
                places = self.where.get(h)
                if places:
                    places[:] = [p for p in places if p[0] != r["p"]]
        if r.get("deleted"):
            self.files.pop(r["p"], None)
            return
        self.files[r["p"]] = r
        for a, b, h in r["c"]:
            self.where.setdefault(h, []).append((r["p"], a, b))

    def ram_mb(self):
        return (self.vec.nbytes + sum(len(x) for x in self.texts)) / 1e6

    # ---- the vector array -------------------------------------------------------------------------------------

    @staticmethod
    def _array(rows, width):
        """An array for this many rows and some spare. The spare part takes no RAM until it is written."""
        return np.empty((rows + max(SPARE_ROWS, rows // SPARE_SHARE), width), dtype=np.float32)

    def _fits(self, more):
        return self.store is not None and self.vec.base is self.store and len(self.vec) + more <= len(self.store)

    def _make_room(self, more):
        """See that `more` rows fit. The matrix is copied without the lock, so questions go on: filled rows never
        change, and only rows another re-index added meanwhile are copied under it."""
        with self.lock:
            if self._fits(more):
                return
            old = self.vec
        n = len(old)
        store = self._array(n + more, old.shape[1])
        store[:n] = old
        with self.lock:
            rows = len(self.vec)
            if not self._fits(more) and rows <= len(store):
                store[n:rows] = self.vec[n:]
                self.store, self.vec = store, store[:rows]

    # ---- keeping current --------------------------------------------------------------------------------------

    def _reindex(self, rels, unread=None):
        """Re-read these files, embed chunks never seen, update RAM and the SSD copy. Returns how many chunks were new.
        A file that cannot be read keeps its old record; its path is added to `unread` when that list is given."""
        new_h, new_t, records, met = [], [], [], set()
        for rel in rels:
            p = self.root / rel
            try:
                st = p.stat()
                cs = indexer.file_chunks(mp.code_packet.decode(p.read_bytes())[0])
            except OSError:
                if unread is not None:
                    unread.append(rel)
                continue
            for a, b, body, h in cs:
                if h not in self.row and h not in met:
                    met.add(h)
                    new_h.append(h)
                    new_t.append(f"{rel}\n{body}")
            records.append({"p": rel, "s": st.st_size, "m": st.st_mtime_ns, "c": [[c[0], c[1], c[3]] for c in cs]})
        if new_h:
            vec = self.embed(new_t)
            stored = False
            while not stored:
                self._make_room(len(new_h))
                with self.lock:
                    if not self._fits(len(new_h)):                             # another re-index took the room
                        continue
                    stored = True
                    keep = [j for j, h in enumerate(new_h) if h not in self.row]   # another re-index may have added some
                    if len(keep) < len(new_h):                                     # while this one was embedding
                        new_h, new_t, vec = [new_h[j] for j in keep], [new_t[j] for j in keep], vec[keep]
                    if new_h:
                        self.small = {}
                        self.saver.add(new_h, vec, new_t)
                        rows = len(self.vec)
                        self.store[rows:rows + len(new_h)] = vec
                        self.vec = self.store[:rows + len(new_h)]
                        for h, x in zip(new_h, new_t):
                            self.row[h] = len(self.hashes)
                            self.hashes.append(h)
                            self.texts.append(x)
        with self.lock:                                    # one writer at a time: a refresh and a question cannot race for a shard
            for r in records:
                self._set_file(r)
                self.saver.add_file(r)
            if self.saver.rows:
                self.saver._write(len(self.saver.rows))    # changes go to the SSD copy at once, not at the next full shard
        return len(new_h)

    def refresh(self, wait=True):
        """Walk the tree (nothing opened), fold in what changed, drop what was deleted.
        A caller that meets a running refresh waits for it (up to REFRESH_WAIT), then runs its own, because edits may
        postdate the running one: the answer always means 'folded in as of now'. With wait=False it returns at once."""
        t0 = time.perf_counter()
        waited = not self.refresh_lock.acquire(blocking=False)
        if waited and (not wait or not self.refresh_lock.acquire(timeout=REFRESH_WAIT)):
            return {"already_refreshing": True}
        self.refreshing = True
        t = time.perf_counter()
        try:
            with self.lock:
                before = list(self.files)                  # a file a question indexes during the walk is not a deleted one
            seen, changed, skipped = set(), [], Counter()
            for rel, size, mtime, secret in count.walk(str(self.root), prune=mp.folder_packet.packet.SKIP_FOLDERS, skipped=skipped):
                if secret or Path(rel).suffix.lower() not in mp.CODE or size > mp.MAX_FILE_BYTES or size == 0:
                    continue
                if any(part in mp.folder_packet.packet.SKIP_FOLDERS for part in rel.split("/")[:-1]):
                    continue
                seen.add(rel)
                r = self.files.get(rel)
                if not r or (r["s"], r["m"]) != (size, mtime):
                    changed.append(rel)
            if not self.root.is_dir():                     # whatever the walk counted: a missing root does not show files are gone
                raise OSError("the project folder cannot be reached; the index is kept as it was")
            if before and not seen and not skipped["inaccessible"]:    # so does a drive that is not plugged in: it lists as an empty folder
                raise OSError("the project folder holds no text files now, as when a drive is not plugged in; the index is kept as it was")
            gone = [rel for rel in before if rel not in seen]
            if skipped["inaccessible"]:                    # a folder that could not be listed does not show its files are gone
                gone = [rel for rel in gone if not self.may_remain(rel)]
            with self.lock:
                self.saver.remove_files(gone)
                for rel in gone:
                    self._set_file({"p": rel, "deleted": True})
            unread = []
            new = self._reindex(changed, unread) if changed else 0
            self.refreshed_wall = time.time()                # before refreshed_at, which status reads as "both are set"
            self.last_refresh, self.refreshed_at = time.strftime("%Y-%m-%d %H:%M:%S"), time.monotonic()
            out = {"changed_files": len(changed), "deleted_files": len(gone), "new_chunks": new, "seconds": round(time.perf_counter() - t, 1)}
            if unread:                                     # changed on disk but not folded in: the old chunks are still served
                out["unreadable_files"] = len(unread)
            if waited:
                out["waited_seconds"] = round(t - t0, 1)
            return out
        finally:
            self.refreshing = False
            self.refresh_lock.release()

    def may_remain(self, rel):
        """True unless this indexed file is known to be missing, or to be one a refresh would no longer index."""
        if self.readable(rel):
            at = self.root                                 # renamed by case only: Windows and macOS still open the old
            for name in rel.split("/"):                    # spelling, but the walk met the new one. resolve() gives the
                try:                                       # disk's spelling on Windows only, so each folder is listed.
                    if name not in os.listdir(at):
                        return False
                except OSError:                            # the folder that could not be listed: nothing is known
                    return True
                at = at / name
            return True
        try:
            (self.root / rel).stat()
        except (FileNotFoundError, NotADirectoryError, ValueError):   # ValueError: a NUL in the name, which no disk holds
            return False
        except OSError:
            return True
        return False

    def readable(self, rel):
        """May the holder read this path? Only what a refresh would index: inside the root, no secret name or folder,
        a code or text type, not too big. Anything else is refused before the disk is touched."""
        if not rel or rel.startswith("/") or "\x00" in rel:
            return False                                   # absolute paths, a NUL: refused unread
        if ("\\" in rel or ":" in rel) and (os.name == "nt" or rel not in self.files):
            return False                                   # backslashes, UNC, drives, streams; off Windows an indexed name may hold either
        parts = rel.split("/")
        if any(p in ("", ".", "..") for p in parts):
            return False
        if mp.code_packet.secret_path(parts) or mp.code_packet.looks_secret(parts[-1]):
            return False
        if Path(rel).suffix.lower() not in mp.CODE:
            return False
        if rel not in self.files and any(s in mp.folder_packet.packet.SKIP_FOLDERS for p in parts[:-1] for s in (p, p.lower())):
            return False                                   # an indexed file is in a folder such as Venv, which no refresh skips
        try:                                               # RuntimeError: a symlink loop, on Python 3.12 and earlier
            p = (self.root / rel).resolve()
            if not p.is_relative_to(self.root.resolve()) or p != self.root.resolve() / rel:
                return False
            return 0 < p.stat().st_size <= mp.MAX_FILE_BYTES
        except (OSError, RuntimeError):
            return False

    def refusal(self, rel):
        """Why readable() said no. Only for an indexed file does it say whether the file is there."""
        if rel in self.files and not os.path.lexists(self.root / rel):
            return "the file is not on disk"
        return "not an indexed text file, and not one the holder may read"

    def spelled(self, rel):
        """This path as the disk spells it: Windows opens SRC/Main.py as src/main.py, which must not get a second record."""
        if rel not in self.files:                          # on Linux and macOS a backslash can be part of a file name
            rel = rel.replace("\\", "/")
        if rel in self.files:
            return rel
        if not self.readable(rel):
            return self.indexed_spelling(rel)
        rel = (self.root / rel).resolve().relative_to(self.root.resolve()).as_posix()
        if rel in self.files:
            return rel
        # resolve() gives the disk's spelling on Windows only: elsewhere each part is matched against its folder's listing.
        fold = lambda s: unicodedata.normalize("NFC", s).casefold()
        at, parts = self.root, []
        for name in rel.split("/"):
            try:
                names = os.listdir(at)
            except OSError:
                return rel
            if name not in names:
                same = [n for n in names if fold(n) == fold(name)]
                if len(same) != 1:
                    return rel
                name = same[0]
            parts.append(name)
            at = at / name
        return "/".join(parts)

    def indexed_spelling(self, rel):
        """An indexed file in a folder such as Venv, asked for as venv: readable() refuses that spelling unread, so the
        disk never respells it. The indexed path that is the same file on disk is returned, else rel as it came."""
        low = rel.lower()
        if not any(s in mp.folder_packet.packet.SKIP_FOLDERS for p in rel.split("/")[:-1] for s in (p, p.lower())):
            return rel
        with self.lock:
            same = [k for k in self.files if k.lower() == low]
        for k in same:
            try:
                if self.readable(k) and os.path.samefile(self.root / rel, self.root / k):
                    return k
            except OSError:
                pass
        return rel

    def current(self, rel):
        """True when the file on disk is the one that was indexed. A changed file is re-read first; a file not yet
        indexed is read only when a refresh would have indexed it too."""
        r = self.files.get(rel)
        if not self.readable(rel):
            return False, self.refusal(rel)
        try:
            st = (self.root / rel).stat()
        except OSError:
            return False, "the file is not on disk"
        if r and (r["s"], r["m"]) == (st.st_size, st.st_mtime_ns):
            return True, "unchanged since it was indexed"
        self._reindex([rel])
        if r and self.files.get(rel) is r:
            return False, "the file changed but could not be read"
        return True, "the file had changed; it was re-read just now"

    # ---- answers ----------------------------------------------------------------------------------------------

    def lines(self, rel, first, last):
        rel = self.spelled(rel)
        ok, note = self.current(rel)
        r = self.files.get(rel)
        if not ok or not r:
            return {"found": False, "note": note if not ok else "the file could not be read"}
        got = {}
        for a, b, h in r["c"]:
            if b < first or a > last:
                continue
            for k, s in enumerate(body_of(self.texts[self.row[h]]).split("\n")):
                if first <= a + k <= last:
                    got[a + k] = s
        return {"found": True, "path": rel, "note": note, "lines": [[n, got[n]] for n in sorted(got)]}

    def fresh_lines(self, rel, first, last):
        """The same answer as lines(), but always from the file on disk: a restored size and time cannot hide an edit.
        Nothing is embedded and the index is left alone."""
        rel = self.spelled(rel)
        if not self.readable(rel):
            return {"found": False, "note": self.refusal(rel)}
        p = self.root / rel
        try:
            st = p.stat()
            text = mp.code_packet.decode(p.read_bytes())[0]
        except FileNotFoundError:
            return {"found": False, "note": "the file is not on disk"}
        except OSError:
            return {"found": False, "note": "the file could not be read"}
        r = self.files.get(rel)
        if not r:
            note = "the file was not indexed yet; it was read just now"
        elif ((r["s"], r["m"]) == (st.st_size, st.st_mtime_ns)
              and [list(c) for c in r["c"]] == [[c[0], c[1], c[3]] for c in indexer.file_chunks(text)]):
            note = "unchanged since it was indexed"
        else:
            note = "the file had changed; it was re-read just now"
        return {"found": True, "path": rel, "note": note,
                "lines": [[n, s] for n, s in enumerate(mp.code_packet.text_lines(text), 1) if first <= n <= last]}

    def confirm(self, rel, line, quote, margin=3):
        """Is this text really at this place? The check an agent runs on one finding instead of trusting a summary."""
        out = self.fresh_lines(rel, max(1, line - margin), line + margin)
        if not out.get("found"):
            return {"confirmed": False, **out}
        if not out["lines"]:                               # past the end: the note must not read as if the place was checked
            return {"confirmed": False, "on_that_exact_line": False, **out, "note": f"the file has no line {line}; {out['note']}"}
        squash = lambda s: " ".join(s.split())
        window = squash(" ".join(s for _, s in out["lines"]))
        q = squash(quote)
        exact = any(n == line and mp.code_packet.has_quote(q, squash(s)) for n, s in out["lines"])
        return {"confirmed": mp.code_packet.has_quote(q, window), "on_that_exact_line": exact, **out}

    def find(self, needle, limit=20):
        """Every line on which needle starts, each place counted once."""
        hits, total, seen = [], 0, set()
        for i, x in enumerate(self.texts):
            start = x.find("\n") + 1             # the body, as body_of gives it, searched without a copy
            pos = x.find(needle, start)
            if pos < 0:
                continue
            places = self.where.get(self.hashes[i]) or []
            k = 0                                # lines of the body before pos
            while places and pos >= 0:
                k += x.count("\n", start, pos)
                new = [(rel, a + k) for rel, a, _ in places if (rel, a + k) not in seen]
                end = x.find("\n", pos)
                if new:                          # else the same line, met again in the overlapping next chunk
                    seen.update(new)
                    total += len(new)
                    if len(hits) < limit:
                        line = x[max(start, x.rfind("\n", 0, pos) + 1):end if end >= 0 else None]
                        hits.append({"path": new[0][0], "line": new[0][1], "text": line[:240], "identical_places": len(new)})
                if end < 0:
                    break
                start, k = end + 1, k + 1
                pos = x.find(needle, start)
        return {"places_in_all": total, "shown": hits}

    def ask(self, report, limit):
        t = time.perf_counter()
        if not len(self.hashes):
            return {"packet": "", "seconds": 0, "chunks_shown": 0, "searched": 0}
        text = "# The report\n\n" + report.strip() + "\n\n## Code chosen for this report, most relevant first\n"
        if len(text.encode("utf-8")) > limit:              # said, and the card is not used: no block could follow it
            return {"packet": text, "seconds": round(time.perf_counter() - t, 3), "chunks_shown": 0, "searched": 0, "over_limit": True}
        q = self.embed([report])[0].astype(np.float32)
        with self.lock:
            scores = self.vec @ q
            top = np.argpartition(-scores, min(CANDIDATES, len(scores) - 1))[:CANDIDATES]
            top = top[np.argsort(-scores[top])]
            texts = [self.texts[i] for i in top]
        order = mp.fuse(list(range(len(top))), mp.Keywords(texts, term_counts=self.terms).order(report))
        shown = 0
        for j in order:
            i = int(top[j])
            places = self.where.get(self.hashes[i]) or []
            if not places:
                continue
            rel, a, b = places[0]
            rel = rel.encode("utf-8", "backslashreplace").decode("utf-8")    # a POSIX name that is not UTF-8 holds lone surrogates
            rel = "".join(c if " " <= c != "\x7f" else f"\\x{ord(c):02x}" for c in rel)    # and may hold a newline, which would start a heading
            more = f"   (identical in {len(places) - 1} other places)" if len(places) > 1 else ""
            block = f"\n### {rel} lines {a}-{b}{more}\n" + "\n".join(f"{a + k:5}  {mp.code_packet.clip(s)}" for k, s in enumerate(body_of(self.texts[i]).split("\n"))) + "\n"
            if len(text.encode("utf-8")) + len(block.encode("utf-8")) > limit:
                break
            text += block
            shown += 1
        over = False
        if not shown:                                      # nothing whole fitted: show the part of a match that does
            want = set(re.findall(r"\w+", report.lower()))
            enc = lambda s: len(s.encode("utf-8"))
            matched = False
            for j in order:
                i = int(top[j])
                places = self.where.get(self.hashes[i]) or []
                if not places:
                    continue
                matched = True
                rel, a, b = places[0]
                rel = rel.encode("utf-8", "backslashreplace").decode("utf-8")
                rel = "".join(c if " " <= c != "\x7f" else f"\\x{ord(c):02x}" for c in rel)
                more = f"   (identical in {len(places) - 1} other places)" if len(places) > 1 else ""
                body = body_of(self.texts[i]).split("\n")
                rows = [f"{a + k:5}  {mp.code_packet.clip(s)}" for k, s in enumerate(body)]
                make = lambda lo, hi: f"\n### {rel} lines {a + lo}-{a + hi}{more}\n" + "\n".join(rows[lo:hi + 1]) + "\n"
                room = limit - enc(text)
                fit = [k for k in range(len(rows)) if enc(make(k, k)) <= room]
                if not fit:
                    continue
                hit = lambda k: len(want & set(re.findall(r"\w+", body[k].lower())))
                lo = hi = max(fit, key=lambda k: (hit(k), -k))
                while True:
                    moved = False
                    if hi + 1 < len(rows) and enc(make(lo, hi + 1)) <= room:
                        hi += 1
                        moved = True
                    if lo > 0 and enc(make(lo - 1, hi)) <= room:
                        lo -= 1
                        moved = True
                    if not moved:
                        break
                text += make(lo, hi)
                shown = 1
                break
            if not shown and matched:
                over = True
                note = "\nA larger limit is needed to show any of the matching code.\n"
                if enc(text) + enc(note) <= limit:
                    text += note
        out = {"packet": text, "seconds": round(time.perf_counter() - t, 3), "chunks_shown": shown, "searched": len(self.hashes)}
        if over:
            out["over_limit"] = True
        return out

    def _table(self, rows, places, code_first):
        """(rows, file-order number of each row, row number of each file-order number, chunk maker, KeywordTable), or
        None when these chunks are over the limits or two rows are at one place."""
        if (len(rows) > TABLE_CHUNKS or len(set(places)) < len(places)
                or sum(len(p[0]) + len(self.texts[i]) for i, p in zip(rows, places)) > TABLE_CHARS):
            return None
        in_file_order = sorted(range(len(rows)), key=places.__getitem__)
        at = [(places[j], rows[j]) for j in in_file_order]

        def chunk(p):                                      # no text is copied into the table; a row's text never changes
            place, i = at[p]
            return (*place, body_of(self.texts[i]))
        row_number = np.array(in_file_order)
        file_number = np.empty_like(row_number)
        file_number[row_number] = np.arange(len(rows))
        return (np.array(rows), file_number, row_number, chunk,
                mp.KeywordTable(lambda p: mp.as_doc(chunk(p)), tokens=mp.code_words if code_first else mp.words))

    def ranked(self, report, limit, code_first=False):
        """The best chunks for meaning_packet.py --live-index to render: enough to fill limit bytes, best first.
        Only chunks still in a file are ranked and, with code_first, only those in implementation files.
        When every permitted chunk is a candidate, the chunks and their keyword index are kept until a file changes.
        When there are more, up to the TABLE limits, the word counts of each chunk that was a candidate are.
        Otherwise the list of permitted chunks is. The word counts of recent candidates outlive a change, up to TERM_CHARS."""
        q = self.embed([report])[0].astype(np.float32)
        code_first = bool(code_first)
        with self.lock:
            cache = self.small                             # a change replaces the dict, so a late store below cannot go stale
            kept, table = cache.get(code_first), cache.get(("table", code_first))
            if kept:
                rows, found, kw = kept
                searched = len(rows)
                scores = (self.vec @ q)[rows].tolist()
            elif not table:
                rows, places = cache.get(("rows", code_first)) or ([], [])
                if not rows:
                    allowed = {rel for rel in self.files if not code_first or mp.implementation(rel)}
                    for i, h in enumerate(self.hashes):
                        place = next((p for p in self.where.get(h, ()) if p[0] in allowed), None)
                        if place:
                            rows.append(i)
                            places.append(place)
                    if not rows:
                        return {"chunks": [], "searched": 0, "ran_on": self.device}
                    if len(rows) > CANDIDATES:
                        table = self._table(rows, places, code_first)
                    # Also for few chunks: they may prove too large to keep below, and the next call must not walk every hash again.
                    cache[("table", code_first) if table else ("rows", code_first)] = table or (rows, places)
            if table:
                rows, file_number, row_number, make, kw = table
                searched = len(rows)
                scores = (self.vec @ q)[rows]
                picked = np.sort(file_number[np.argsort(-scores, kind="stable")[:CANDIDATES]])
                scores, picked = scores[row_number[picked]].tolist(), picked.tolist()
            elif not kept:
                searched = len(rows)
                scores = (self.vec @ q)[rows]
                top = np.argsort(-scores, kind="stable")[:CANDIDATES]
                # In file order, because Keywords treats the chunk before as the neighbour in the same file.
                ordered = sorted((*places[j], body_of(self.texts[rows[j]]), float(scores[j]), rows[j]) for j in top)
                found, scores, rows = [c[:4] for c in ordered], [c[4] for c in ordered], [c[5] for c in ordered]
        if not kept and not table:
            # Two rows at one place would be ordered by score, which differs per report, so those are not kept.
            keep = len({c[:3] for c in found}) == searched and sum(len(c[3]) for c in found) <= CACHE_CHARS
            kw = mp.Keywords([mp.as_doc(c) for c in found], tokens=mp.code_words if code_first else mp.words,
                             term_counts=self.terms)
            if keep:
                cache[code_first] = (rows, found, kw)
        meaning = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
        if table:
            chosen = (make(picked[i]) for i in mp.fuse(kw.order(report, picked), meaning))
        else:
            chosen = (found[i] for i in mp.fuse(kw.order(report), meaning))
        if code_first:
            chosen = mp.compact(chosen)
        out, size, sent = [], 0, {}
        for chunk in chosen:
            out.append(chunk)                              # whole: render may pass over the neighbour that shares its lines
            seen = sent.setdefault(chunk[0], set())
            for _, a, b, body in mp.unseen(chunk, seen):   # render shows a line once, so a repeated one fills nothing
                seen.update(range(a, b + 1))
                size += sum(len(mp.code_packet.clip(s).encode("utf-8")) + 8 for s in body.split("\n"))
            if size > limit:                               # the one that overflows goes too: render may shorten it
                break
        return {"chunks": out, "searched": searched, "ran_on": self.device}

    def ranked_many(self, reports, limit, code_first=False):
        """ranked() for each report in order, embedded one at a time so each answer is the one it gets alone.
        The answers end early, even at none, before a report that fails, and once they are large or took long.
        The caller asks again for the rest, and asks /chunks when there is no answer, so an error shows there."""
        if (not isinstance(reports, list) or not 1 <= len(reports) <= mp.BATCH_REPORTS
                or not all(isinstance(r, str) for r in reports)):
            raise ValueError(f"reports must be a list of 1 to {mp.BATCH_REPORTS} texts")
        t, size, answers = time.perf_counter(), 0, []
        for report in reports:
            try:
                out = self.ranked(report, limit, code_first)
            except Exception:
                break
            answers.append(out)
            size += sum(len(c[3].encode("utf-8")) for c in out["chunks"])
            if size >= mp.BATCH_BYTES or time.perf_counter() - t >= BATCH_SECONDS:
                break
        return {"answers": answers}

    def copies_of(self, rel):
        if rel not in self.copy_stamps:                    # on Linux and macOS a backslash can be part of a file name
            rel = rel.replace("\\", "/")
        def current_stamp(path):
            if path not in self.copy_stamps:
                return False
            try:
                st = (self.root / path).stat()
            except OSError:
                return False
            return self.copy_stamps[path] == (st.st_size, st.st_mtime_ns)
        known = current_stamp(rel)
        same = [p for p in self.copies.get(rel, []) if p != rel and current_stamp(p)] if known else []
        note = "from the tokenless count index; it is as fresh as that index" if self.copies is not None else "no count index was loaded"
        if self.copies is not None and not known:
            note = ("the count index has no current hash of this file, so copies cannot be told: it changed since the count, "
                    "is not in it under this path, or had no other file of its size")
        return {"path": rel, "identical_files": len(same), "shown": same[:30], "note": note}

    def status(self):
        return {"live": True, "refreshing": self.refreshing, "files": len(self.files), "chunks": len(self.hashes), "ram_mb": round(self.ram_mb()),
                "asked": self.asked, "last_refresh": self.last_refresh, "card": self.device, "card_held": self.gpu is not None,
                "card_loads_seconds": self.gpu_load_seconds[-5:], "card_loads": len(self.gpu_load_seconds), "card_releases": self.gpu_releases,
                "card_idle_seconds": round(time.monotonic() - self.gpu_used),
                # the larger of the two: monotonic misses time asleep, and a clock set back must not shorten the age
                "last_refresh_age_seconds": None if self.refreshed_at is None else round(max(time.monotonic() - self.refreshed_at, time.time() - self.refreshed_wall)),
                "keeper_error": self.keeper_error, "card_keeper_error": self.card_keeper_error}


CANNOT_START = 2                          # exit code for an error that every start would repeat; argparse uses it too


class NoLock(OSError):
    """The first notice could not be written under the lock that every writer of LIVE.json shares."""


class Server(ThreadingHTTPServer):
    """On Windows SO_REUSEADDR lets a second program bind a port that is listened on, so the port is asked for alone."""
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def listen(port):
    """The server, without its handler. A port in use is an OSError. On Windows the bind itself refuses a port that is
    listened on, so two holders started together cannot both have it; the probe first only gives the plainer message."""
    if port:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5) as probe:
                itself = probe.getsockname() == probe.getpeername()   # Linux can connect a free port to itself
        except OSError:
            pass                              # nobody answers there
        else:
            if not itself:
                raise OSError("another program listens on it")
    return Server(("127.0.0.1", port), None)


def start(a):
    try:                                      # before the index is loaded: a port in use stays in use at every start
        server = listen(a.port)               # its handler is set below
    except (OSError, OverflowError) as exc:
        print(f"start: the holder cannot start: port {a.port}: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(CANNOT_START) from exc
    try:
        held = Held(a.root, a.index, a.model, a.count)
    except (SystemExit, FileNotFoundError, NotADirectoryError, ModuleNotFoundError, ValueError, KeyError, TypeError, EOFError) as exc:
        server.server_close()
        print(f"start: the holder cannot start: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(CANNOT_START) from exc
    res = reservation.Reservation(a.index)
    if a.reserve:
        n = res.hold_all()
        res.open_append()
        held.saver.reservation = res
        res.pin_memory(held.ram_mb() + 600)
        res.stay_awake()
        res.notes.insert(0, f"files: {n} index pieces reserved; records are added only through the holder")
    ticket = secrets.token_hex(16)   # a random pass made at start-up, written to LIVE.json
    d = Path(a.index)

    note_lock = threading.Lock()
    done = threading.Event()                                # set on stop: the keepers end and LIVE.json is not written again

    tmp_name = f"LIVE.json.{secrets.token_hex(4)}.tmp"       # its own: two holders on one index must not share it

    def other_holder():
        """Must LIVE.json be left alone? Yes when it is the notice of another holder that started no earlier than this one
        and still answers on its port, or when it cannot be read just now."""
        try:
            said = (d / "LIVE.json").read_text(encoding="utf-8")
        except (FileNotFoundError, ValueError):             # none, or not text: write a good one
            return False
        except OSError:
            return True                                     # being replaced or scanned: skip this write, the next one looks again
        try:
            n = json.loads(said)
            if n["token"] == ticket or n.get("started_ns", started_ns) < started_ns or n["port"] == server.server_address[1]:    # this port is ours: the other has ended
                return False
            with socket.create_connection(("127.0.0.1", n["port"]), timeout=0.5) as probe:
                return probe.getsockname() != probe.getpeername()    # Linux can connect a free port to itself
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            return False

    def note(first=False):
      """Write LIVE.json. The newest holder takes it at its start; an older one leaves it alone while that one is up."""
      with note_lock:                                       # the request handler and the card keeper both write it
        # The lock every process shares for this file: the look at whose notice is there and the write are one step, and
        # no close clears a notice while it is being replaced. Nothing is written without it. A later notice that cannot
        # have it is left out, and the next one looks again. The first one waits longer, and if it still cannot have the
        # lock the holder does not start: one that nobody can find, or tell from another, must not be left running.
        with bridge.live_lock(d, 30 if first else 2) as alone:
          if done.is_set():
            return
          if alone is not True:
            if first:
              raise NoLock(f"LIVE.json in {d} could not be locked: " + ("another process kept LIVE.lock" if alone is False else
                           "this folder cannot hold a lock (put the index on a local drive)") + "; the holder is not started")
            return
          if not first and other_holder():
            return
          n = {"pid": os.getpid(), "port": server.server_address[1], "token": ticket, "root": str(Path(a.root).resolve()),
               "reserved": res.notes, "loaded_in_seconds": round(held.load_seconds, 1), "since": since, "started_ns": started_ns, **held.status()}
          if getattr(a, "opening", ""):                     # the lane's own word for this open: a restart by keep carries it on
            n["opening"] = a.opening
          for left in d.glob("LIVE.json*.tmp"):             # a killed holder's holds a token; a recent one may be in use
            try:
                if OLD_NOTE_DRAFT.fullmatch(left.name) and time.time() - left.stat().st_mtime > 60:
                    left.unlink()
            except OSError:
                pass
          tmp = d / tmp_name
          tmp.unlink(missing_ok=True)                       # one left by a failed write would keep its own mode
          with open(tmp, "w", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as fh:    # it holds the token
            fh.write(json.dumps(n, indent=1))
          replace_file(tmp, d / "LIVE.json")

    def drop_note():
        """Remove LIVE.json, unless another holder on this index has written its own since. Returns what was done, for the log.
        The look and the removal are one step, under the lock all writers of the file share. Only a notice that is read and
        carries this holder's own token goes. Without the lock, or when the file cannot be read as that, it is left: the
        next holder writes its own over it, and a close names it."""
        with bridge.live_lock(d) as alone:
            if alone is not True:
                return "left (LIVE.json could not be locked)"
            try:
                if json.loads((d / "LIVE.json").read_text(encoding="utf-8"))["token"] != ticket:
                    return "left (another holder's)"
            except FileNotFoundError:
                return "already gone"
            except (ValueError, KeyError, TypeError):       # any other OSError goes to the caller: whose notice it is cannot be told
                return "left (it cannot be read as this holder's own)"
            (d / "LIVE.json").unlink(missing_ok=True)
            return "removed"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if not secrets.compare_digest((self.headers.get("X-Token") or "").encode("utf-8", "replace"), ticket.encode()):
                try:                                        # closing with the body unread would reset the connection
                    self._drain(int(self.headers.get("Content-Length") or 0))
                except ValueError:
                    pass
                except OSError:                             # the sender hung up: nobody is left to read the 403
                    return
                return self._send({"error": "wrong or missing token"}, 403)
            held.asked += 1
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0:                              # read(-1) would wait until the client hangs up
                    raise ValueError("Content-Length is negative")
                if self.path == "/chunks-many" and length > 2 * mp.BATCH_BYTES:
                    self._drain(length)                     # closing with the body unread would reset the connection
                    raise ValueError("the batch is too large")
                b = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/stop":
                    try:
                        self._send({"stopping": True})
                    finally:                                # a client that hung up before the reply has still asked
                        threading.Thread(target=server.shutdown, daemon=True).start()
                    return
                out = {"/ask": lambda: held.ask(b.get("report", ""), int(b.get("max_bytes") or 24000)),
                       "/chunks": lambda: held.ranked(b["report"], int(b["max_bytes"]), b.get("code_first") is True),
                       "/chunks-many": lambda: held.ranked_many(b["reports"], int(b["max_bytes"]), b.get("code_first") is True),
                       "/lines": lambda: held.lines(b["path"], int(b["first"]), int(b["last"])),
                       "/confirm": lambda: held.confirm(b["path"], int(b["line"]), b["quote"]),
                       "/find": lambda: held.find(b["text"], int(b.get("limit") or 20)),
                       "/copies": lambda: held.copies_of(b["path"]),
                       "/refresh": lambda: {**held.refresh(), "batch_reports": mp.BATCH_REPORTS},   # says /chunks-many is here
                       "/status": held.status}[self.path]()
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
                return self._send({"error": f"missing, unknown or malformed: {exc}"}, 400)
            except Exception as exc:                        # the card or the disk failed: say so instead of hanging up
                return self._send({"error": f"{type(exc).__name__}: {exc}"}, 500)
            self._send(out)
            if self.path == "/refresh":
                note()

        def _drain(self, length):
            """Read and drop a refused body in small pieces, DRAIN_BYTES at most, so the reply reaches a client still sending."""
            left = min(length, DRAIN_BYTES)
            while left > 0:
                got = self.rfile.read(min(left, 65536))
                if not got:
                    break
                left -= len(got)

        def _send(self, obj, code=200):
            data = json.dumps(obj).encode("utf-8")
            out, self.wfile = self.wfile, io.BytesIO()      # the headers are collected, so they leave with the body in one send
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                head = self.wfile.getvalue()
            finally:
                self.wfile = out
            self.wfile.write(head + data)

    server.RequestHandlerClass = Handler
    since, started_ns = time.strftime("%Y-%m-%d %H:%M:%S"), time.time_ns()     # the second does not jump with daylight saving
    try:
        note(first=True)
        ram = held.ram_mb()
        print(f"LIVE: {len(held.files):,} files, {len(held.hashes):,} chunks in {ram:,.0f} MB of RAM (limit {a.ram_mb:,} MB), loaded from the SSD copy in "
              f"{held.load_seconds:.1f}s, card {held.device}, port {server.server_address[1]}" + (" | OVER THE RAM LIMIT" if ram > a.ram_mb else ""), flush=True)
    except OSError as exc:                                  # the notice or the log cannot be written: give back what the
        done.set()                                          # finally below would have, then end with the same error
        server.server_close()
        for step in ((d / tmp_name).unlink, drop_note, held.saver.close, res.release):    # the .tmp holds the token
            try:
                step()
            except Exception:
                pass
        if isinstance(exc, NoLock):                         # every start would end the same way: keep must not try again for ever
            print(f"cannot start: {exc}", flush=True)
            raise SystemExit(CANNOT_START) from exc
        raise

    def survived(what, exc):
        """One line in holder.log and the last error in status(); the thread carries on with its next tick."""
        text = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}: {exc}"
        setattr(held, what, text)
        try:
            print(f"{what.replace('_', ' ')}: {text}; the next tick tries again", flush=True)
        except OSError:                                     # a full disk under holder.log: status() still has it
            pass

    def keeper():
        while not done.wait(a.every):
            try:
                r = held.refresh(wait=False)                # a refresh already running covers this tick
                note()
                if r.get("changed_files") or r.get("deleted_files"):
                    print(f"refresh {held.last_refresh}: {r}", flush=True)
            except Exception as exc:                        # a failed tick must not end automatic refreshes
                survived("keeper_error", exc)
    if a.every > 0:
        threading.Thread(target=keeper, daemon=True).start()

    def card_keeper():
        """Free the card after --gpu-idle seconds without an embedding, and force-shut a stalled card: an embedding
        that runs --card-timeout seconds past its allowance ends the process hard (exit 3), so `holder.py keep`
        brings it back from the SSD copy in about a second with the card's memory freed by the system."""
        while not done.wait(1.0):
            over, n = held.stalled(a.card_timeout, 0.05)       # checked first: a stall matters more than idleness
            if over:
                try:
                    print(f"card stalled: an embedding of {n} texts ran {over:.0f}s past its allowance; force-shut (exit 3)", flush=True)
                except OSError:
                    pass                                   # the exit matters more than the line in holder.log
                done.set()                                 # no notice is started from here on; one being written ends first
                if note_lock.acquire(timeout=2):
                    note_lock.release()
                try:
                    drop_note()
                except OSError:
                    pass                                   # the exit matters more than the notice
                os._exit(3)
            try:
                if a.gpu_idle > 0 and held.release_gpu(a.gpu_idle):
                    print(f"card released after {a.gpu_idle}s idle (loads so far {held.gpu_load_seconds})", flush=True)
                    note()
            except Exception as exc:                        # the watchdog must outlive a failed release or notice
                survived("card_keeper_error", exc)
    threading.Thread(target=card_keeper, daemon=True).start()
    stopped_by = []                                         # the signal that asked for the stop, if one did

    def on_signal(signum, frame):
        stopped_by.append(signum)
        threading.Thread(target=server.shutdown, daemon=True).start()    # as /stop does: the finally below runs
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):                  # Windows has no SIGHUP
            sig = getattr(signal, name, None)
            if sig is not None and signal.getsignal(sig) == signal.SIG_DFL:    # one ignored, as under nohup, stays ignored
                signal.signal(sig, on_signal)

    def log(text):
        try:
            print(text, flush=True)
        except OSError:                                     # a full disk under holder.log must not turn a stop into a crash
            pass

    try:
        server.serve_forever()
    finally:
        with note_lock:
            done.set()
        server.server_close()
        # A re-index may be writing to the SSD copy. The lock is kept to the end, or the exit would cut a later write.
        while not held.lock.acquire(timeout=30):
            log("stop: a write to the SSD copy is still running; waiting for it to end")
        try:
            held.saver.close()
        except Exception as exc:                            # still a stop: keep must not start the holder again
            log(f"stop: the last write failed: {type(exc).__name__}: {exc}; the next refresh does that part again")
        res.release()
        try:
            how = drop_note()
        except OSError as exc:                              # still a stop: keep must not start the holder again
            log(f"stop: LIVE.json could not be removed: {type(exc).__name__}: {exc}; the next holder writes its own")
        else:
            log(f"stopped: LIVE.json {how}")     # the log must not say removed of a notice left in place
    if stopped_by:                                          # cleaned up; now end as the signal would have, with its exit status
        signal.signal(stopped_by[0], signal.SIG_DFL)
        os.kill(os.getpid(), stopped_by[0])


def check_start(a):
    """Stop on a mistake that would end every start the same way: a wrong root binding, port or model, a malformed
    manifest or a missing shard file."""
    try:
        if not 0 <= a.port <= 65535:
            raise ValueError("--port must be between 0 and 65535")
        if not Path(a.model).is_dir():
            raise ValueError(f"the model folder does not exist: {a.model}")
        count.bind_root(a.root, a.index, create=False)
        if a.count:
            count.bind_root(a.root, a.count, create=False)
        m = json.loads((Path(a.index) / "manifest.json").read_text(encoding="utf-8"))
        if not isinstance(m, dict):
            raise ValueError("manifest.json is not an object")
        if type(m.get("max_tokens")) is not int or m["max_tokens"] <= 0:
            raise ValueError("manifest.json has no valid max_tokens")
        if not isinstance(m.get("shards"), list) or any(type(n) is not int or n < 0 for n in m["shards"]):
            raise ValueError("manifest.json has no valid list of shards")
        # Written the way index.py wrote it, it is the same model: that covers `.`, `..` and names only this system
        # allows. Otherwise compare the folder's own name: `.` has none, a manifest from Windows read elsewhere is one
        # whole name, and Windows does not tell letter case apart.
        if "model" in m and Path(str(m["model"])).name != Path(a.model).name:
            made, given = PureWindowsPath(str(m["model"])).name, Path(os.path.abspath(a.model)).name
            if not made or (made.casefold() != given.casefold() if os.name == "nt" else made != given):
                raise ValueError(f"the index was made with another model: {m['model']}")
        for n in m["shards"]:
            for name in (f"vectors-{n:05d}.npy", f"hashes-{n:05d}.txt", f"texts-{n:05d}.json"):
                if not (Path(a.index) / name).is_file():
                    raise ValueError(f"the index is missing {name}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"keep: the holder cannot start: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(CANNOT_START) from exc


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("root")
    s.add_argument("index")
    s.add_argument("--model", required=True)
    s.add_argument("--count")
    s.add_argument("--every", type=int, default=300)
    s.add_argument("--ram-mb", type=int, default=3000)
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--opening", default="", help="the lane's own word for the open that started this holder: written to LIVE.json, "
                                                  "so lane.py close stops and clears only its own lane's holder")
    s.add_argument("--gpu-idle", type=float, default=30, help="free the card after this many seconds without an embedding (0: hold it); a reload costs about 0.35 s")
    s.add_argument("--card-timeout", type=float, default=60, help="force-shut when one embedding runs this many seconds past 0.05 s a text")
    s.add_argument("--reserve", action="store_true", help="lock the index pieces, pin the memory and keep the computer awake")
    k = sub.add_parser("keep", help="run start and bring it back if it ever dies; a stop through the bridge ends both")
    k.add_argument("rest", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    if a.cmd == "keep":
        import subprocess
        child = ap.parse_args(["start", *a.rest])          # bad arguments end here, not in a child started for ever
        while True:
            check_start(child)
            code = subprocess.run([sys.executable, "-u", "-B", __file__, "start", *a.rest]).returncode
            if code == 0:
                print("keep: the holder was stopped on purpose", flush=True)
                return
            if code == CANNOT_START:
                raise SystemExit(code)                     # the child has said why; another start would end the same way
            print(f"keep: the holder ended with code {code}; starting it again in 2 seconds", flush=True)
            time.sleep(2)
    start(a)


if __name__ == "__main__":
    main()
