"""Warm index for prefetch : index a folder tree once, keep it on the SSD, and only redo what changed.

  index.py build ROOT INDEX --model DIR [--seconds N] [--max-tokens 256] [--token-budget N] [--readers 16] [--meter 10]
  index.py status INDEX

build can be stopped and started as often as you like: it stops cleanly at --seconds, when a file named STOP
appears in INDEX, or on Ctrl-C, and the next build carries on. A file is redone only when its size or modified
time changed. A chunk whose exact text was seen before, anywhere in the tree, is never embedded twice.

build refuses, with exit code 3 and the paths named, when a folder under ROOT could not be listed or a file could
not be measured. A file the scan could not see is not a deleted file, so nothing is removed from the index.

The meter prints, every --meter seconds (default 10): files done of files to do, megabytes read, chunks seen, chunks that were
new, the rates, and where the time went. Three things can limit a run and the meter names the one that does:
  SSD   reading the files          CPU   cutting, hashing and tokenising          GPU   embedding

--token-budget is the tokens in one card call. Left out, it follows the token limit: 4,096 up to 256 tokens and
8,192 above. Time the intended workload before changing the batch size.
"""
import argparse
import collections
import json
import queue
import signal
import sys
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# Run as a script, status and help need none of these modules, so they skip the load. Importers always get them all.
if __name__ != "__main__" or sys.argv[1:2] not in (["status"], ["-h"], ["--help"]):
    import embed as gpu  # noqa: E402
    import count  # noqa: E402
    import meaning_packet as mp  # noqa: E402  (chunk rules, secret rules)
    import save  # noqa: E402
    CHUNK, STEP = mp.CHUNK, mp.STEP
    file_chunks = mp.file_chunks     # the one chunker lives in meaning_packet.py; holder.py reaches it as index.file_chunks

EMBED_AT = 1024           # new chunks gathered before the card is called
READERS = 16              # files read at once: an SSD answers several requests together
METER_S = 10              # seconds between meter lines
UNSEEN_EXIT = 3           # build refused: the scan could not list a folder or measure a file


class Meter:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.n = {"files": 0, "bytes": 0, "chunks": 0, "new": 0, "todo": 0}
        self.s = {"ssd": 0.0, "cpu": 0.0, "starved": 0.0, "blocked": 0.0}

    def line(self, g, saver):
        dt = time.perf_counter() - self.t0
        n, cpu = self.n, self.s["cpu"] + g.seconds["tokenise"]
        parts = {"SSD": self.s["ssd"], "CPU": cpu, "GPU": g.seconds["card"]}
        # Who waits on whom decides it. Reader seconds are summed over all readers, so they cannot be compared with the card's.
        limit = "GPU" if self.s["blocked"] > self.s["starved"] else ("SSD" if parts["SSD"] > parts["CPU"] else "CPU")
        return (f"{dt:6.0f}s files {n['files']:,}/{n['todo']:,} | {n['bytes'] / 1e6:,.0f} MB read | chunks {n['chunks']:,}, new {n['new']:,} "
                f"({n['new'] / max(1, n['chunks']):.0%}) | {n['files'] / dt:,.0f} files/s, {n['bytes'] / 1e6 / dt:,.1f} MB/s, "
                f"{g.chunks / max(g.seconds['card'], 1e-6):,.0f} new chunks/s on the card | time: SSD {parts['SSD']:.0f}s, CPU {parts['CPU']:.0f}s, "
                f"GPU {parts['GPU']:.0f}s, save {saver.seconds:.1f}s | limited by {limit}")


def default_budget(max_tokens):
    """Tokens in one card call when --token-budget is not given: smaller for short limits."""
    return 4096 if max_tokens <= 256 else 8192


def to_do(root, texts, done):
    """Files to redo: new ones, and finished ones whose size or modified time changed."""
    todo = []
    for rel, size in texts:
        try:
            now = (size, (Path(root) / rel).stat().st_mtime_ns)
        except OSError:
            continue
        if done.get(rel) != now:
            todo.append(rel)
    return todo


def build(a):
    root, out = Path(a.root), Path(a.index)
    if (out / "LIVE.json").exists():
        raise SystemExit("index already held; refresh through the bridge instead")
    root = count.bind_root(root, out, ("manifest.json", "files.jsonl", "vectors-*.npy"))
    saver = save.Saver(out, Path(a.model).name, a.max_tokens)
    (out / "STOP").unlink(missing_ok=True)      # left from an earlier stop; one that appears from here on is honoured
    meter = Meter()
    t = time.perf_counter()
    unseen = []               # folders the scan could not list and files it could not measure
    texts = [(rel, size) for rel, size in mp.folder_packet.scan(root, unseen=unseen)[0]
             if Path(rel).suffix.lower() in mp.CODE and size <= mp.MAX_FILE_BYTES]
    scan_s = time.perf_counter() - t
    if unseen:                # not seen is not deleted: refuse before anything is removed from the index
        saver.close()
        names = ", ".join(mp.folder_packet.printable(n) for n in unseen[:10]) + (", ..." if len(unseen) > 10 else "")
        print(f"build refused: {len(unseen):,} folders or files under {root} could not be listed or measured ({names}). "
              f"Nothing was removed from the index; run build again when they can be read.", file=sys.stderr, flush=True)
        raise SystemExit(UNSEEN_EXIT)
    todo = to_do(root, texts, saver.done)
    if todo:
        t = time.perf_counter()
        g = gpu.Gpu(a.model, max_tokens=a.max_tokens, token_budget=a.token_budget)
        meter.t0 += time.perf_counter() - t      # loading the model stays out of the meter's rates
    else:                                        # nothing to embed: the meter only needs zero counters
        g = types.SimpleNamespace(device="not loaded", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0)
    saver.remove_files(set(saver.done).difference(rel for rel, _ in texts))
    meter.n["todo"] = len(todo)
    print(f"scan: {len(texts):,} text files in {scan_s:.0f}s ({len(texts) / max(scan_s, 1e-6):,.0f} files/s) | already indexed "
          f"{len(texts) - len(todo):,} | to do {len(todo):,} | on disk {len(saver.known):,} chunks | card {g.device}", flush=True)
    stop = threading.Event()
    q = queue.Queue(maxsize=256)
    unread = []               # files that could not be read; each is named on stderr and they are counted in the last line
    failed = []               # errors from the reader or from single files; the first is raised again once the index is saved

    def load_one(rel):
        if stop.is_set():          # the rest of a submitted batch is not wanted after a stop
            return None
        p = root / rel
        try:
            t1 = time.perf_counter()
            st = p.stat()
            data = p.read_bytes()
            t2 = time.perf_counter()
            cs = file_chunks(mp.code_packet.decode(data)[0])
            return rel, st.st_size, st.st_mtime_ns, len(data), cs, t2 - t1, time.perf_counter() - t2
        except FileNotFoundError:      # gone since the scan: nothing to index
            return None
        except OSError as exc:         # locked or no permission: skipped, and its old record, if any, stays as it was
            print(f"could not read {rel}: {exc!r}", file=sys.stderr, flush=True)
            unread.append(rel)
            return None
        except Exception as exc:       # one bad file must not keep the files after it out of the index
            print(f"could not index {rel}: {exc!r}", file=sys.stderr, flush=True)
            failed.append(exc)
            return None

    def put(item):
        """Queue an item for the main loop. False once the run has stopped: nothing reads the queue from then on."""
        while not stop.is_set():
            try:
                q.put(item, timeout=0.5)
                return True
            except queue.Full:
                pass
        return False

    def reader():
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(a.readers) as pool:        # many readers: an SSD answers several requests at once
            for start in range(0, len(todo), 512):
                if stop.is_set():
                    break
                for item in pool.map(load_one, todo[start:start + 512]):
                    if item is None:
                        continue
                    meter.s["ssd"] += item[5]
                    meter.s["cpu"] += item[6]
                    t4 = time.perf_counter()
                    sent = put(item[:5])
                    meter.s["blocked"] += time.perf_counter() - t4
                    if not sent:           # stopped: leave, so the pool is shut down
                        return

    def run_reader():
        try:
            reader()
        except BaseException as exc:
            failed.append(exc)
        finally:
            put(None)              # sent while the main loop still reads, or it would wait forever

    def ticker():
        while a.meter > 0 and not stop.wait(a.meter):
            print(meter.line(g, saver), flush=True)

    threading.Thread(target=run_reader, daemon=True).start()
    threading.Thread(target=ticker, daemon=True).start()
    buf, seen = [], set()         # (hash, text) pairs: one append, so Ctrl-C cannot leave a hash without its text
    held = collections.deque()    # file records that wait here until the chunks still in the buffer are saved
    deadline = time.perf_counter() + a.seconds if a.seconds else None
    why = "finished"

    def flush():
        if buf:
            hashes, bodies = [h for h, _ in buf], [t for _, t in buf]
            vecs = g.embed(bodies)
            # Ctrl-C is held back while the batch changes hands, so the flush after a stop cannot hand it over twice.
            hold = threading.current_thread() is threading.main_thread() and signal.getsignal(signal.SIGINT) is not None
            got = []
            old = signal.signal(signal.SIGINT, lambda *sig: got.append(sig)) if hold else None
            try:
                saver.add(hashes, vecs, bodies)
                buf.clear()
            finally:
                if hold:
                    signal.signal(signal.SIGINT, old)
            if got and callable(old):
                old(*got[0])               # the held Ctrl-C is delivered now, to the handler that was there
        while held:               # every chunk of these files is with the saver now
            saver.add_file(held.popleft())

    try:
        try:
            while True:
                if deadline and time.perf_counter() > deadline:
                    why = f"stopped at {a.seconds}s"
                    break
                if (out / "STOP").exists():
                    why = "stopped by the STOP file"
                    break
                t1 = time.perf_counter()
                try:
                    item = q.get(timeout=0.5)      # wake up to look at the deadline, STOP and Ctrl-C again
                except queue.Empty:
                    continue
                finally:
                    meter.s["starved"] += time.perf_counter() - t1
                if item is None:
                    break
                rel, size, mtime, nbytes, cs = item
                for a1, b1, body, h in cs:
                    meter.n["chunks"] += 1
                    if h not in saver.known and h not in seen:
                        seen.add(h)
                        name = rel.encode("utf-8", "replace").decode("utf-8")      # a name that is not UTF-8 holds lone surrogates, which no tokeniser takes
                        buf.append((h, f"{name}\n{body}"))
                        meter.n["new"] += 1
                held.append({"p": rel, "s": size, "m": mtime, "c": [[x[0], x[1], x[3]] for x in cs]})
                if len(buf) >= EMBED_AT or not buf:
                    flush()
                meter.n["files"] += 1
                meter.n["bytes"] += nbytes
        except KeyboardInterrupt:
            why = "stopped by Ctrl-C"
        stop.set()
        flush()
    except BaseException:         # a failed card call, a full disk, a second Ctrl-C: keep what is already saved
        stop.set()
        try:
            saver.close()
        except Exception as exc:  # must not hide the failure that brought us here
            print(f"could not save the index after a failure: {exc!r}", file=sys.stderr, flush=True)
        raise
    saver.close()
    if failed:
        raise failed[0]
    print(meter.line(g, saver), flush=True)
    print(f"{why} | index now holds {saver.manifest['files']:,} files and {saver.manifest['vectors']:,} vectors in {len(saver.manifest['shards'])} shards "
          f"| the card waited for files {meter.s['starved']:.0f}s; the reader waited for the card {meter.s['blocked']:.0f}s"
          + (f" | could not read {len(unread):,} files, left as they were" if unread else ""), flush=True)


def status(a):
    m = json.loads((Path(a.index) / "manifest.json").read_text(encoding="utf-8"))
    size = sum(f.stat().st_size for f in Path(a.index).iterdir() if f.is_file())
    print(json.dumps({"files": m["files"], "vectors": m["vectors"], "shards": len(m["shards"]), "model": m["model"],
                      "max_tokens": m["max_tokens"], "index_mb": round(size / 1e6, 1)}))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("root")
    b.add_argument("index")
    b.add_argument("--model", required=True)
    b.add_argument("--seconds", type=int, default=0)
    b.add_argument("--max-tokens", type=int, default=256)
    b.add_argument("--token-budget", type=int, default=0, help="Tokens in one card call (default: 4096 up to 256 tokens, else 8192).")
    b.add_argument("--readers", type=int, default=READERS, help=f"Files read at once (default {READERS}).")
    b.add_argument("--meter", type=float, default=METER_S, help=f"Seconds between meter lines (default {METER_S}).")
    s = sub.add_parser("status")
    s.add_argument("index")
    a = ap.parse_args()
    if a.cmd == "build" and a.readers < 1:
        ap.error("--readers must be at least 1")
    if a.cmd == "build" and not a.token_budget:
        a.token_budget = default_budget(a.max_tokens)
    try:
        {"build": build, "status": status}[a.cmd](a)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    main()
