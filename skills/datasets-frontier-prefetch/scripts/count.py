"""Count files in a tree and find known copies without a model.

  count.py build ROOT INDEX [--threads auto] [--seconds N] [--meter 15]
  count.py report INDEX [--depth 2] [--top 40]

Use a separate index for each resolved root. Older unlabelled tables can still be reported.
  1. Count paths, sizes and modification times. Skip links, junctions, inaccessible entries, names
     containing line breaks and Linux system folders. Count secret-looking files without opening them.
  2. Hash non-empty, non-secret files whose size is shared with another eligible file. An online-only
     cloud file is counted and never opened, because a read downloads it.
     A repeat build reuses hashes for paths with the same size and modification time.
No known copy does not prove uniqueness. Check the files before deleting anything.

--threads auto times 1, 4, 8 and 16 readers on the first files and keeps the fastest: that is the live tuning,
and the best number depends on the SSD and on what else is using it. The hashes made while tuning are kept.

--seconds stops the hashing, tuning included, before the next file is opened. A file named STOP in INDEX
does the same within about half a second, because it is looked for twice a second.
Files already being read are finished and saved. One build at a time may use an INDEX.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import contextlib
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))
import packet as code_packet  # noqa: E402  (the secret-name rules)

BLOCK = 1 << 20
SF_DATALESS = 0x40000000                           # macOS st_flags: the content is in iCloud, a read downloads it
CLOUD_ATTRIBUTES = 0x400000 | 0x40000 | 0x1000     # Windows: recall on data access, recall on open, offline (OneDrive, Dropbox)
# Kernel tables that look like files: /proc/kcore alone reports about 140 TB.
SYSTEM_FOLDERS = frozenset(("/proc", "/sys")) if sys.platform.startswith("linux") else frozenset()
COUNT_TABLES = ("files.tsv", "files.tsv.tmp", "hashes.tsv", "report.json")
LINE_BREAK = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
NEEDS_ESCAPE = re.compile(r"[\t\ud800-\udfff]")


def disk_spelling(path):
    """A resolved folder as its parents list it. Windows does this in resolve(). macOS keeps the letters that were typed, so
    one folder typed in another case or Unicode form would get another digest."""
    fold = lambda s: unicodedata.normalize("NFC", s).casefold()
    at = Path(path.anchor)
    for part in path.parts[1:]:
        try:
            names = os.listdir(at)
        except OSError:
            names = [part]                         # a folder this user cannot list: its name stays as typed
        if part not in names:
            same = [n for n in names if fold(n) == fold(part)]
            part = same[0] if len(same) == 1 else part
        at = at / part
    return at


def bind_root(root, index, legacy_names=COUNT_TABLES, *, create=True):
    """Bind an index to a resolved directory, or verify it without writing when create=False.

    legacy_names contains names or glob patterns identifying an existing unlabelled index.
    Only the digest of the resolved path is kept. Call before changing any index files.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("ROOT is not a folder")
    typed, root = root, disk_spelling(root)
    out = Path(index)
    marker = out / "ROOT.sha256"
    digest = hashlib.sha256(os.fsencode(root)).hexdigest().encode("ascii") + b"\n"
    if marker.is_symlink() or os.path.lexists(marker) and not marker.is_file():
        raise ValueError("invalid root marker; use a new index")
    if marker.is_file():
        # An index made before 1.11.0 holds the digest of the path as it was typed.
        if marker.read_bytes() not in (digest, hashlib.sha256(os.fsencode(typed)).hexdigest().encode("ascii") + b"\n"):
            raise ValueError("index belongs to another root (different folder) or its marker is invalid; use a new index")
    else:
        if not create or any(any(out.glob(pattern)) for pattern in legacy_names):
            raise ValueError("index has no root label; keep it for reporting and use a new index")
        out.mkdir(parents=True, exist_ok=True)
        temp = out / f"ROOT.sha256.{os.getpid()}.{os.urandom(4).hex()}.tmp"
        try:
            with temp.open("xb") as fh:
                fh.write(digest)
            try:
                os.link(temp, marker)              # appears complete or not at all, and never replaces a marker
            except FileExistsError:                # another first build won the race: accept its marker if it is ours
                if marker.read_bytes() != digest:
                    raise ValueError("index belongs to another root (different folder) or its marker is invalid; use a new index") from None
            except (OSError, NotImplementedError):
                try:
                    fh = marker.open("xb")         # a file system without hard links: write as before
                except FileExistsError:            # the same race as above
                    if marker.read_bytes() != digest:
                        raise ValueError("index belongs to another root (different folder) or its marker is invalid; use a new index") from None
                else:
                    try:
                        with fh:
                            fh.write(digest)
                    except BaseException:          # a full disk: an empty or part marker would refuse every later build
                        with contextlib.suppress(OSError):
                            marker.unlink()
                        raise
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()
    return root


def replace_file(tmp, dest, tries=20, pause=0.05):
    """os.replace, tried again for about a second as holder.py does: on Windows a scanner or reader holding dest open
    makes it fail for a moment."""
    for n in range(tries):
        try:
            return os.replace(tmp, dest)
        except PermissionError:
            if os.name != "nt" or n == tries - 1:  # elsewhere a refusal is permanent: no wait
                raise
            time.sleep(pause)


@contextlib.contextmanager
def only_build(out):
    """Refuse a second build on the same index. The system drops the lock when the process ends, even after a kill."""
    marker = out / "ROOT.sha256"
    try:
        fh = marker.open("rb" if os.name == "nt" else "r+b", buffering=0)   # NFS needs write access for an exclusive lock
    except OSError:
        fh = marker.open("rb", buffering=0)        # a read-only marker: lock as before
    with fh:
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


def online_only(info, path=""):
    """True for a cloud placeholder: its size is known, but its content is not on this computer and a read downloads it."""
    return bool(getattr(info, "st_flags", 0) & SF_DATALESS or getattr(info, "st_file_attributes", 0) & CLOUD_ATTRIBUTES)


def walk(root, *, skipped=None, prune=None, away=None, unread=None):
    """Every file under root: (relative path, size, modified time, secret?). Opens nothing, follows no link.
    A folder whose name is in prune (exact match) is not entered; without prune every folder is walked.
    The paths of online-only files are added to away, and those of folders and entries that are there but cannot be
    read to unread ("" is root). Linux system folders are entered only when one is root itself."""
    out, secret_dirs = [], code_packet.SECRET_FOLDERS
    stack = [("", any(p.lower() in secret_dirs for p in Path(os.path.realpath(root)).parts))]
    prune = prune or ()
    base = os.path.realpath(root) if SYSTEM_FOLDERS else ""
    if skipped is None:
        skipped = Counter()
    while stack:
        rel, hidden = stack.pop()
        try:
            entries = list(os.scandir(os.path.join(root, rel)))
        except OSError as exc:
            skipped["inaccessible"] += 1
            # Windows says "not found" of a folder it lists but does not open, too: counted as unread, the safe side.
            if unread is not None and (os.name == "nt" or not isinstance(exc, FileNotFoundError)):
                unread.add(rel)
            continue
        for e in entries:
            r = f"{rel}/{e.name}" if rel else e.name
            try:
                if LINE_BREAK.search(e.name):
                    skipped["line breaks"] += 1
                    continue
                if e.is_symlink() or is_junction(e):
                    skipped["links"] += 1
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name in prune:
                        continue
                    if SYSTEM_FOLDERS and os.path.join(base, *r.split("/")) in SYSTEM_FOLDERS:
                        skipped["system folders"] += 1
                        continue
                    stack.append((r, hidden or e.name.lower() in secret_dirs))
                elif e.is_file(follow_symlinks=False):
                    # On Windows the listing's size and time stay old for a hard link's other name and for a file still
                    # held open by its writer, so ask the file itself. This reads no content.
                    # A path Windows lists but does not open by name (too long, or ending in a dot) keeps the listing's,
                    # and so does an online-only file: one mark of those is in the listing only, and asking could fetch it.
                    st = e.stat(follow_symlinks=False)
                    if os.name == "nt" and not online_only(st, r):
                        with contextlib.suppress(OSError):
                            st = os.stat(e.path, follow_symlinks=False)
                    if away is not None and online_only(st, r):
                        away.add(r)
                    out.append((r, st.st_size, st.st_mtime_ns, hidden or code_packet.looks_secret(e.name)))
            except OSError as exc:
                skipped["inaccessible"] += 1
                if unread is not None and not isinstance(exc, FileNotFoundError):
                    unread.add(r)
                continue
    return out


def file_hash(path):
    h = hashlib.blake2b(digest_size=16)
    try:
        info = os.lstat(path)
        if online_only(info, path):
            return None                            # sent to the cloud since the walk: never opened, stays pending like an unreadable file
        if not stat.S_ISREG(info.st_mode):
            return None                            # a link, pipe or device since the walk: a link leads out of ROOT, a pipe never ends
        with open(path, "rb", opener=lambda p, flags: os.open(p, flags | getattr(os, "O_NOFOLLOW", 0))) as f:
            while True:
                b = f.read(BLOCK)
                if not b:
                    break
                h.update(b)
    except OSError:
        return None
    return h.hexdigest()


def tune(sample, hash_part, raw=None):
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
        if raw is not None:
            raw[threads] = len(part) / dt              # unrounded files/s, for ranking
    return out


def read_hashes(path):
    hashes = {}
    if path.is_file():
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t", 3)
                if len(parts) == 4 and line.endswith("\n"):    # no line end: a write cut short, not a record
                    try:
                        hashes[decode_path(parts[3])] = (int(parts[0]), int(parts[1]), parts[2])
                    except ValueError:
                        continue
    return hashes


def ends_mid_line(path):
    """True when the last write to a table was cut short, for example by a kill, and left no line end."""
    try:
        with path.open("rb") as fh:
            return fh.seek(0, os.SEEK_END) > 0 and fh.seek(-1, os.SEEK_END) >= 0 and fh.read(1) != b"\n"
    except OSError:
        return False


def eligible(f):
    """True for a walk() record that may be hashed: not empty and not secret. build and report must agree on this."""
    return f[1] > 0 and not f[3]


def size_counts(files):
    """How many eligible files have each size. A file is hashed only when another eligible file shares its size."""
    return Counter(f[1] for f in files if eligible(f))


def build(a):
    root, out = bind_root(a.root, a.index), Path(a.index)
    with only_build(out):                       # the lock first: a build that is refused must not clear the STOP meant for the running one
        (out / "STOP").unlink(missing_ok=True)  # left from an earlier stop; one that appears from here on is honoured
        build_tables(a, root, out)


def build_tables(a, root, out):
    t = time.perf_counter()
    skipped, away = Counter(), set()
    files = walk(root, skipped=skipped, away=away)
    count_s = time.perf_counter() - t
    total = sum(f[1] for f in files)
    print(f"count: {len(files):,} files, {total / 1e9:.2f} GB in {count_s:.0f}s ({len(files) / max(count_s, 1e-6):,.0f} files/s, nothing opened)", flush=True)
    if skipped:
        print("excluded entries: " + ", ".join(f"{reason}: {n:,}" for reason, n in sorted(skipped.items())), flush=True)
    with open(out / "files.tsv.tmp", "w", encoding="utf-8", newline="\n") as fh:
        for r, s, m, sec in files:
            fh.write(f"{s}\t{m}\t{int(sec)}\t{encode_path(r)}\n")
    replace_file(out / "files.tsv.tmp", out / "files.tsv")
    hp = out / "hashes.tsv"
    done = read_hashes(hp)
    current = {f[0]: (f[1], f[2]) for f in files}
    # Drop lines for changed or missing paths. When a folder could not be listed, a path not seen may still be there.
    away_now = bool(skipped["inaccessible"])
    done = {r: h for r, h in done.items() if current.get(r, h[:2] if away_now else None) == h[:2]}
    with open(out / "hashes.tsv.tmp", "w", encoding="utf-8", newline="\n") as fh:
        for r, (s, m, h) in done.items():
            fh.write(f"{s}\t{m}\t{h}\t{encode_path(r)}\n")
    replace_file(out / "hashes.tsv.tmp", hp)
    sizes = size_counts(files)
    todo = [f for f in files if eligible(f) and sizes[f[1]] > 1 and done.get(f[0], (None, None))[:2] != (f[1], f[2])]
    cloud = [f for f in todo if f[0] in away]      # possible copies, but reading them would download them
    todo = [f for f in todo if f[0] not in away]
    alone = sum(1 for f in files if eligible(f) and sizes[f[1]] == 1)
    reused = sum(sizes.values()) - alone - len(todo) - len(cloud)
    print(f"hash: {alone:,} files have no size match among eligible files | {reused:,} already hashed | to do {len(todo):,} "
          f"({sum(f[1] for f in todo) / 1e9:.2f} GB) | secrets counted, never opened: {sum(1 for f in files if f[3]):,}", flush=True)
    if cloud:
        print(f"online only, never opened: {len(cloud):,} ({sum(f[1] for f in cloud) / 1e9:.2f} GB) that match another file's size. "
              "Copies among them stay unchecked. To check them, keep them on this device and build again.", flush=True)
    t0 = last = time.perf_counter()
    n = nbytes = look = unreadable = 0
    deadline = t0 + a.seconds if a.seconds else None
    why = "finished"

    def read(f):
        """The hash of one file, '' when it cannot be read, or None once the time is up or STOP exists (looked for twice a second)."""
        nonlocal why, look
        now = time.perf_counter()
        if why == "finished" and deadline and now > deadline:
            why = f"stopped at {a.seconds}s"
        elif why == "finished" and now >= look:
            look = now + 0.5
            if (out / "STOP").exists():
                why = "stopped by the STOP file"
        if why != "finished":
            return None
        return file_hash(os.path.join(root, f[0])) or ""

    def meter(threads):
        nonlocal last
        last, dt = time.perf_counter(), time.perf_counter() - t0
        fh.flush()
        print(f"{dt:6.0f}s hashed {n:,}/{len(todo):,} | {nbytes / 1e6:,.0f} MB | {n / dt:,.0f} files/s, {nbytes / 1e6 / dt:,.1f} MB/s | {threads} readers", flush=True)

    def hash_part(pool, part, threads):
        nonlocal n, nbytes, unreadable
        for f, h in zip(part, pool.map(read, part)):
            if h:
                fh.write(f"{f[1]}\t{f[2]}\t{h}\t{encode_path(f[0])}\n")
                n += 1
                nbytes += f[1]
            elif h is not None:
                unreadable += 1
            if a.meter > 0 and time.perf_counter() - last >= a.meter:
                meter(threads)
        fh.flush()
        return why == "finished"

    torn = ends_mid_line(hp)
    with open(hp, "a", encoding="utf-8", newline="\n") as fh:
        if torn:
            fh.write("\t\n")                       # end the cut line; the tab keeps its part path from naming a real file
        threads, tuned = 8 if a.threads == "auto" else int(a.threads), 0
        if a.threads == "auto" and len(todo) >= 2000:
            raw = {}
            speeds, tuned = tune(todo[:2000], hash_part, raw), 2000
            if why == "finished":
                threads = max(speeds, key=lambda k: raw[k])
                print(f"tuning (files/s, MB/s) by readers: {speeds} -> {threads} readers", flush=True)
        with ThreadPoolExecutor(threads) as pool:
            for start in range(tuned, len(todo), 2000):
                if why != "finished" or not hash_part(pool, todo[start:start + 2000], threads):
                    break
                if a.meter > 0 and time.perf_counter() - last >= a.meter:
                    meter(threads)
    dt = time.perf_counter() - t0
    print(f"{why} | hashed {n:,} files, {nbytes / 1e9:.2f} GB in {dt:.0f}s ({n / max(dt, 1e-6):,.0f} files/s, {nbytes / 1e6 / max(dt, 1e-6):,.1f} MB/s)"
          f" | pending hashes: {len(todo) - n:,}"
          + (f" | unreadable: {unreadable:,} (could not be opened or read)" if unreadable else ""), flush=True)


def load(index):
    d = Path(index)
    files = []
    with (d / "files.tsv").open(encoding="utf-8") as fh:
        for line in fh:
            s, m, sec, r = line.rstrip("\n").split("\t", 3)
            files.append((decode_path(r), int(s), int(m), sec == "1"))
    return files, read_hashes(d / "hashes.tsv")


def fit(name, width):
    """name cut and padded to width terminal columns, its characters unchanged. A mark stays with its letter."""
    out, used = "", 0
    for c in name:
        if unicodedata.category(c) in ("Mn", "Me", "Cf") and c != "\xad" or "\u1160" <= c <= "\u11ff" or "\ud7b0" <= c <= "\ud7ff":
            columns = 0                            # accents, joiners, and the Hangul vowels and finals macOS splits off
        else:
            columns = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if used + columns > width:
            break
        out += c
        used += columns
    return out + " " * (width - used)


def report(a):
    files, hashes = load(a.index)
    key = {}                                   # path -> matching stored hash
    groups = defaultdict(list)
    for r, s, m, sec in files:
        h = hashes.get(r)
        if eligible((r, s, m, sec)) and h and h[:2] == (s, m):
            key[r] = h[2]
            groups[h[2]].append(r)
    total = sum(f[1] for f in files)
    dup_files = sum(len(v) - 1 for v in groups.values() if len(v) > 1)
    size_of = {f[0]: f[1] for f in files}
    dup_bytes = sum(size_of[v[0]] * (len(v) - 1) for v in groups.values() if len(v) > 1)
    sizes = size_counts(files)
    waiting = sum(1 for f in files if eligible(f) and sizes[f[1]] > 1 and f[0] not in key)
    print(f"{len(files):,} files, {total / 1e9:.2f} GB | extra copies: {dup_files:,} files, {dup_bytes / 1e9:.2f} GB "
          f"({dup_bytes / max(total, 1):.0%} of the space) | still to hash: {waiting:,}")
    print(f"Unchecked files: {len(files) - len(key):,}. These can include secret names, empty files, "
          f"files without an eligible size match and pending hashes ({waiting:,}).")
    print("The walk excludes links, inaccessible entries, names with line breaks and Linux system folders (/proc, /sys). "
          "No known copy does not prove uniqueness.")
    if waiting:
        print(f"unverified: {waiting:,} files still need a hash.")
    def top(path):                             # the folder that holds the file, cut to --depth; "." for the root itself
        return "/".join(path.split("/")[:-1][:a.depth]) or "."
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
        print(f"{fit(name, 46)} {v[0]:>8,} {v[1] / 1e6:>8,.0f} {v[2]:>18,} {v[3] / 1e6:>7,.0f} {v[4]:>19,} {v[5] / 1e6:>7,.0f} {(v[1] - v[3] - v[5]) / 1e6:>16,.0f}")
    temp = Path(a.index) / f"report.json.{os.getpid()}.tmp"    # a failed or interrupted write must not cut the earlier report
    try:
        temp.write_text(json.dumps({k: v for k, v in stat.items()}), encoding="utf-8")
        replace_file(temp, Path(a.index) / "report.json")
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()
    note = code_packet.size_note(total, len(files))
    if note:
        print(f"\n{note}")


class Output:
    """Standard output that goes quiet once its reader has closed the pipe (| head), so the work itself still finishes."""
    def __init__(self, out):
        self.out, self.quiet = out, out is None

    def attempt(self, call, *args):
        try:
            call(*args)
        except OSError as exc:
            # Windows reports a closed pipe as EINVAL. Any other error, such as a full disk, is still an error.
            if not (isinstance(exc, BrokenPipeError) or os.name == "nt" and exc.errno == errno.EINVAL):
                raise
            self.quiet = True
            with contextlib.suppress(OSError, ValueError, AttributeError):
                null = os.open(os.devnull, os.O_WRONLY)
                try:
                    os.dup2(null, self.out.fileno())   # text still buffered goes here, so the flush at exit does not fail
                finally:
                    os.close(null)

    def write(self, text):
        if not self.quiet:
            self.attempt(self.out.write, text)
        return len(text)

    def flush(self):
        if not self.quiet:
            self.attempt(self.out.flush)


def thread_count(text):
    """--threads: auto, or a whole number of 1 or more. Checked before the walk, which can take minutes."""
    if text == "auto":
        return text
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not auto or a whole number of 1 or more")
    return n


def whole_seconds(text):
    """--seconds: 0 for no limit, or more. A negative limit would stop the build before its first file."""
    try:
        n = int(text)
    except ValueError:
        n = -1
    if n < 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of 0 or more")
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("root")
    b.add_argument("index")
    b.add_argument("--threads", type=thread_count, default="auto")
    b.add_argument("--seconds", type=whole_seconds, default=0)
    b.add_argument("--meter", type=float, default=15)
    r = sub.add_parser("report")
    r.add_argument("index")
    r.add_argument("--depth", type=int, default=2)
    r.add_argument("--top", type=int, default=40)
    a = ap.parse_args()
    try:
        with contextlib.redirect_stdout(Output(sys.stdout)):
            {"build": build, "report": report}[a.cmd](a)
            with contextlib.suppress(OSError):         # an error other than a closed pipe shows at exit, as before
                sys.stdout.flush()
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
