"""Count files in a tree and find known copies without a model.

  count.py build ROOT INDEX [--threads auto] [--seconds N] [--meter 15]
  count.py report INDEX [--depth 2] [--top 40]

Use a separate index for each resolved root. Older unlabelled tables can still be reported.
  1. Count paths, sizes and modification times. Skip links, junctions, inaccessible entries and
     names containing line breaks. Count secret-looking files without opening them.
  2. Hash non-empty, non-secret files whose size is shared with another eligible file.
     A repeat build reuses hashes for paths with the same size and modification time.
No known copy does not prove uniqueness. Check the files before deleting anything.

--threads auto times 1, 4, 8 and 16 readers on the first files and keeps the fastest: that is the live tuning,
and the best number depends on the SSD and on what else is using it. The hashes made while tuning are kept.

--seconds and a file named STOP in INDEX stop the hashing, tuning included, before the next file is opened.
Files already being read are finished and saved. One build at a time may use an INDEX.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import packet as code_packet  # noqa: E402  (the secret-name rules)

BLOCK = 1 << 20
COUNT_TABLES = ("files.tsv", "files.tsv.tmp", "hashes.tsv", "report.json")
LINE_BREAK = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
NEEDS_ESCAPE = re.compile(r"[\t\ud800-\udfff]")


def bind_root(root, index, legacy_names=COUNT_TABLES, *, create=True):
    """Bind an index to a resolved directory, or verify it without writing when create=False.

    legacy_names contains names or glob patterns identifying an existing unlabelled index.
    Only the digest of the resolved path is kept. Call before changing any index files.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("ROOT is not a folder")
    out = Path(index)
    marker = out / "ROOT.sha256"
    digest = hashlib.sha256(os.fsencode(root)).hexdigest().encode("ascii") + b"\n"
    if marker.is_symlink() or os.path.lexists(marker) and not marker.is_file():
        raise ValueError("invalid root marker; use a new index")
    if marker.is_file():
        if marker.read_bytes() != digest:
            raise ValueError("index belongs to another root (different folder) or its marker is invalid; use a new index")
    else:
        if not create or any(any(out.glob(pattern)) for pattern in legacy_names):
            raise ValueError("index has no root label; keep it for reporting and use a new index")
        out.mkdir(parents=True, exist_ok=True)
        with marker.open("xb") as fh:
            fh.write(digest)
    return root


@contextlib.contextmanager
def only_build(out):
    """Refuse a second build on the same index. The system drops the lock when the process ends, even after a kill."""
    with (out / "ROOT.sha256").open("rb", buffering=0) as fh:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(1 << 30)                   # far past the text, which other processes still read
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            raise ValueError("another build is using this index; wait for it to finish") from None
        except OSError:
            pass                                   # a file system without locks: build as before
        yield


def encode_path(rel):
    """Keep ordinary paths unchanged and escape tabs or POSIX surrogate bytes in one UTF-8 field."""
    return "./" + json.dumps(rel, ensure_ascii=True) if NEEDS_ESCAPE.search(rel) else rel


def decode_path(field):
    """A relative path from walk() never starts with './', so literal escape text stays literal."""
    return json.loads(field[2:]) if field.startswith('./"') else field


def is_junction(entry):
    """DirEntry.is_junction came with Python 3.12. Before that, read the tag the folder listing already returned."""
    if hasattr(entry, "is_junction"):
        return entry.is_junction()
    return os.name == "nt" and entry.stat(follow_symlinks=False).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT


def walk(root, *, skipped=None, prune=None):
    """Every file under root: (relative path, size, modified time, secret?). Opens nothing, follows no link.
    A folder whose name is in prune (exact match) is not entered; without prune every folder is walked."""
    out, stack, secret_dirs = [], [("", False)], code_packet.SECRET_FOLDERS
    prune = prune or ()
    if skipped is None:
        skipped = Counter()
    while stack:
        rel, hidden = stack.pop()
        try:
            entries = list(os.scandir(os.path.join(root, rel)))
        except OSError:
            skipped["inaccessible"] += 1
            continue
        for e in entries:
            try:
                if LINE_BREAK.search(e.name):
                    skipped["line breaks"] += 1
                    continue
                if e.is_symlink() or is_junction(e):
                    skipped["links"] += 1
                    continue
                r = f"{rel}/{e.name}" if rel else e.name
                if e.is_dir(follow_symlinks=False):
                    if e.name in prune:
                        continue
                    stack.append((r, hidden or e.name.lower() in secret_dirs))
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    out.append((r, st.st_size, st.st_mtime_ns, hidden or code_packet.looks_secret(e.name)))
            except OSError:
                skipped["inaccessible"] += 1
                continue
    return out


def file_hash(path):
    h = hashlib.blake2b(digest_size=16)
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(BLOCK)
                if not b:
                    break
                h.update(b)
    except OSError:
        return None
    return h.hexdigest()


def tune(sample, hash_part):
    """Files a second with 1, 4, 8 and 16 readers, each on every fourth file so all see the same mix of sizes.
    hash_part(pool, part, threads) hashes and saves part, and returns False when the run was told to stop."""
    out = {}
    for i, threads in enumerate((1, 4, 8, 16)):
        part = sample[i::4]
        t = time.perf_counter()
        with ThreadPoolExecutor(threads) as pool:
            if not hash_part(pool, part, threads):
                break
        dt = time.perf_counter() - t
        out[threads] = (round(len(part) / dt), round(sum(r[1] for r in part) / 1e6 / dt, 1))
    return out


def read_hashes(path):
    hashes = {}
    if path.is_file():
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t", 3)
                if len(parts) == 4:
                    hashes[decode_path(parts[3])] = (int(parts[0]), int(parts[1]), parts[2])
    return hashes


def build(a):
    root, out = bind_root(a.root, a.index), Path(a.index)
    with only_build(out):
        build_tables(a, root, out)


def build_tables(a, root, out):
    t = time.perf_counter()
    skipped = Counter()
    files = walk(root, skipped=skipped)
    count_s = time.perf_counter() - t
    total = sum(f[1] for f in files)
    print(f"count: {len(files):,} files, {total / 1e9:.2f} GB in {count_s:.0f}s ({len(files) / max(count_s, 1e-6):,.0f} files/s, nothing opened)", flush=True)
    if skipped:
        print("excluded entries: " + ", ".join(f"{reason}: {n:,}" for reason, n in sorted(skipped.items())), flush=True)
    with open(out / "files.tsv.tmp", "w", encoding="utf-8", newline="\n") as fh:
        for r, s, m, sec in files:
            fh.write(f"{s}\t{m}\t{int(sec)}\t{encode_path(r)}\n")
    os.replace(out / "files.tsv.tmp", out / "files.tsv")
    hp = out / "hashes.tsv"
    done = read_hashes(hp)
    sizes = Counter(f[1] for f in files if f[1] > 0 and not f[3])
    todo = [f for f in files if f[1] > 0 and not f[3] and sizes[f[1]] > 1 and done.get(f[0], (None, None))[:2] != (f[1], f[2])]
    alone = sum(1 for f in files if f[1] > 0 and not f[3] and sizes[f[1]] == 1)
    reused = sum(sizes.values()) - alone - len(todo)
    print(f"hash: {alone:,} files have no size match among eligible files | {reused:,} already hashed | to do {len(todo):,} "
          f"({sum(f[1] for f in todo) / 1e9:.2f} GB) | secrets counted, never opened: {sum(1 for f in files if f[3]):,}", flush=True)
    t0 = last = time.perf_counter()
    n = nbytes = look = 0
    deadline = t0 + a.seconds if a.seconds else None
    why = "finished"

    def read(f):
        """The hash of one file, or None once the time is up or STOP exists (looked for twice a second)."""
        nonlocal why, look
        now = time.perf_counter()
        if why == "finished" and deadline and now > deadline:
            why = f"stopped at {a.seconds}s"
        elif why == "finished" and now >= look:
            look = now + 0.5
            if (out / "STOP").exists():
                why = "stopped by the STOP file"
        return file_hash(os.path.join(root, f[0])) if why == "finished" else None

    def meter(threads):
        nonlocal last
        last, dt = time.perf_counter(), time.perf_counter() - t0
        fh.flush()
        print(f"{dt:6.0f}s hashed {n:,}/{len(todo):,} | {nbytes / 1e6:,.0f} MB | {n / dt:,.0f} files/s, {nbytes / 1e6 / dt:,.1f} MB/s | {threads} readers", flush=True)

    def hash_part(pool, part, threads):
        nonlocal n, nbytes
        for f, h in zip(part, pool.map(read, part)):
            if h:
                fh.write(f"{f[1]}\t{f[2]}\t{h}\t{encode_path(f[0])}\n")
                n += 1
                nbytes += f[1]
            if a.meter > 0 and time.perf_counter() - last >= a.meter:
                meter(threads)
        fh.flush()
        return why == "finished"

    with open(hp, "a", encoding="utf-8", newline="\n") as fh:
        threads, tuned = 8 if a.threads == "auto" else int(a.threads), 0
        if a.threads == "auto" and len(todo) >= 2000:
            speeds, tuned = tune(todo[:2000], hash_part), 2000
            if why == "finished":
                threads = max(speeds, key=lambda k: speeds[k][0])
                print(f"tuning (files/s, MB/s) by readers: {speeds} -> {threads} readers", flush=True)
        with ThreadPoolExecutor(threads) as pool:
            for start in range(tuned, len(todo), 2000):
                if why != "finished" or not hash_part(pool, todo[start:start + 2000], threads):
                    break
                if time.perf_counter() - last >= a.meter:
                    meter(threads)
    dt = time.perf_counter() - t0
    print(f"{why} | hashed {n:,} files, {nbytes / 1e9:.2f} GB in {dt:.0f}s ({n / max(dt, 1e-6):,.0f} files/s, {nbytes / 1e6 / max(dt, 1e-6):,.1f} MB/s)"
          f" | pending hashes: {len(todo) - n:,}", flush=True)


def load(index):
    d = Path(index)
    files = []
    with (d / "files.tsv").open(encoding="utf-8") as fh:
        for line in fh:
            s, m, sec, r = line.rstrip("\n").split("\t", 3)
            files.append((decode_path(r), int(s), int(m), sec == "1"))
    return files, read_hashes(d / "hashes.tsv")


def report(a):
    files, hashes = load(a.index)
    key = {}                                   # path -> matching stored hash
    groups = defaultdict(list)
    for r, s, m, sec in files:
        h = hashes.get(r)
        if not sec and s > 0 and h and h[:2] == (s, m):
            key[r] = h[2]
            groups[h[2]].append(r)
    total = sum(f[1] for f in files)
    dup_files = sum(len(v) - 1 for v in groups.values() if len(v) > 1)
    size_of = {f[0]: f[1] for f in files}
    dup_bytes = sum(size_of[v[0]] * (len(v) - 1) for v in groups.values() if len(v) > 1)
    sizes = Counter(f[1] for f in files if f[1] > 0 and not f[3])
    waiting = sum(1 for f in files if f[1] > 0 and not f[3] and sizes[f[1]] > 1 and f[0] not in key)
    print(f"{len(files):,} files, {total / 1e9:.2f} GB | extra copies: {dup_files:,} files, {dup_bytes / 1e9:.2f} GB "
          f"({dup_bytes / max(total, 1):.0%} of the space) | still to hash: {waiting:,}")
    print(f"Unchecked files: {len(files) - len(key):,}. These can include secret names, empty files, "
          f"files without an eligible size match and pending hashes ({waiting:,}).")
    print("The walk excludes links, inaccessible entries and names with line breaks. "
          "No known copy does not prove uniqueness.")
    if waiting:
        print(f"unverified: {waiting:,} files still need a hash.")
    def top(path):
        return "/".join(path.split("/")[:a.depth])
    spread = {k: len({top(o) for o in v}) > 1 for k, v in groups.items()}   # hash -> copies in more than one folder?
    stat = defaultdict(lambda: [0, 0, 0, 0, 0, 0])   # files, bytes, files with a copy outside, bytes of those, files copied only inside, bytes
    for r, s, m, sec in files:
        me = top(r)
        row = stat[me]
        row[0] += 1
        row[1] += s
        k = key.get(r)
        if k and len(groups[k]) > 1:
            if spread[k]:
                row[2] += 1
                row[3] += s
            else:
                row[4] += 1
                row[5] += s
    print(f"\n{'folder':46} {'files':>8} {'MB':>8} {'copy also outside':>18} {'MB':>7} {'copy inside':>19} {'MB':>7} {'no known copy MB':>16}")
    for name, v in sorted(stat.items(), key=lambda kv: -kv[1][1])[:a.top]:
        name = name.encode("utf-8", "backslashreplace").decode("utf-8").replace("\t", "\\t")
        print(f"{name[:46]:46} {v[0]:>8,} {v[1] / 1e6:>8,.0f} {v[2]:>18,} {v[3] / 1e6:>7,.0f} {v[4]:>19,} {v[5] / 1e6:>7,.0f} {(v[1] - v[3] - v[5]) / 1e6:>16,.0f}")
    (Path(a.index) / "report.json").write_text(json.dumps({k: v for k, v in stat.items()}), encoding="utf-8")
    note = code_packet.size_note(total, len(files))
    if note:
        print(f"\n{note}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("root")
    b.add_argument("index")
    b.add_argument("--threads", default="auto")
    b.add_argument("--seconds", type=int, default=0)
    b.add_argument("--meter", type=float, default=15)
    r = sub.add_parser("report")
    r.add_argument("index")
    r.add_argument("--depth", type=int, default=2)
    r.add_argument("--top", type=int, default=40)
    a = ap.parse_args()
    try:
        {"build": build, "report": report}[a.cmd](a)
    except (ValueError, OSError) as exc:
        ap.print_usage(sys.stderr)
        print(f"{ap.prog}: error: {exc}", file=sys.stderr)
        stop = SystemExit(2)
        stop.args = (str(exc),)
        raise stop from None


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
