"""Build a context packet (PREFETCH.md) for an agent: the code and tests its brief names, with line numbers."""
import argparse
from datetime import datetime, timezone
import errno
import fnmatch
import itertools
import json
import os
from pathlib import Path
import re
import sys
import time
import unicodedata

MAX_FILE_BYTES = 1_000_000
MAX_TEST_LINES = 5
MAX_DROPPED_TESTS = 10  # test files listed by name when dropped for size; the rest are counted
MAX_LINE_CHARS = 240  # a longer line is cut, with a note
NARROWER_SPANS = (20, 15, 12)  # tried in turn when the packet is too large, before an excerpt is dropped
DEFAULT_TESTS = ("tests/**/*.py", "**/test_*.py", "**/*_test.py", "**/*.test.*", "**/*.spec.*")
MARKER = "# Context packet (built by prefetch packet.py)"
SHELL_LINE = ("Shell: write paths with forward slashes (`python C:/work/x.py`); the Bash tool halves doubled "
              "backslashes, so write such text to a file and run it.\n")
NOTE_BYTES = 60_000             # over this, the scripts' output recommends a bare-agents run
SEVERAL_AGENTS_BYTES = 300_000  # over this, more than one agent's packet: plan several agents


def has_quote(quote, text):
    """Match a normalised quote, never part of a word or a number."""
    if not quote.strip():
        return False
    left = r"(?<!\w)" if re.match(r"\w", quote[0]) else ""
    right = r"(?!\w)" if re.match(r"\w", quote[-1]) else ""
    # 12,500 is one number: neither 12 nor 500 is in it. A list such as 80,443 looks the same, so quote it whole.
    if quote[-1].isdigit():
        right += r"(?!\.\d)(?!,\d{3}(?!\d))"
    elif re.search(r"\d\.\Z", quote):
        right += r"(?!\d)"
    if quote[0].isdigit():
        left += r"(?<!\d\.)"
        if re.match(r"\d{3}(?!\d)", quote):
            left += r"(?<!\d,)"
    elif re.match(r"\.\d", quote):
        left += r"(?<!\d)"
    return re.search(left + re.escape(quote) + right, text) is not None


def size_note(nbytes, files):
    """The note a script adds when a reading is big, or None up to NOTE_BYTES. It recommends; it never refuses."""
    if nbytes <= NOTE_BYTES:
        return None
    note = (f"Note: this reading is {nbytes:,} bytes in {files:,} file{'' if files == 1 else 's'}. "
            "A chat that reads it itself carries it on every later call, so a bare-agents run is recommended: "
            "plan it, one brief for each agent.")
    if nbytes > SEVERAL_AGENTS_BYTES:
        note += " That is more than one agent's packet, so plan several agents."
    return note


def on_windows():
    return os.name == "nt"
# Keep punctuation in folder names (including Windows sandbox directories).
# Splitting at '#' could select a different file with the same trailing path.
# No file system takes a name over 255 characters. The two limits keep a long run of '#' or '{}' from taking hours.
PATH_RX = re.compile(
    r"(?<![\w@.\-/\\:])((?:[A-Za-z]:(?!\d+\b))?(?:[\w.\-\[\]+~#!{}]{0,255}[/\\]){0,128}[\w.\-\[\]+~]+)(?::(\d+))?"
)


KNOWN_EXT = frozenset("""py pyi pyw ipynb js mjs cjs ts tsx jsx vue svelte md markdown rst txt json jsonl ps1 psm1 psd1
    bat cmd sh bash zsh fish toml yml yaml ini cfg conf env sql html htm css scss less xml csv tsv go rs java kt kts
    scala c h cc cpp cxx hpp hh cs fs vb rb php swift m mm lua pl pm r dart ex exs erl hs ml clj gradle tf proto
    graphql gql lock pem key pfx token""".split())
BARE_NAMES = frozenset("""Makefile Dockerfile Containerfile Jenkinsfile Procfile Gemfile Rakefile Justfile
    .gitignore .gitattributes .editorconfig""".split())


def names_a_file(path, line):
    """Accept a familiar name, a path with an extension or an extensionless name with an explicit line.

    That keeps v1.2.3, e.g., os.path and attribute names like site_file.check_bytes out of a packet.
    """
    name = re.split(r"[/\\]", path)[-1]
    if name in BARE_NAMES:
        return True
    if looks_secret(name):
        # Listed so the reader sees it was left out. The bare words are prose far more often than a file name.
        # So is one run on from them with no dot and no folder: credentials-based, secrets_manager.
        prose = path.lower() == "deploy_key" or (path == name and "." not in name
                                                 and name.lower().startswith(("secrets", "credentials")))
        return not prose or line is not None
    if line is not None and "." not in name.lstrip(".") and any(c.isalpha() for c in name):
        return True  # tools/launch:7 or x:3, but not 12:30
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem.strip(".") or not re.fullmatch(r"[A-Za-z0-9]*[A-Za-z][A-Za-z0-9]*", ext):
        return False
    return bool(re.search(r"[/\\]", path)) or line is not None or ext.lower() in KNOWN_EXT


SECRET_NAMES = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.pfx", "*.p12", "*.jks", "*.keystore", "*.kdbx",
                "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "deploy_key", "*.ppk", "*.p8",
                "credentials*", "secrets*", "*.token", "token.json", "tokens.json", "client_secret*.json",
                "service-account*.json", ".netrc", ".npmrc", ".pypirc", ".htpasswd", ".git-credentials", ".pgpass",
                ".dockercfg", "*.tfvars", "*.tfvars.json")
SECRET_RX = re.compile("|".join(fnmatch.translate(pattern) for pattern in SECRET_NAMES))
SECRET_FOLDERS = frozenset(("credentials", "secrets", ".secrets", ".ssh", ".aws", ".gnupg", ".kube"))
SECRET_REASON = "looks like a secret; not opened"
SKIP_FOLDERS = frozenset((".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".nox",
                          ".mypy_cache", ".pytest_cache", ".ruff_cache"))


def folded(name):
    """A name as a volume that ignores case would compare it. lower() leaves a long s (U+017F) and a fullwidth
    letter as they are, and such a volume opens .ssh or id_rsa under those spellings too."""
    return unicodedata.normalize("NFKC", name).casefold()


def looks_secret(name):
    return SECRET_RX.match(folded(name)) is not None


def secret_path(parts):
    """True when the file name looks like a secret or any folder on the way is a secret folder."""
    parts = [p for p in parts if p not in ("", ".")]
    # macOS can open a file's fork as <file>/..namedfork/data, so the name before ..namedfork is a file name too.
    names = parts[-1:] + [p for p, after in zip(parts, parts[1:]) if folded(after) == "..namedfork"]
    return any(looks_secret(p) for p in names) or any(folded(p) in SECRET_FOLDERS for p in parts[:-1])


LINK_RX = re.compile(r"\]*(?<=\])(?:\(|:[ \t]+)<?")  # between a Markdown link's label and its target


def unwrap(path):
    """path without brackets put around it, as in [app.py] or [[app.py]]; a name such as [id].tsx keeps its own."""
    for _ in range(4):  # a limit, so a long run of brackets stays cheap
        extra = path.count("[") - path.count("]")
        first, last = path.startswith("[") and extra >= 0, path.endswith("]") and extra <= 0
        if "][" in path or not (first and last if extra == 0 else first or last):
            break
        path = path[first:len(path) - last]
    return path


def mentions(text):
    """(as written, path, line or None) for each file-like token in the brief, in order of mention."""
    found = []
    # A combining mark is not \w, so a decomposed name (e + U+0301, as ls and Finder give) is scanned with each
    # mark as '_'. The lengths match, so the path is still taken from the brief exactly as written.
    scan = "".join("_" if unicodedata.combining(c) else c for c in text)
    label_lines = {}  # where a link's target starts -> the line its label gives
    for m in PATH_RX.finditer(scan):
        path = unwrap(text[m.start(1):m.end(1)].rstrip(".")).rstrip(".")
        line = int(m.group(2)) if m.group(2) else label_lines.get(m.start())
        if names_a_file(path, line):
            link = LINK_RX.match(scan, m.end())
            target = link and PATH_RX.match(scan, link.end())
            if target:
                goal = text[target.start(1):target.end(1)].rstrip(".")
                same, label = (re.sub(r"\A(?:\./)+", "", s.replace("\\", "/")) for s in (goal, path))
                if same.rpartition("/")[2] == label.rpartition("/")[2]:
                    label_lines[target.start()] = line    # the target gets the label's line, unless it gives its own
                    inside = not re.match(r"/|[A-Za-z]:", same) and ".." not in same.split("/")
                    # The label itself is dropped only when the target says the same and can be read from the root. One with
                    # its own folder or another line is kept: an absolute target, or a ../ that leaves the root, is not read.
                    if inside and (label in (same, same.rpartition("/")[2])) and (line is None or not target.group(2) or int(target.group(2)) == line):
                        continue
            found.append((f"{path}:{line}" if line is not None else path, path, line))  # app.py:0 names a line too
    return found


def locate(root, path):
    """(path relative to root, None) for a file under the resolved root, or (None, reason)."""
    norm = path.replace("\\", "/")
    if norm.startswith("/") or re.match(r"[A-Za-z]:", norm):
        return None, "absolute path; only paths under the root are read"
    if secret_path(norm.split("/")):
        return None, SECRET_REASON
    try:
        target = (root / norm).resolve()
    except RuntimeError:  # a link that leads back to itself, before Python 3.13
        return None, "not found"
    if not target.is_relative_to(root):
        return None, "outside the root"
    rel = target.relative_to(root)
    if secret_path(rel.parts):  # a link with an innocent name can point at a secret
        return None, SECRET_REASON
    try:
        if not target.is_file():
            return None, "not found"
        size = target.stat().st_size
    except OSError as exc:
        if exc.errno != errno.ENAMETOOLONG:  # a folder that may be listed but not entered, say
            return None, f"cannot be read ({exc.strerror or exc})"
        return None, "not found"  # a name longer than the file system takes, before Python 3.14
    if size > MAX_FILE_BYTES:
        return None, f"too large ({size} bytes; the limit is {MAX_FILE_BYTES})"
    return rel.as_posix(), None


def as_listed(root, rel):
    """rel spelled as its folders list it. A volume that ignores case or Unicode form opens a file under the
    brief's spelling too, and resolve() keeps that spelling on POSIX."""
    def fold(name):
        return unicodedata.normalize("NFC", name).casefold()

    here, parts = root, []
    for part in rel.split("/"):
        try:
            names = os.listdir(here)
        except OSError:
            return rel
        if part not in names:
            same = [n for n in names if fold(n) == fold(part)]
            if len(same) != 1:
                return rel
            part = same[0]
        parts.append(part)
        here = here / part
    return "/".join(parts)


def walk(root):
    """Every file under root as a sorted relative POSIX path, without following links into folders and
    without entering secret folders or tool caches."""
    found = []
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if folded(d) not in SECRET_FOLDERS and d not in SKIP_FOLDERS)
        base = Path(folder).relative_to(root)
        found.extend((base / name).as_posix() for name in names)
    return sorted(found)


def glob_rx(pattern):
    """A glob over relative POSIX paths: ** spans folders (and **/ may match none), * and ? stay inside one."""
    pattern, out, i = pattern.replace("\\", "/").removeprefix("./"), [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        else:
            out.append({"*": "[^/]*", "?": "[^/]"}.get(pattern[i]) or re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matching(tree, globs):
    patterns = [glob_rx(g) for g in globs]
    return [rel for rel in tree if any(p.match(rel) for p in patterns)]


def file_stamp(st):
    return st.st_mtime_ns, st.st_size, st.st_ino


class Batch:
    """One listing for consecutive briefs in a stable root. Never reused across commands."""
    def __init__(self):
        self.root = None
        self.tests = {}
        self.invalid = set()  # test files whose last reading had bytes that are not valid UTF-8
        self.places = {}  # listed path -> (stamp, what locate gave)
        self.matched = {}  # globs -> the listed paths they match
        self.room = 16_000_000

    def tree_for(self, root):
        if root != self.root:
            self.tree = walk(root)
            self.root = root
            self.tests.clear()
            self.invalid.clear()
            self.places.clear()
            self.matched.clear()
            self.room = 16_000_000
        return self.tree

    def refresh(self):
        """List the same root again, for this brief's tests and for later briefs."""
        self.tree = walk(self.root)
        self.matched.clear()
        return self.tree

    def test_paths(self, globs):
        key = tuple(globs)
        if key not in self.matched:
            self.matched[key] = matching(self.tree, globs)
        return self.matched[key]

    def locate_test(self, rel):
        """(path or None, stat), located again only when the file at that place has changed."""
        try:
            st = (self.root / rel).stat()
        except OSError:
            return locate(self.root, rel)[0], None
        seen = self.places.get(rel)
        if not seen or seen[0] != file_stamp(st):
            seen = self.places[rel] = (file_stamp(st), locate(self.root, rel)[0])
        return seen[1], st

    def read_test(self, path, st=None):
        st = st or path.stat()
        stamp = file_stamp(st)
        cached = self.tests.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        body, _, bad = read_lines(path)
        (self.invalid.add if bad else self.invalid.discard)(path)
        if body is not None and st.st_size <= self.room:
            self.tests[path] = (stamp, body)
            self.room -= st.st_size
        return body


def test_mentions(root, tree, globs, wanted, batch=None, invalid=None):
    """[(test path, [(line number, text)])] for test files that mention a named file's stem: sorted, 5 lines each.
    invalid, a list, gets the path of each one with a shown line whose bytes were not valid UTF-8."""
    stems = sorted({Path(rel).stem for rel in wanted})
    if not stems:
        return []
    word = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(s) for s in stems) + r")(?!\w)")
    found = []
    for rel in batch.test_paths(globs) if batch else matching(tree, globs):
        if rel in wanted:
            continue
        listed = rel
        rel, st = batch.locate_test(rel) if batch else (locate(root, rel)[0], None)
        if rel is not None and rel != listed:  # a link: its target is spelled as the link has it, wanted as listed
            rel = as_listed(root, rel)
        # A link resolves to its target: a file the brief names, or a test already taken, is not shown again.
        if rel is None or rel in wanted or any(rel == seen for seen, _ in found):
            continue
        try:
            if batch:
                body = batch.read_test(root / rel, st)
                bad = root / rel in batch.invalid
            else:
                body, _, bad = read_lines(root / rel)
        except OSError:  # a test file that cannot be read (left root-owned by a sudo run, say) is skipped like a binary one
            continue
        if body is None:
            continue
        whole = "\n".join(body)
        if not any(s in whole for s in stems):  # a plain search rules out most files; the pattern is far slower
            continue
        matching_lines = ((n, text) for n, text in enumerate(body, 1) if word.search(text))
        hits = list(itertools.islice(matching_lines, MAX_TEST_LINES))
        if hits:
            found.append((rel, hits))
            # Only when a shown line was altered: bytes replaced elsewhere in the file change nothing in the packet.
            if bad and invalid is not None and any("\ufffd" in text[:MAX_LINE_CHARS] for _, text in hits):
                invalid.append(rel)
    return found


def read_lines(p):
    """(lines, None, invalid UTF-8?) for a text file, or (None, reason, False) for a binary one."""
    data = p.read_bytes()
    if b"\0" in data[:8192]:
        return None, "binary file", False
    try:
        text, bad = data.decode("utf-8"), False
    except UnicodeDecodeError:
        text, bad = data.decode("utf-8", errors="replace"), True
    return text_lines(text.removeprefix("\ufeff")), None, bad


def text_lines(text):
    """A file's lines as git and editors number them: split at LF only, with each trailing CR dropped.
    str.splitlines() also splits at form feeds, \\x1c to \\x1e, \\x85, U+2028 and U+2029, so its numbers drift."""
    out = text.split("\n")
    if out and out[-1] == "":
        out.pop()
    return [line.rstrip("\r") for line in out]


def merge(ranges):
    """Sorted ranges, with overlapping or touching ones joined."""
    out = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def ranges_for(asked, length, span):
    ranges = []
    for line in asked:
        if line is None:
            ranges.append((1, min(length, 2 * span)))
        else:
            ranges.append((max(1, line - span), min(length, line + span)))
    return merge(ranges)


def decode(data):
    """(text, invalid?) from UTF-8 (with or without BOM) or UTF-16 with a BOM."""
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        return data.decode(encoding), False
    except UnicodeDecodeError:
        return data.decode(encoding, errors="replace"), True


def build(root, brief, commands, span, globs, max_bytes, clock, batch=None):
    if not brief.is_file():
        raise ValueError(f"brief not found: {brief}")
    if not root.is_dir():
        raise ValueError(f"root folder not found: {root}")
    text, bad_brief = decode(brief.read_bytes())
    if not text.strip():
        raise ValueError(f"the brief is empty: {brief}")
    named = mentions(text)
    if not named:
        raise ValueError("the brief names no file (write each as path or path:line)")
    root = root.resolve()
    listed_before = bool(batch) and batch.root == root
    tree = batch.tree_for(root) if batch else walk(root)
    found = gather(root, tree, named, refresh=listed_before, batch=batch)
    if not found.wanted:
        if not (found.missing or found.skipped):  # only prose labels such as Step:2, which gather leaves out
            raise ValueError("the brief names no file (write each as path or path:line)")
        why = "; ".join(f"`{w}`: {r}" for w, r in {**found.missing, **found.skipped}.items())
        raise ValueError(f"none of the files the brief names could be read under the root ({why})")
    narrower = [s for s in NARROWER_SPANS if s < span]
    excerpts = excerpts_for(found, span)
    bad_tests = []
    tests = [(rel, f"`{inline(rel)}` (test mentions)", [(f"`{inline(rel)}`", hits)])
             for rel, hits in test_mentions(root, tree, globs, found.wanted, batch, invalid=bad_tests)]
    when = clock().astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    dropped, dropped_tests = [], 0  # labels, in the order they were dropped: tests, then excerpts
    rows = []  # the same for the row, where a test keeps its real name: JSON escapes it, the packet cannot

    def drop(group, test):
        rel, label, shown = group.pop()
        dropped.append(label)
        rows.append(f"{rel} (test mentions)" if test else label.replace("`", ""))
        return shown
    while True:
        text = render(brief.name, when, commands, excerpts, tests, found.missing, found.skipped,
                      short_list(dropped, dropped_tests), max_bytes)
        size = len(text.encode("utf-8", errors="replace"))  # a file name may hold a lone surrogate
        if size <= max_bytes:
            break
        if not (tests or excerpts):
            raise ValueError(f"--max-bytes {max_bytes} is too small even for the packet's header and notes "
                             f"({size} bytes).")
        if not tests and narrower:  # narrower windows on every named place before any of them is dropped
            excerpts = excerpts_for(found, span, narrower.pop(0))
            continue
        while len(tests) > 1 and size > max_bytes:  # at least this much is over, so drop it all before the next render
            shown = drop(tests, True)
            size -= sum(len(excerpt_block(head, hits).encode("utf-8", errors="replace")) + 1 for head, hits in shown)
            dropped_tests += 1
        while not tests and len(excerpts) > 1 and size > max_bytes:  # the same for excerpts, last one first
            shown = drop(excerpts, False)
            size -= sum(len(excerpt_block(head, hits).encode("utf-8", errors="replace")) + 1 for head, hits in shown)
        if size > max_bytes:  # the lowest priority goes first: tests, then the last excerpt
            dropped_tests += bool(tests)
            drop(tests or excerpts, bool(tests))
    bad = (["the brief"] if bad_brief else []) + [rel for rel in found.wanted if found.loaded[rel][2]]
    bad += [inline(rel) for rel, _, _ in tests if rel in bad_tests]  # a test dropped for size shows no altered line
    warning = ("Bytes that are not valid UTF-8 were replaced in: " + ", ".join(bad)) if bad else ""
    if not excerpts:
        warning = f"No source excerpt fits within --max-bytes {max_bytes}. Increase the limit or narrow the brief. {warning}".strip()
    named_bytes = sum((root / rel).stat().st_size for rel in found.wanted)
    return (text, list(dict.fromkeys(rel for rel, _, _ in excerpts)), [rel for rel, _, _ in tests],
            rows, warning, (named_bytes, len(found.wanted)))


def inline(rel):
    """A listed path for inline code in a heading or a note. A test file's name is not the brief's: a backtick or
    a line break in one would close the code and read as the packet's own text, so each becomes '?'."""
    return "".join("?" if c == "`" or unicodedata.category(c) in ("Cc", "Zl", "Zp") else c for c in rel)


def short_list(dropped, tests):
    """The dropped labels a packet lists. The first ``tests`` of them are test files: past a few they become a count,
    so that notes on tests never push out the code the brief names. The row still lists every one."""
    if tests <= MAX_DROPPED_TESTS:
        return dropped
    more = tests - MAX_DROPPED_TESTS
    return [*dropped[:MAX_DROPPED_TESTS], f"{more} more test file{'' if more == 1 else 's'}", *dropped[tests:]]


class Found:
    """What the brief's mentions resolved to, each in order of first mention."""

    def __init__(self):
        self.wanted = {}  # rel path -> lines asked for (None for no line)
        self.loaded = {}  # rel path -> (lines, reason, invalid UTF-8?)
        self.by_name = {}  # rel path -> (target line, original mention) for each fallback
        self.direct = set()  # rel paths the brief names in a way that resolves as written
        self.missing = {}  # as written -> what the search by name found
        self.skipped = {}  # as written -> why it is left out


def same_name(tree, name, exact):
    """The listed paths with that file name. When none is spelled exactly so, and unless exact is set,
    those whose name differs only in letter case or Unicode form."""
    hits = [p for p in tree if p.rpartition("/")[2] == name]
    if hits or exact:
        return hits

    def key(text):  # lower(), not casefold(), which also makes a sharp s equal to ss
        return unicodedata.normalize("NFC", text).lower()

    wanted = key(name)
    return [p for p in tree if key(p.rpartition("/")[2]) == wanted]


def gather(root, tree, named, refresh=False, batch=None):
    found = Found()
    for written, path, line in named:
        rel, reason = locate(root, path)
        fallback = reason == "not found"
        if fallback:
            name = re.split(r"[/\\]", path)[-1]
            # Bare prose labels such as Step:2 are not missing source files, and not worth a fresh listing.
            label = path == name and "." not in name and name not in BARE_NAMES
            hits = same_name(tree, name, exact=label)
            if refresh and (hits or not label):
                tree, refresh = (batch.refresh() if batch else walk(root)), False
                hits = same_name(tree, name, exact=label)
            if not hits and label:
                continue
            if len(hits) != 1:
                found.missing.setdefault(written, f"{len(hits)} files have that name: "
                                         + ", ".join(f"`{inline(h)}`" for h in hits)
                                         if hits else "no file has that name under the root")
                continue
            rel, reason = locate(root, hits[0])
        elif rel is not None:
            rel = as_listed(root, rel)
            found.direct.add(rel)
        if rel is not None:
            if rel not in found.loaded:
                try:
                    found.loaded[rel] = read_lines(root / rel)
                except OSError as exc:  # listed as left out, like a binary file
                    found.loaded[rel] = None, f"cannot be read ({exc.strerror or exc})", False
            reason = found.loaded[rel][1]
        if reason:
            found.skipped.setdefault(written, reason)
            continue
        length = len(found.loaded[rel][0])
        if line is not None and line > length > 0:
            found.skipped.setdefault(written, f"line {line} is past the end of the file ({length} lines)")
            line = None
        found.wanted.setdefault(rel, []).append(line)
        if fallback:
            found.by_name.setdefault(rel, []).append((line, written))
    return found


def by_name_note(found, rel, lo=None, hi=None):
    """Label stale paths on the ranges they requested, even when the correct path is also in the brief."""
    labels = {}
    for line, written in found.by_name.get(rel, ()):
        if rel in found.direct and "/" not in written and "\\" not in written:
            continue  # An unqualified name can be shorthand for the full path.
        if lo is None or lo <= (line or 1) <= hi:
            labels[written] = None
    if not labels:
        return ""
    return " (found by name; the brief says " + ", ".join(f"`{w}`" for w in labels) + ")"


def excerpts_for(found, span, narrow=None):
    """[(rel path, label, [(heading, [(line number, text)])])], most important first.

    Each excerpt is one range as asked (within span of the named lines) and is dropped whole under its label.
    With narrow, it shows only the lines within narrow of each named line in that range.
    """
    excerpts = []
    for rel, asked in found.wanted.items():
        body = found.loaded[rel][0]
        if not body:
            label = f"`{inline(rel)}` is empty" + by_name_note(found, rel)
            excerpts.append((rel, label, [(label, [])]))
            continue

        def heading(a, b):
            return f"`{inline(rel)}` lines {a}-{b} of {len(body)}" + by_name_note(found, rel, a, b)

        for lo, hi in ranges_for(asked, len(body), span):
            inside = (n for n in asked if lo <= (n or 1) <= hi)
            parts = [(lo, hi)] if narrow is None else ranges_for(inside, len(body), narrow)
            excerpts.append((rel, heading(lo, hi),
                             [(heading(a, b),
                               [(i, body[i - 1]) for i in range(a, b + 1)]) for a, b in parts]))
    return excerpts


def fence(text):
    """A code fence longer than any run of backticks in the text, so the text cannot close it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def block(text):
    f = fence(text)
    return f"{f}\n{text}\n{f}\n"


def clip(text):
    """A line cut to MAX_LINE_CHARS, with a note of how much was left out, so one minified line cannot fill a packet."""
    if len(text) <= MAX_LINE_CHARS:
        return text
    return f"{text[:MAX_LINE_CHARS]} [... {len(text) - MAX_LINE_CHARS} more characters]"


def numbered(hits):
    return "\n".join(f"{n:5}  {clip(text)}" for n, text in hits)


def excerpt_block(head, hits):
    if any(len(line) > MAX_LINE_CHARS for _, line in hits):
        head += f" (long lines clipped at {MAX_LINE_CHARS} characters)"
    return f"### {head}\n" + (block(numbered(hits)) if hits else "")


def render(brief_name, when, commands, excerpts, tests, missing, skipped, dropped, max_bytes):
    parts = [f"{MARKER}\n"
             f"This file was built by a script from `{brief_name}`: the code and tests that brief names, "
             "with line numbers.\n"
             f"A copy made at {when}; the files themselves are the truth. Open a file only for what this lacks.\n"
             + (SHELL_LINE if on_windows() else "")]
    if commands:
        parts.append("## How to run\n" + block("\n".join(commands)))
    if excerpts:
        parts.append("## The code the brief names\n")
        parts.extend(excerpt_block(head, hits) for _, _, shown in excerpts for head, hits in shown)
    if tests:
        parts.append("## Tests that already touch it\n")
        parts.extend(excerpt_block(head, hits) for _, _, shown in tests for head, hits in shown)
    if missing:
        parts.append("## Not found\n" + "".join(f"- `{w}`: {r}\n" for w, r in missing.items()))
    if skipped or dropped:
        parts.append("## Not included\n" + "".join(f"- `{w}`: {r}\n" for w, r in skipped.items())
                     + "".join(f"- {d}: dropped for size (--max-bytes {max_bytes})\n" for d in dropped))
    return "\n".join(parts)


def is_packet(path, marker=MARKER):
    """True when the file's first line is the marker line (this script's, or the one a sibling script passes)."""
    with open(path, "rb") as f:
        first = f.readline(len(marker) * 4)
    return first.rstrip(b"\r\n") == marker.encode("utf-8")


def write_packet(out, data):
    """Put the complete packet in place in one step, so an interrupted write leaves the old one.

    The exception is when that step is refused: the old packet is then rewritten in place, so a reader can see a
    part of the new one, and an interrupted write can leave the file empty or cut short. make_packet accepts an
    empty file, so a later run can replace it.
    """
    out = Path(os.path.realpath(out))  # a link keeps pointing at its target
    if not on_windows() and out.exists() and not out.stat().st_mode & 0o222:
        # root ignores mode bits, so the open below would not refuse a read-only packet
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(out))
    # The PID alone is not unique: containers that share a folder have separate PID namespaces.
    tmp = out.with_name(f".prefetch-{os.getpid()}-{os.urandom(8).hex()}.tmp")
    try:
        tmp.write_bytes(data)
        if out.exists():
            open(out, "r+b").close()  # a read-only packet is still refused
            if not on_windows():
                tmp.chmod(out.stat().st_mode)
        for wait in (0.05, 0.1, 0.2, None):  # on Windows another run or a reader holds the old packet for a moment
            try:
                os.replace(tmp, out)
                break
            except PermissionError:
                if wait is None or not on_windows():
                    raise
                time.sleep(wait)
    except PermissionError:  # the folder takes no new file, or on Windows a reader still holds the old packet open
        # Two runs that write one packet in place can leave the shorter one followed by the other's tail. Whichever
        # run reads that writes again, so the file is left whole; an earlier run's ok then means a replaced packet.
        for _ in range(3):
            out.write_bytes(data)
            if out.read_bytes() == data:
                break
        else:
            raise OSError(f"{out} was written by another run at the same time and is mixed; run again") from None
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def out_path(item):
    return Path(item["out"]) if item.get("out") else Path(item["brief"]).parent / "PREFETCH.md"


def check_outputs(items):
    """Refuse a list in which two briefs write one packet: the second would replace the first and both rows would say ok."""
    seen = {}
    for item in items:
        out = out_path(item)
        key = os.path.normcase(os.path.realpath(out))
        if sys.platform == "darwin":                     # its volumes ignore case and Unicode form, and normcase does nothing there
            key = unicodedata.normalize("NFC", key).casefold()
        if key in seen:
            raise ValueError(f"{seen[key]} and {item['brief']} would both write {out}: give each its own out")
        seen[key] = item["brief"]


def file_id(path):
    """(device, file number) of an existing file, or None where the volume gives no file number."""
    st = os.stat(path)
    return (st.st_dev, st.st_ino) if st.st_ino else None


def make_packet(index, item, clock, batch=None, written=None):
    """Build and write one packet; every failure becomes a row with ok false and a plain error.
    written, a dict, maps each packet this command has written to its brief, by file and not by spelling."""
    brief = Path(item["brief"])
    out = out_path(item)
    row = {"index": index, "brief": str(brief), "out": str(out), "ok": False, "bytes": 0, "files": [], "tests": [],
           "dropped": [], "error": ""}
    try:
        if out.exists() and brief.exists() and out.samefile(brief):
            raise ValueError(f"refusing to replace {out}: it is the brief itself; give another --out")
        # check_outputs compares spellings, and on Linux a folder can ignore case (WSL /mnt/c, CIFS, ext4 casefold)
        # where normcase does nothing. Such a file exists only once the first packet is written, so look now.
        if written and out.exists() and file_id(out) in written:
            raise ValueError(f"{written[file_id(out)]} and {brief} would both write {out}: give each its own out")
        # An interrupted write_packet can leave an empty file, and replacing one loses nothing.
        if out.exists() and not (out.is_file() and (out.stat().st_size == 0 or is_packet(out))):
            raise ValueError(f"refusing to replace {out}: it is not a packet this script wrote")
        text, files, tests, dropped, warning, named = build(Path(item["root"]), brief, item["commands"], item["span"],
                                                     item["tests"], item["max_bytes"], clock, batch)
        data = text.encode("utf-8", errors="replace")
        write_packet(out, data)
        if written is not None and file_id(out):
            written[file_id(out)] = str(brief)
    except (OSError, ValueError) as exc:
        row["error"] = str(exc)
        return row
    row.update(ok=True, bytes=len(data), files=files, tests=tests, dropped=dropped)
    if warning:
        row["warning"] = warning
    note = size_note(*named)
    if note:
        row["note"] = note
    return row


ITEM_TYPES = {"root": str, "brief": str, "out": str, "commands": list, "span": int, "max_bytes": int, "tests": list}


def read_list_file(path):
    """UTF-8 (with or without BOM) or UTF-16 with a BOM, as PowerShell 5's > writes."""
    text, bad = decode(path.read_bytes())
    if bad:
        raise ValueError(f"Cannot decode list file {path}. Save it as UTF-8, or as UTF-16 with a BOM.")
    return text


def list_items(text, defaults):
    """One JSON object a line; the command-line options fill in what a line leaves out."""
    items = []
    for number, line in enumerate(text_lines(text), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, RecursionError) as exc:  # nesting too deep for the parser is a RecursionError
            raise ValueError(f"list file line {number} is not JSON: {exc}") from None
        if not isinstance(item, dict):
            raise ValueError(f"list file line {number} is not a JSON object.")
        for key, value in item.items():
            kind = ITEM_TYPES.get(key)
            if kind is None:
                raise ValueError(f"list file line {number}: unknown key {key!r}; use " + ", ".join(ITEM_TYPES) + ".")
            if (not isinstance(value, kind) or isinstance(value, bool)
                    or (kind is list and not all(isinstance(v, str) for v in value))):
                raise ValueError(f"list file line {number}: {key} must be "
                                 + {str: "a string", int: "a whole number", list: "a list of strings"}[kind] + ".")
        for key in ("root", "brief"):
            if not item.get(key):
                raise ValueError(f"list file line {number} needs {key!r}.")
        for key in ("span", "max_bytes"):
            if key in item and item[key] < 1:
                raise ValueError(f"list file line {number}: {key} must be 1 or greater.")
        items.append({**defaults, **item})
    return items


def check_item(item):
    if item["span"] < 1:
        raise ValueError("span must be 1 or greater.")
    if item["max_bytes"] < 1:
        raise ValueError("max_bytes must be 1 or greater.")
    return item


def main(argv=None, clock=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", help="The folder the brief's paths belong to. Nothing outside it is read.")
    parser.add_argument("--brief", help="A text or Markdown file that names files as path or path:line.")
    parser.add_argument("--out", help="Where to write the packet (default PREFETCH.md beside the brief).")
    parser.add_argument("--command", action="append", default=[], dest="commands", metavar="CMD",
                        help="A command for the packet's 'How to run' section, verbatim. Repeat for more.")
    parser.add_argument("--span", type=int, default=30, help="Lines shown either side of a named line (default 30).")
    parser.add_argument("--max-bytes", type=int, default=24000, help="The packet's size limit (default 24000).")
    parser.add_argument("--tests", action="append", metavar="GLOB",
                        help="Where tests live, relative to the root. Repeat for more. Default: "
                             + ", ".join(DEFAULT_TESTS) + ".")
    parser.add_argument("--list-file", type=Path,
                        help="One JSON object a line: root and brief, and optionally out, commands, span, max_bytes, "
                             "tests. --command, --span, --max-bytes and --tests fill in what a line leaves out; "
                             "--root, --brief and --out cannot be combined with --list-file.")
    parser.add_argument("--jsonl", action="store_true",
                        help="Print each row as a JSON line (with 'index') as soon as it finishes.")
    args = parser.parse_intermixed_args(argv)
    defaults = {"out": args.out, "commands": args.commands, "span": args.span, "max_bytes": args.max_bytes,
                "tests": args.tests or list(DEFAULT_TESTS)}
    try:
        if args.list_file:
            if args.root or args.brief or args.out:
                raise ValueError("--list-file cannot be combined with --root, --brief or --out: "
                                 "put each item on its own line.")
            items = list_items(read_list_file(args.list_file), {**defaults, "out": ""})
        elif args.root and args.brief:
            items = [{"root": args.root, "brief": args.brief, **defaults}]
        elif args.root or args.brief:
            raise ValueError("--root and --brief go together.")
        else:
            items = []
        items = [check_item(item) for item in items]
        check_outputs(items)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not items:
        parser.error("Give --root and --brief, or a --list-file with at least one item.")
    clock = clock or (lambda: datetime.now(timezone.utc))
    rows = []
    batch = Batch() if len(items) > 1 else None
    written = {}
    for i, item in enumerate(items):
        rows.append(make_packet(i, item, clock, batch, written))
        if args.jsonl:
            print(json.dumps(rows[-1]), flush=True)
    if not args.jsonl:
        print(json.dumps(rows))
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
