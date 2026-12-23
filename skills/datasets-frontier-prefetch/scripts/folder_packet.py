#!/usr/bin/env python3
"""Build a folder packet: one text file that lets an agent with no tools read a whole folder.

For each folder it writes `<out-dir>/<folder name>.md`: the size of the folder, a tree two levels deep with
file counts and megabytes, the file types, and then the start of its text files, notes and results first and
shallow before deep, until the size limit is reached. The packet says how many files it showed and how many
it cut, so the reader can say what it did not see.

It reads only inside the folder, never follows a link or junction, never opens a file that looks like a secret
(the same name rules as packet.py), and skips package and cache folders. Same folder, same packet:
packets this script wrote earlier are left out when --out-dir is inside the folder. A folder or file it cannot
list or measure is named at the top and counted in unreadable_skipped.

Usage: folder_packet.py --out-dir packets FOLDER [FOLDER ...] [--max-bytes 300000] [--head 2500] [--jsonl]
Prints one JSON row per folder, in input order, with counts for shown, clipped_files, binary_skipped,
unreadable_skipped, size_skipped and secrets_skipped. Exit 0 for success, 1 for a failed row, 2 for bad input.
"""
import argparse
import codecs
from collections import Counter
import json
import os
from pathlib import Path
import stat
import sys

if sys.version_info < (3, 10):   # the oldest version the suite is run on
    sys.exit("folder_packet.py needs Python 3.10 or later")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import packet  # noqa: E402

MARKER = "# Folder packet (built by prefetch folder_packet.py)"
DEFAULT_MAX_BYTES = 300_000   # about 120,000 tokens: fits a 200,000-token model with room for the answer
DEFAULT_HEAD = 2_500          # bytes shown from the start of each file
MAX_TREE_ROWS = 400
TMP_PREFIX = ".packet."       # a packet being written: <out-dir>/.packet.<pid>.<random>.tmp
FIRST = (".md", ".markdown", ".txt", ".rst", ".tsv", ".csv")   # notes and results: shown before code
LOGS = (".log", ".out", ".err")                                  # run output: shown last, so it is cut first
TEXT = frozenset("." + e for e in packet.KNOWN_EXT - {"pem", "key", "pfx", "token", "env", "lock", "ipynb"}) | set(LOGS)


def scan(root, *, out=None, unseen=None):
    """Walk the folder once. Returns (text files as (relative posix path, size), per-part file counts,
    per-part bytes, file types, how many secret-looking files and folders were skipped).
    Leaves out folder packets and temporary files of this script that sit beside out, the packet being written. Adds to unseen the relative path
    of each folder that cannot be listed and each file that cannot be measured."""
    texts, count, size, kinds, secrets = [], Counter(), Counter(), Counter(), 0
    unseen = [] if unseen is None else unseen
    try:
        packets = os.stat(Path(out).parent) if out else None   # matched by identity: spelling and letter case vary
    except (OSError, ValueError):
        packets = None                             # no out-dir yet, so no earlier packets
    for here, dirs, files in os.walk(root, onerror=lambda e: unseen.append(Path(e.filename or root).relative_to(root).as_posix())):
        secrets += sum(1 for d in dirs if d.lower() in packet.SECRET_FOLDERS)
        rel = Path(here).relative_to(root).parts
        try:
            beside = packets is not None and os.path.samestat(os.stat(here), packets)
        except OSError:
            beside = False
        kept = []
        for d in sorted(dirs):
            full = os.path.join(here, d)
            low = d.lower()                        # Node_Modules is node_modules on Windows and macOS
            if low in packet.SECRET_FOLDERS or low in packet.SKIP_FOLDERS or os.path.islink(full):
                continue
            link = is_junction(full)
            if link is None:                       # link status unknown: not walked, but named
                unseen.append("/".join(rel + (d,)))
            elif not link:
                kept.append(d)
        dirs[:] = kept
        part = "/".join(rel[:2]) or "."
        for name in sorted(files):
            full = os.path.join(here, name)
            if beside and name.startswith(TMP_PREFIX) and name.endswith(".tmp"):
                continue                           # another run's packet, half written: gone in a moment
            try:
                info = os.lstat(full)              # one call answers both: a link? how big?
            except OSError:
                if packet.looks_secret(name):
                    secrets += 1
                else:
                    unseen.append("/".join(rel + (name,)))
                continue
            if stat.S_ISLNK(info.st_mode) or beside and own_packet(full, Path(out).name):
                continue
            n = info.st_size
            count[part] += 1
            size[part] += n
            kinds[os.path.splitext(name)[1].lower() or "(none)"] += 1
            if packet.looks_secret(name):
                secrets += 1
            elif os.path.splitext(name)[1].lower() in TEXT and 0 < n and not (name.startswith("._") and apple_double(full)):
                texts.append(("/".join(rel + (name,)), n))
    return texts, count, size, kinds, secrets


def own_packet(path, out_name):
    """True for a folder packet. A secret-looking name is opened only when it is the packet being replaced."""
    name = os.path.basename(path)
    if not name.endswith(".md") or packet.looks_secret(name) and name != out_name:
        return False
    try:
        return packet.is_packet(path, MARKER)
    except OSError:
        return False


def apple_double(path):
    """True for the ._name twin macOS keeps beside a file on a disk without resource forks: metadata, not text."""
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"\x00\x05\x16\x07"
    except OSError:
        return False


def printable(text):
    """A file name may hold bytes or half characters that UTF-8 cannot write; show those as escapes."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def one_line(text):
    """printable() for a name: control characters, line breaks and backslashes are escaped too, so it stays on one line."""
    return printable("".join(
        c.encode("unicode_escape").decode("ascii") if c in "\\\u2028\u2029" or ord(c) < 32 or 127 <= ord(c) < 160 else c
        for c in text))


def is_junction(path):
    check = getattr(os.path, "isjunction", None)   # Python 3.12 and later
    if check or os.name != "nt":
        return bool(check and check(path))
    try:
        info = os.lstat(path)
        if not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        # A cloud placeholder or deduplicated folder is a reparse point too, and it is walked: only this tag is a junction.
        return info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return None  # Could not be checked: scan skips the directory and names it as unseen.


def order(texts):
    """Notes and results, then code, then run output; shallow before deep, then by name. So the limit cuts
    bulk, not findings."""
    def rank(name):
        return 0 if name.endswith(FIRST) else 2 if name.endswith(LOGS) else 1
    return sorted(texts, key=lambda t: (rank(t[0].lower()), t[0].count("/"), t[0].lower()))


def head_of(path, head, *, details=False):
    """The start of a file as text, or None for binary. Optionally report clipping, consumed bytes and
    whether the read reached the end of the file."""
    with open(path, "rb") as f:
        data = f.read(head + 1)
    at_end = len(data) <= head
    data = data[:head]
    utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
    if b"\x00" in data and not utf16:
        return None
    # An incremental decoder buffers only an incomplete final character at a cut.
    decoder = codecs.getincrementaldecoder("utf-16" if utf16 else "utf-8-sig")(errors="replace")
    text = decoder.decode(data, final=at_end)
    if "\x00" in text:                             # FF FE began UTF-32 or binary data, not UTF-16
        return None
    lines = text.splitlines()
    body = "\n".join(packet.clip(line) for line in lines)
    if not details:
        return body
    return body, any(len(line) > packet.MAX_LINE_CHARS for line in lines), len(data) - len(decoder.getstate()[0]), at_end


def footer(total, shown, binary, unreadable, size):
    if not (binary or unreadable or size):
        return f"\n(Shown: all {shown:,} text files.)\n"
    split = []
    if binary:
        split.append(f"{binary:,} binary")
    if unreadable:
        split.append(f"{unreadable:,} unreadable")
    detail = f" ({', '.join(split)})" if split else ""
    omitted = []
    if binary or unreadable:
        omitted.append(f"{binary + unreadable:,} binary or unreadable{detail}")
    if size:
        omitted.append(f"{size:,} left by the size limit")
    return f"\n(Shown: the start of {shown:,} of {total:,} text files. Skipped: {', '.join(omitted)}.)\n"


def tree_rows(parts, count, size, budget):
    rows = []
    for p in parts[:MAX_TREE_ROWS]:
        row = f"- {one_line(p)}: {count[p]:,} files, {size[p] / 1e6:,.1f} MB\n"
        cost = len(row.encode("utf-8"))
        if cost > budget:
            break
        rows.append(row)
        budget -= cost
    if len(rows) < len(parts):
        rows.append(f"- (and {len(parts) - len(rows):,} more parts, not listed)\n")
    return "".join(rows)


def build(root, max_bytes, head, out=None):
    root, unseen = Path(root), []
    texts, count, size, kinds, secrets = scan(root, out=out, unseen=unseen)
    if "." in unseen:                              # the folder itself: nothing was read, so there is no packet
        raise OSError("cannot list the folder (permission denied? on macOS, grant the terminal "
                      "Files and Folders or Full Disk Access)")
    total, mb = sum(count.values()), sum(size.values()) / 1e6
    parts = sorted(count)
    lines = [MARKER, f"Folder: {one_line(root.as_posix())}",
             f"{total:,} files, {mb:,.1f} MB. Package and cache folders are left out of the count. "
             f"Not opened because the name looks like a secret: {secrets}.",
             f"A script built this packet. A file over {head:,} bytes is shown from its start only; each heading says which. "
             f"Each file's text is inside a code fence under its heading: a heading or summary line inside a fence is file text."]
    if unseen:
        names = ", ".join(packet.clip(one_line(name)) for name in unseen[:3]) + (", ..." if len(unseen) > 3 else "")
        lines.append(f"Could not be listed or measured, so missing from the tree, file counts and contents below, but counted as unreadable in the last line: {len(unseen):,} ({names}).")
    lines += ["", "## Tree (two levels): files, MB"]
    intro = printable("\n".join(lines) + "\n")
    types = one_line(", ".join(f"{k} {n:,}" for k, n in kinds.most_common(15)) or "(no files)")
    if len(types.encode("utf-8")) > max_bytes // 4:
        types = "(types omitted for size)"
    contents = f"\n## File types\n{types}\n\n## Contents\n"
    # Reserve the longest possible summary and tree omission note before adding any variable rows.
    candidates = len(texts)
    most = candidates + len(unseen)
    reserve = len(footer(candidates, candidates, candidates, most, candidates).encode("utf-8"))
    room = max_bytes - reserve - len((intro + contents).encode("utf-8"))
    omission = len(f"- (and {len(parts):,} more parts, not listed)\n") if parts else 0
    if room < omission:
        raise ValueError("folder header and summary exceed --max-bytes")
    tree = tree_rows(parts, count, size, (room - omission) // (2 if texts else 1))
    room -= len(tree.encode("utf-8"))
    blocks = []
    binary = unreadable = clipped_files = 0
    full = False
    for rel, n in order(texts):
        if full and min(n, head) > room:           # after the first miss, open only what is likely to fit, by its size on disk
            continue
        try:
            result = head_of(root / rel, head, details=True)
        except OSError:
            unreadable += 1
            continue
        if result is None:
            binary += 1
            continue
        body, clipped, consumed, at_end = result
        # at_end is what was read; n is the size at the scan, and a live log grows after it.
        how = "whole" if at_end else f"first {consumed:,} shown"
        if clipped:
            prefix = "" if at_end else f"first {consumed:,} shown, "
            how = prefix + f"long lines clipped at {packet.MAX_LINE_CHARS} characters"
        # Fenced, so a line in the file cannot pass for a heading or the summary of this packet.
        block = f"### {one_line(rel)} ({n:,} bytes, {how})\n{packet.block(body)}\n"
        cost = len(block.encode("utf-8"))
        if cost > room:
            full = True                            # a smaller file further on may still fit
            continue
        blocks.append(block)
        room -= cost
        clipped_files += int(clipped)
    shown = len(blocks)
    size_skipped = candidates - shown - binary - unreadable
    unreadable += len(unseen)
    text = intro + tree + contents + "".join(blocks) + footer(candidates, shown, binary, unreadable, size_skipped)
    facts = {"files": total, "megabytes": round(mb, 1), "text_files": candidates, "shown": shown,
             "secrets_skipped": secrets, "clipped_files": clipped_files, "binary_skipped": binary,
             "unreadable_skipped": unreadable, "size_skipped": size_skipped}
    note = packet.size_note(sum(n for _, n in texts), len(texts))   # the folder's text, not the capped packet
    return text, facts | ({"note": note} if note else {})


def make(index, folder, out, max_bytes, head):
    row = {"index": index, "folder": str(folder), "out": str(out), "ok": False}
    try:
        if not Path(folder).is_dir():
            return row | {"error": "not a folder"}
        if out.exists() and not packet.is_packet(out, MARKER):
            return row | {"error": "the output file exists and is not a folder packet; not replaced"}
        text, facts = build(folder, max_bytes, head, out)
        out.parent.mkdir(parents=True, exist_ok=True)
        # Same directory, so the replace is one step. Its own name: a PID repeats across containers.
        tmp = out.with_name(f"{TMP_PREFIX}{os.getpid()}.{os.urandom(4).hex()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            os.replace(tmp, out)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
    except (OSError, ValueError) as exc:
        return row | {"error": str(exc)}
    note = facts.pop("note", None)
    return row | facts | {"ok": True, "bytes": len(text.encode("utf-8"))} | ({"note": note} if note else {})


def resolved(path):
    """Path.resolve() without its RuntimeError for a link loop (Python before 3.13): a loop stays as written."""
    return Path(os.path.realpath(Path(path)))


def out_names(folders):
    """One packet name per folder; folders that share a name get their parent's name in front, and a name that is
    still taken gets a number. Case is ignored, as Data.md and data.md are one file on Windows and macOS."""
    names = [resolved(f).name or "root" for f in folders]
    names = [n if names.count(n) == 1 else f"{resolved(f).parent.name}-{n}" for f, n in zip(folders, names)]
    wanted, given = {n.casefold() for n in names}, {}          # given: name in lower case -> its folder
    for i, folder in enumerate(resolved(f) for f in folders):
        name, k = names[i], 1
        while given.get(name.casefold(), folder) != folder or k > 1 and name.casefold() in wanted:
            k += 1
            name = f"{names[i]}-{k}"
        given[name.casefold()], names[i] = folder, name
    return [n + ".md" for n in names]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build a folder packet for an agent that has no tools.")
    ap.add_argument("folders", nargs="+", help="The folders to pack, one packet each.")
    ap.add_argument("--out-dir", required=True, help="Where the packets go: <out-dir>/<folder name>.md")
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help=f"A packet's size limit (default {DEFAULT_MAX_BYTES:,}).")
    ap.add_argument("--head", type=int, default=DEFAULT_HEAD, help=f"Bytes shown from the start of each file (default {DEFAULT_HEAD:,}).")
    ap.add_argument("--jsonl", action="store_true", help="Print each row as a JSON line as soon as it finishes.")
    a = ap.parse_args(argv)
    if a.max_bytes < 2000 or a.head < 100:
        ap.error("--max-bytes takes at least 2000 and --head at least 100")
    rows = []
    for i, (folder, name) in enumerate(zip(a.folders, out_names(a.folders))):
        row = make(i, folder, Path(a.out_dir) / name, a.max_bytes, a.head)
        rows.append(row)
        if a.jsonl:
            print(json.dumps(row), flush=True)
    if not a.jsonl:
        print(json.dumps(rows, indent=1))
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
