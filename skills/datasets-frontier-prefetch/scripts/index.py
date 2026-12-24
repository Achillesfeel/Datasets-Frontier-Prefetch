"""Warm index for prefetch : index a folder tree once, keep it on the SSD, and only redo what changed.

  index.py build ROOT INDEX --model DIR [--seconds N] [--max-tokens 256] [--token-budget N] [--readers 16] [--meter 10]
  index.py status INDEX
  index.py tune ROOT --model DIR [--chunks 1024] [--device auto]

build can be stopped and started as often as you like: it stops cleanly at --seconds, when a file named STOP
appears in INDEX, or on Ctrl-C, and the next build carries on. SIGTERM and SIGHUP also save the index first, and then
end the process as that signal always does; one that is ignored (nohup) stays ignored. A file is redone only when its size or modified
time changed. A chunk whose exact text was seen before, anywhere in the tree, is never embedded twice.

build refuses, with exit code 3 and the paths named, when a folder under ROOT could not be listed or a file could
not be measured. A file the scan could not see is not a deleted file, so nothing is removed from the index.

The meter prints, every --meter seconds (default 10; 0 turns it off): files done of files to do, megabytes read, chunks seen, chunks that were
new, the rates, and where the time went. Three things can limit a run and the meter names the one that does:
  SSD   reading the files          CPU   cutting, hashing and tokenising          GPU   embedding

--token-budget is the tokens in one card call. Left out, it follows the token limit: 4,096 up to 256 tokens and
8,192 above. tune times three token limits and four budgets on ROOT's own text and names the fastest for this machine.
It writes nothing to ROOT or an index. With --device auto, a first run saves the device choice beside the model. A
setting the card cannot hold is reported and the rest still run.
"""
import argparse
import collections
import contextlib
import json
import queue
import random
import signal
import sys
import threading
import time
import types
from pathlib import Path

STARTED = time.time_ns()  # before the slow imports below: a STOP file newer than this is meant for this run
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
TUNE_LIMITS, TUNE_BUDGETS = (128, 256, 512), (4096, 8192, 16384, 32768)
TUNE_CPU_BUDGETS = (512, 1024, 4096, 8192)   # one text a call can be the fastest on a processor
TUNE_MARGIN = 1.1         # a budget is worth setting only when it beats the default by more than two runs differ by
UNSEEN_EXIT = 3           # build refused: the scan could not list a folder or measure a file, or found no text file at all
STOP_SLACK_NS = 2_000_000_000      # FAT and exFAT keep modified times to 2 seconds, rounded down


class Meter:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.n = {"files": 0, "bytes": 0, "chunks": 0, "new": 0, "todo": 0}
        self.s = {"ssd": 0.0, "cpu": 0.0, "starved": 0.0, "blocked": 0.0}

    def line(self, g, saver):
        dt = max(time.perf_counter() - self.t0, 1e-6)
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


def stop_mtime(out):
    """Modified time of the STOP file in nanoseconds, or None when there is none."""
    try:
        return (out / "STOP").stat().st_mtime_ns
    except OSError:
        return None


def build_index(a, hold_signals, caught):
    root, out = Path(a.root), Path(a.index)
    left = stop_mtime(out)    # a STOP file from before this build; an importer's build starts here, a script's at STARTED
    started = getattr(a, "started", None)
    if left is not None and started is not None and left >= started - (STOP_SLACK_NS if left % STOP_SLACK_NS == 0 else 0):
        left = None           # made while the modules were loading: it is meant for this build
    if (out / "LIVE.json").exists():
        raise SystemExit("index already held; refresh through the bridge instead")
    root = count.bind_root(root, out, ("manifest.json", "files.jsonl", "vectors-*.npy"))
    saver = save.Saver(out, Path(a.model).name, a.max_tokens)
    try:
        if left is not None and stop_mtime(out) == left:      # left from an earlier stop; a newer one is honoured
            try:
                (out / "STOP").unlink(missing_ok=True)
                print("removed a STOP file made before this build started", file=sys.stderr, flush=True)
            except OSError as exc:        # read-only, open in another program, or a folder: the loop below stops at it
                print(f"could not remove a STOP file made before this build started ({exc}); remove it by hand",
                      file=sys.stderr, flush=True)
        t = time.perf_counter()
        unseen = []               # folders the scan could not list and files it could not measure
        texts = [(rel, size) for rel, size in mp.folder_packet.scan(root, unseen=unseen)[0]
                 if Path(rel).suffix.lower() in mp.CODE and size <= mp.MAX_FILE_BYTES]
        scan_s = time.perf_counter() - t
        if unseen:                # not seen is not deleted: refuse before anything is removed from the index
            names = ", ".join(mp.folder_packet.printable(n) for n in unseen[:10]) + (", ..." if len(unseen) > 10 else "")
            print(f"build refused: {len(unseen):,} folders or files under {root} could not be listed or measured ({names}). "
                  f"Nothing was removed from the index; run build again when they can be read.", file=sys.stderr, flush=True)
            raise SystemExit(UNSEEN_EXIT)
        if not texts and saver.done:      # a drive not plugged in, or a cloud folder not synced yet, lists as an empty folder
            print(f"build refused: there are no text files under {root}, and the index holds {len(saver.done):,}. Nothing was removed "
                  "from the index. If the drive or cloud folder is not there yet, run build again when it is. If the files are really "
                  "gone, delete the index folder.", file=sys.stderr, flush=True)
            raise SystemExit(UNSEEN_EXIT)
        todo = to_do(root, texts, saver.done)
        if todo:
            g = gpu.Gpu(a.model, max_tokens=a.max_tokens, token_budget=a.token_budget)
        else:                                        # nothing to embed: the meter only needs zero counters
            g = types.SimpleNamespace(device="not loaded", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0)
        hold_signals()            # from here on the index changes; before this a kill loses nothing and stays immediate
        a.changing = True         # main reads this: a failure from here on is not a wrong command line
        saver.remove_files(set(saver.done).difference(rel for rel, _ in texts))
    except BaseException:         # a failed scan, a model that does not load, a locked journal: the saver is not left open
        try:
            saver.close()
        except Exception as exc:  # must not hide the failure that brought us here
            print(f"could not save the index after a failure: {exc!r}", file=sys.stderr, flush=True)
        raise
    print(f"scan: {len(texts):,} text files in {scan_s:.0f}s ({len(texts) / max(scan_s, 1e-6):,.0f} files/s) | already indexed "
          f"{len(texts) - len(todo):,} | to do {len(todo):,} | on disk {len(saver.known):,} chunks | card {g.device}", flush=True)
    stop = threading.Event()
    q = queue.Queue(maxsize=256)
    unread = []               # files that could not be read; each is named on stderr and they are counted in the last line
    failed = []               # errors from single files; reported after the summary, once the index is saved
    broken = []               # the error that ended the reader itself, if any; raised again once the index is saved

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
            broken.append(exc)
        finally:
            put(None)              # sent while the main loop still reads, or it would wait forever

    def ticker():
        while a.meter > 0 and not stop.wait(a.meter):
            print(meter.line(g, saver), flush=True)

    meter = Meter()           # started here, so the scan and loading the model stay out of the meter's rates
    meter.n["todo"] = len(todo)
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
            elif got and old == signal.SIG_DFL:
                signal.raise_signal(signal.SIGINT)     # no handler to call: the default one acts on it; an ignored one stays dropped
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
                    with contextlib.suppress(OSError):         # done with: a clock that differs must not make it stop the next build too
                        (out / "STOP").unlink()
                    break
                if caught:
                    why = f"stopped by {signal.Signals(caught[0]).name}"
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
    if broken:
        raise broken[0]
    print(meter.line(g, saver), flush=True)
    print(f"{why} | index now holds {saver.manifest['files']:,} files and {saver.manifest['vectors']:,} vectors in {len(saver.manifest['shards'])} shards "
          f"| the card waited for files {meter.s['starved']:.0f}s; the reader waited for the card {meter.s['blocked']:.0f}s"
          + (f" | could not read {len(unread):,} files, left as they were" if unread else ""), flush=True)
    if failed:                # not a ValueError or OSError: main would report those as a build that broke off
        raise SystemExit(f"{len(failed)} file(s) could not be indexed; first: {failed[0]!r}")


def build(a):
    """Build the index. A SIGTERM or SIGHUP that would kill the process is held until the index is saved, then delivered."""
    caught, held = [], []

    def hold_signals():
        if threading.current_thread() is not threading.main_thread():      # handlers can only be set from the main thread
            return
        for name in ("SIGTERM", "SIGHUP"):                                 # Windows has no SIGHUP
            sig = getattr(signal, name, None)
            if sig is not None and signal.getsignal(sig) == signal.SIG_DFL:      # ignored (nohup) or handled by the caller: left alone
                held.append(sig)
                signal.signal(sig, lambda signum, _: caught.append(signum))

    try:
        build_index(a, hold_signals, caught)
    except BaseException as exc:
        if caught:                # the signal below ends the process before anyone else can report this
            print(f"build failed while stopping: {exc!r}", file=sys.stderr, flush=True)
        raise
    finally:
        for sig in held:
            signal.signal(sig, signal.SIG_DFL)
        if caught:                # callers still see a process ended by the signal, even when the terminal is gone
            signal.raise_signal(caught[0])


def status(a):
    m = json.loads((Path(a.index) / "manifest.json").read_text(encoding="utf-8"))
    size = 0
    for f in Path(a.index).iterdir():
        with contextlib.suppress(OSError):     # a running build renames and removes files: one gone since the listing counts as nothing
            if f.is_file():
                size += f.stat().st_size
    print(json.dumps({"files": m["files"], "vectors": m["vectors"], "shards": len(m["shards"]), "model": m["model"],
                      "max_tokens": m["max_tokens"], "index_mb": round(size / 1e6, 1)}))


def sample(root, most):
    """Up to `most` chunks from files spread over the project, reading no more files than that takes. Same tree, same chunks."""
    files = sorted(rel for rel, size in mp.folder_packet.scan(root)[0]
                   if Path(rel).suffix.lower() in mp.CODE and size <= mp.MAX_FILE_BYTES)
    random.Random(0).shuffle(files)
    texts = []
    for rel in files:
        try:
            data = mp.read_text_file(Path(root) / rel)
        except OSError:
            continue
        if data is not None:
            texts += [mp.as_doc((rel, first, last, body)) for first, last, body, _ in file_chunks(mp.code_packet.decode(data)[0])]
        if len(texts) >= most:
            break
    return texts[:most]


def tune(a):
    """Time each token limit and budget on real chunks of this project, on this machine."""
    texts = sample(a.root, a.chunks)
    if not texts:
        raise ValueError(f"no text files to time under {a.root}")
    g = gpu.Gpu(a.model, device=a.device, max_tokens=TUNE_LIMITS[0], token_budget=TUNE_BUDGETS[0])
    device, budgets = g.device, TUNE_BUDGETS if g.fixed else TUNE_CPU_BUDGETS      # one device for every row
    g, rows = None, []
    print(f"{len(texts)} chunks\n{'max tokens':>10} {'token budget':>12} {'chunks/s':>9} {'card MB':>8}", flush=True)
    for limit in TUNE_LIMITS:
        for budget in budgets:
            row = {"max_tokens": limit, "token_budget": budget}
            try:
                g = gpu.Gpu(a.model, device=device, max_tokens=limit, token_budget=budget)
                took = []
                for _ in range(2):                      # the better pass counts: a card compiles during its first, and
                    t = time.perf_counter()             # another program can slow either one
                    g.embed(texts)
                    took.append(max(time.perf_counter() - t, 1e-9))
                row |= {"chunks_per_second": round(len(texts) / min(took), 1), "card_mb": gpu.card_memory()[0]}
            except (OSError, ValueError, ImportError):
                raise                                   # a wrong model, device or install fails every row alike
            except Exception as exc:                    # the runtime's own errors, such as a full card
                row["error"] = " ".join(str(exc).split())[:200] or repr(exc)
            g = None                                    # free the card before the next setting loads
            rows.append(row)
            print(f"{limit:>10} {budget:>12} {row.get('chunks_per_second', 'failed'):>9} {row.get('card_mb') or '-':>8}", flush=True)
    speed = {(r["max_tokens"], r["token_budget"]): r["chunks_per_second"] for r in rows if "error" not in r}
    if not speed:
        print(f"no setting ran: {rows[0]['error']}", file=sys.stderr)
        raise SystemExit(1)
    fastest, default, worth = {}, {}, []
    for limit in TUNE_LIMITS:
        ran = [b for b in budgets if (limit, b) in speed]
        default[str(limit)] = own = default_budget(limit)
        if ran:
            fastest[str(limit)] = best = max(ran, key=lambda b: speed[limit, b])
            if speed[limit, best] > TUNE_MARGIN * speed.get((limit, own), 0):
                worth.append(str(limit))
    print(json.dumps({"device": device, "chunks": len(texts), "fastest": fastest, "default": default, "worth_setting": worth,
                      "rows": rows}))


def main(started=None):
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
    b.add_argument("--meter", type=float, default=METER_S, help=f"Seconds between meter lines (default {METER_S}; 0 turns it off).")
    s = sub.add_parser("status")
    s.add_argument("index")
    t = sub.add_parser("tune", help="time each token limit and budget on this machine")
    t.add_argument("root")
    t.add_argument("--model", required=True)
    t.add_argument("--chunks", type=int, default=1024, help="Pieces of ROOT to time with (default 1024, about what build sends at once). Fewer is quicker and less exact.")
    t.add_argument("--device", default="auto", help="auto, cpu, cuda, cuda:N or dml:N (default auto)")
    a = ap.parse_args()
    a.started = started
    if a.cmd == "build" and a.readers < 1:
        ap.error("--readers must be at least 1")
    if a.cmd == "build":      # a negative limit is truthy: it would skip the default below and go into the build
        for flag, least in (("--seconds", 0), ("--max-tokens", 1), ("--token-budget", 0), ("--meter", 0)):
            if getattr(a, flag[2:].replace("-", "_")) < least:
                ap.error(f"{flag} must be at least {least}")
    if a.cmd == "tune" and a.chunks < 1:
        ap.error("--chunks must be at least 1")
    if a.cmd == "build" and not a.token_budget:
        a.token_budget = default_budget(a.max_tokens)
    try:
        {"build": build, "status": status, "tune": tune}[a.cmd](a)
    except (OSError, ValueError) as exc:
        if not getattr(a, "changing", False):      # nothing indexed yet: a bad ROOT, INDEX or option
            ap.error(str(exc))
        what = " ".join(str(exc).splitlines()) or repr(exc)
        print(f"build failed: {what}; the next build carries on from the last part that was saved",
              file=sys.stderr, flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main(STARTED)
