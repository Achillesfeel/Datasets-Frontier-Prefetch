"""What surrounds the code a brief names: who uses it, what it calls, its tests, the docs that mention it, its recent
history and how changes are written up. packet.py --for calls it; it is not run by itself.

A job's later steps can be seen coming: fix, test, try to break, check the history, correct the docs, write it up.
Each step that has to go and look costs a turn, so all of it is fetched here, once, before the work starts.
Everything is found by name in the text of the project. It is evidence of where to look, not a proof of who calls what.
"""
import ast
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import packet  # noqa: E402

CODE = frozenset(""".py .pyi .pyw .js .cjs .mjs .jsx .ts .tsx .vue .svelte .ps1 .psm1 .sh .bash .go .rs .java .kt .scala .c .h
    .cc .cpp .cxx .hpp .cs .fs .vb .rb .php .swift .m .lua .pl .r .dart .ex .exs .erl .hs .ml .clj .sql""".split())
DOCS = frozenset((".md", ".markdown", ".rst", ".txt", ".adoc"))
ROOM = 200_000_000                        # most bytes read from one project
WINDOWS = (14, 60, 365, None)             # days of history, tried in turn until the named code itself was touched
TEST_FOLDERS = frozenset(("tests", "test", "__tests__", "spec", "specs"))
LOADS = re.compile(r"(?:^|[^\w$])(?:from|import|require|use|using|include|source|load)(?:[^\w$]|$)")
TWIN_FILES = 8                            # a line in more files than this is an idiom, not a copy
TWIN_CHARS = 20                           # a shorter line is alike by chance
TOGETHER = 30                             # a commit that changes more files than this says nothing about which belong together
LONG = 150                                # a longer function is shown around the named line, not whole
GIT_SECONDS = 30
KEYWORDS = frozenset("if for while switch catch return else do try with match case when until elif except assert not and or in is new "
                     "throw typeof sizeof await yield lambda print len str int float bool list dict set tuple range open super isinstance "
                     "sorted min max sum any all zip map filter enumerate getattr setattr hasattr repr type".split())
WORDS_BEFORE = r"(?:(?:export|default|public|private|protected|internal|static|async|pub(?:\([a-z]+\))?|final|abstract|override|unsafe|const)\s+)*"
DEFINES = re.compile(
    r"^(?P<indent>[ \t]*)(?:"
    + WORDS_BEFORE + r"(?:def|class|function\*?|func|fn|sub|interface|struct|trait|enum|module|type)\s+(?:\([^)]*\)\s*)?(?P<a>[A-Za-z_$][\w$-]*[\w$]|[A-Za-z_$])"
    r"|" + WORDS_BEFORE + r"(?:const|let|var)\s+(?P<b>[A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[\w$]+\s*=>)"
    r"|(?P<c>[A-Z][A-Z0-9_]{2,})\s*(?::[^=]+)?=(?!=)"
    r"|(?:[\w<>\[\]*&:,$]+\s+)*(?P<d>[A-Za-z_$][\w$]*)\s*\([^;{}]*\)\s*(?:const\s*|throws\s[\w., ]+)?\{\s*$)")
SETTING = re.compile(r"(?<![\w$.])(?:([A-Za-z_]\w*)\.)?([A-Z][A-Z0-9_]{2,})(?![\w$(])")
CALL = re.compile(r"(?:(?<![\w$])([A-Za-z_$][\w$]*)\.|(\.))?(?<![\w$])([A-Za-z_$][\w$]*)\s*\(")   # its owner, if any, then its name
NAMED = re.compile(r"`([A-Za-z_$][\w$.]*)(?:\(\))?`|(?<![\w$./\\])([A-Za-z_$][\w$]*)\(\)|(?<![\w$./\\-])([A-Za-z]\w*_\w+|[a-z]+[A-Z]\w*)(?![\w$./\\-])")


def defined(line):
    """(name, indent) when a line starts a definition, else None."""
    if len(line) > 1000:
        return None
    m = DEFINES.match(line)
    name = m and (m["a"] or m["b"] or m["c"] or m["d"])
    return (name, len(m["indent"].expandtabs(4))) if name and name not in KEYWORDS else None


def has(name):
    """A pattern for the whole name, never part of another."""
    return re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")


class Project:
    """The files of one root, each read once. `known` are the files packet.py has read already."""

    def __init__(self, root, tree, globs, known=None):
        self.root, self.tree, self.room, self.cut = root, tree, ROOM, False
        plain = [p for p in tree if not packet.secret_path(p.split("/"))]
        self.tests = set(packet.matching(plain, globs)) | {p for p in plain if TEST_FOLDERS & set(p.split("/")[:-1]) and Path(p).suffix.lower() in CODE}
        self.code = [p for p in plain if Path(p).suffix.lower() in CODE and p not in self.tests]
        self.docs = [p for p in plain if Path(p).suffix.lower() in DOCS and p not in self.tests]
        self.kept = {rel: body for rel, (body, _, _) in (known or {}).items()}
        self.starts = {}                                       # rel -> [(line number, name, indent)]
        self._index = None

    def lines(self, rel):
        """A file's lines, or None for one that is binary, too large, a link out of the root or not readable. One made
        by this script is None too: an earlier packet is not a source."""
        if rel not in self.kept:
            self.kept[rel] = None
            path, reason = packet.locate(self.root, rel)
            if path is not None and not reason:
                try:
                    size = (self.root / rel).stat().st_size
                    if size > self.room:
                        self.cut = True
                    else:
                        self.room -= size
                        body = packet.read_lines(self.root / rel)[0]
                        self.kept[rel] = None if body and body[0].startswith(packet.MARKER) else body
                except OSError:
                    pass
        return self.kept[rel]

    def definitions(self, rel):
        if rel not in self.starts:
            body = self.lines(rel) or []
            self.starts[rel] = [(n, *found) for n, line in enumerate(body, 1) if (found := defined(line))]
        return self.starts[rel]

    @property
    def index(self):
        """name -> [(rel, line)] over the project's code, without its tests."""
        if self._index is None:
            self._index = {}
            for rel in self.code:
                for n, name, _ in self.definitions(rel):
                    self._index.setdefault(name, []).append((rel, n))
        return self._index

    def extent(self, rel, start):
        """The last line of the definition that starts at that line: from Python's own parser, else by indentation."""
        body = self.lines(rel)
        if rel.endswith((".py", ".pyi", ".pyw")):
            for node in self.parsed(rel):
                if node.lineno == start:
                    return node.end_lineno
        indent = len(body[start - 1]) - len(body[start - 1].lstrip())
        end = start
        for n in range(start + 1, len(body) + 1):
            line = body[n - 1]
            if not line.strip():
                continue
            if len(line) - len(line.lstrip()) <= indent:
                closing = line.lstrip()[0] in ")]}" or line.strip() == "end"
                if closing:
                    end = n
                if not closing or not re.search(r"[:{]\s*$", line):   # ") {" ends a long signature, not the body
                    break
            else:
                end = n
        return end

    def parsed(self, rel):
        key = rel, "ast"
        if key not in self.starts:
            try:
                nodes = ast.walk(ast.parse("\n".join(self.lines(rel))))
                self.starts[key] = [n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                self.starts[key] = []
        return self.starts[key]

    def holding(self, rel, line):
        """(first line, last line, name) of each definition around a line, innermost first."""
        around = [(n, self.extent(rel, n), name) for n, name, _ in self.definitions(rel) if n <= line]
        around = [d for d in around if d[1] >= line]
        decorated = next(((n, self.extent(rel, n), name) for n, name, _ in self.definitions(rel) if n > line), None)
        body = self.lines(rel)
        if decorated and all(re.match(r"\s*[@#\[]|\s*//|\s*$", body[n - 1]) for n in range(line, decorated[0])) and body[line - 1].strip():
            around.append(decorated)                          # the line is a decorator or a comment on top of it
        return sorted(around, reverse=True)


class Target:
    """The code a job is about: per file, the ranges to show whole and the names defined there."""

    def __init__(self, project, wanted, brief):
        self.project, self.names, self.ranges, self.asked = project, {}, {}, wanted
        said = {w for w in re.findall(r"[A-Za-z_$][\w$]*", brief) if len(w) > 2}
        for rel, asked in wanted.items():
            here = self.names.setdefault(rel, [])
            for line in asked:
                around = project.holding(rel, line) if line else []
                for first, last, name in around[:2]:
                    if name.startswith("__") and name != around[-1][2]:
                        continue                              # __init__ is used by its class's name
                    here.append(name)
                    body = project.lines(rel)
                    while first > 1 and body[first - 2].lstrip().startswith("@"):
                        first -= 1                            # its decorators belong to it
                    if last - first < LONG:
                        self.ranges.setdefault(rel, []).append((first, last))
                    break
            for n, name, _ in project.definitions(rel):       # a function the brief names in words, in a file it names
                if name in said:
                    here.append(name)
                    last = project.extent(rel, n)
                    if not any(asked) and last - n < LONG:
                        self.ranges.setdefault(rel, []).append((n, last))
            self.names[rel] = list(dict.fromkeys(here))

    def all_names(self):
        return list(dict.fromkeys(n for names in self.names.values() for n in names))


def runs(numbers, around, length, most=60):
    """Line numbers with the lines around each, joined where they touch, cut at `most` lines."""
    out, room = [], most
    for lo, hi in packet.merge([(max(1, n - around), min(length, n + around)) for n in numbers]):
        hi = min(hi, lo + room - 1)
        if hi < lo:
            break
        out.append((lo, hi))
        room -= hi - lo + 1
    return out


def block(rel, body, numbers, around, what="", most=60):
    """One file's lines as a packet block, with '...' where lines are left out."""
    parts = [packet.numbered([(i, body[i - 1]) for i in range(lo, hi + 1)]) for lo, hi in runs(numbers, around, len(body), most)]
    return f"### `{packet.inline(rel)}`{what}\n" + packet.block("\n  ...\n".join(parts))


class Item:
    def __init__(self, section, rel, text, place=None):
        self.section, self.rel, self.text, self.place = section, rel, text, place or packet.inline(rel)


def who_uses(target):
    """The files that use a named definition, most uses first. A name defined in more than one place counts only in a
    file that also mentions the named file, so a common method name does not bring in unrelated callers. For a place
    outside any definition: the files that load that file."""
    p, uses = target.project, {}                               # file -> ({lines that use it}, {lines that only import or note it})
    for rel, names in target.names.items():
        stem, shown = has(Path(rel).stem), target.ranges.get(rel, [])
        patterns = [(has(n), len({r for r, _ in p.index.get(n, [])}) > 1) for n in names]
        for other in p.code:
            body = p.lines(other)
            text = "\n".join(body or [])
            near = other == rel or stem.search(text)
            live = [rx for rx, common in patterns if (near or not common) and rx.search(text)]
            if live:
                own = {n for n, name, _ in p.definitions(other) if name in names}
                hits = [n for n, line in enumerate(body, 1) if n not in own and any(rx.search(line) for rx in live)
                        and not (other == rel and any(a <= n <= b for a, b in shown))]
            elif not names and near and other != rel:
                hits = [n for n, line in enumerate(body, 1) if stem.search(line) and (LOADS.search(line) or Path(rel).name in line)]
            else:
                continue
            for n in hits:
                aside = names and re.match(r"\s*(?:from|import|use|require|using|#|//|\*)", body[n - 1])
                uses.setdefault(other, (set(), set()))[bool(aside)].add(n)
    order = sorted(uses.items(), key=lambda u: (-len(u[1][0]), u[0] not in target.names, u[0]))
    return [Item("Who uses it", rel, block(rel, p.lines(rel), sorted(real or aside)[:8], 2)) for rel, (real, aside) in order]


def what_it_calls(target):
    """The start of each project function that the named code calls, and each setting it reads, in that order."""
    p, seen, out = target.project, {(r, n) for r, names in target.names.items() for n in names}, []
    for rel, ranges in target.ranges.items():
        body = p.lines(rel)
        for a, b in ranges:
            text = "\n".join(body[a - 1:b])
            for owner, unknown, name in CALL.findall(text) + [(o, "", n) for o, n in SETTING.findall(text)]:
                places = p.index.get(name, [])
                same = [x for x in places if x[0] == rel]
                place = same[0] if same else places[0] if len(places) == 1 else None
                # table.get() is not the project's own get(): the owner has to be this object or the file that defines it.
                foreign = unknown or owner and owner not in ("self", "cls", "this", Path(place[0]).stem) if place else False
                if name in KEYWORDS or not place or foreign or (place[0], name) in seen:
                    continue
                seen.add((place[0], name))
                other, start = place
                end = p.extent(other, start)
                shown = range(start, min(end, start + 24) + 1)
                more = f" (first {len(shown)} of {end - start + 1} lines)" if len(shown) < end - start + 1 else ""
                out.append(Item("What it calls and reads", other, block(other, p.lines(other), shown, 0, f" `{name}`{more}"), f"{packet.inline(other)}:{start} {name}"))
    return out


def same_code(target):
    """Where else the lines at the named places stand word for word: a fault that was copied has to be fixed in each copy."""
    p, found = target.project, {}
    for rel, asked in target.asked.items():
        body = p.lines(rel)
        for line in asked:
            if not line or not body:
                continue
            a, b = next(((a, b) for a, b in target.ranges.get(rel, []) if a <= line <= b), (1, len(body)))
            near = range(max(a, line - 8), min(b, line + 8, len(body)) + 1)
            wanted = {body[n - 1].strip() for n in near}
            wanted = {w for w in wanted if len(w) >= TWIN_CHARS and not re.match(r"(?:from|import|use|using|#|//|\*)", w)}
            places = {}
            for other in p.code:
                text = "\n".join(p.lines(other) or [])
                for w in wanted:
                    if other != rel and w in text:
                        places.setdefault(w, []).append(other)
            for w, files in places.items():
                for other in files if len(files) <= TWIN_FILES else ():
                    found.setdefault(other, {})[w] = w == body[line - 1].strip()
    out = []
    for other, lines in found.items():
        if len(lines) >= 2 or any(lines.values()):
            hits = [n for n, text in enumerate(p.lines(other), 1) if text.strip() in lines]
            if hits:
                out.append((not any(lines.values()), -len(lines), other, block(other, p.lines(other), hits[:12], 1)))
    return [Item("The same code elsewhere", rel, text) for *_, rel, text in sorted(out)]


def its_tests(target):
    """Test files that use a named definition first, then those that only mention its file. Each hit comes with the line
    that starts its test, so it can be read on its own."""
    p, found = target.project, []
    names = [(has(n), len(p.index.get(n, [])) > 1) for n in target.all_names()]
    stems = [has(Path(rel).stem) for rel in target.names]
    for rel in sorted(p.tests):
        body = None if rel in target.names else p.lines(rel)
        if not body:
            continue
        text = "\n".join(body)
        near = [rx for rx in stems if rx.search(text)]
        live = [rx for rx, common in names if (near or not common) and rx.search(text)]
        if not near and not live:
            continue
        hits = [n for n, line in enumerate(body, 1) if any(rx.search(line) for rx in live)]
        first = hits[:6] or [n for n, line in enumerate(body, 1) if any(rx.search(line) for rx in near)][:3]
        starts = [n for n, _, _ in p.definitions(rel)]
        heads = {max((s for s in starts if s <= n), default=n) for n in first}
        found.append((-len(hits), not near, rel, block(rel, body, sorted(heads | set(first)), 0)))
    return [Item("Tests that already touch it", rel, text) for _, _, rel, text in sorted(found)]


def closeness(rel, named):
    """How many folders a file shares with the nearest named file."""
    here = rel.split("/")[:-1]
    return max(len(os.path.commonprefix([here, n.split("/")[:-1]])) for n in named)


def is_changelog(rel):
    return re.match(r"(?i)(?:changelog|changes|history|news|release.?notes)\b", Path(rel).name) is not None


def its_docs(target):
    """The documents that mention the named code: by its names first, then by its file's name."""
    p, found = target.project, []
    names = [has(n) for n in target.all_names() if len(n) > 3]
    files = [has(Path(rel).name) for rel in target.names] + [re.compile("`" + re.escape(Path(rel).stem) + "`") for rel in target.names]
    for rel in p.docs:
        body = None if rel in target.names or is_changelog(rel) else p.lines(rel)
        if not body:
            continue
        by_name = [n for n, line in enumerate(body, 1) if any(rx.search(line) for rx in names)]
        by_file = [n for n, line in enumerate(body, 1) if any(rx.search(line) for rx in files)]
        if by_name or by_file:
            found.append((not by_name, -closeness(rel, target.names), -len(by_name) - len(by_file), rel, block(rel, body, sorted((by_name or by_file)[:6]), 1)))
    return [Item("Docs that mention it", rel, text) for *_, rel, text in sorted(found)]


# ---- history --------------------------------------------------------------------------------------------------------

def git(root, *args):
    """Git's output, or None. Nothing the repository configures is run, nothing is written and nothing is fetched."""
    quiet = ["-c", "core.fsmonitor=false", "-c", "log.showSignature=false", "-c", "core.quotePath=false", "-c", "core.hooksPath=" + os.devnull]
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat"}
    for name in ("GIT_EXTERNAL_DIFF", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_COMMON_DIR", "GIT_NAMESPACE"):
        env.pop(name, None)                                    # a hook sets these to its own repository, not this project's
    try:
        done = subprocess.run(["git", "--no-pager", *quiet, "-C", str(root), *args], stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=GIT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def said(message):
    """A commit message's lines without its trailers and without any email address: a packet may go to a model."""
    lines = [line for line in packet.text_lines(message) if not re.match(r"(?i)\s*[\w-]+-by:", line)]
    return [packet.clip(re.sub(r"<?[\w.+-]+@[\w-]+(?:\.[\w-]+)+>?", "[email]", line)) for line in lines]


def commits(root, paths, days):
    """[(id, date, subject, body, [hunk])], newest first, for the commits that changed one of the paths."""
    since = [f"--since={days}.days"] if days else []
    text = git(root, "log", *since, "-n", "20", "--no-merges", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "-p", "-U2",
               "--date=format:%d %b %Y", "--format=%x1e%h%x1f%ad%x1f%s%x1f%b%x1f", "--", *(f":(literal){p}" for p in paths))
    if text is None:
        return None
    out = []
    for part in text.split("\x1e")[1:]:
        sha, date, subject, body, diff = (part.split("\x1f", 4) + [""] * 4)[:5]
        hunks = re.split(r"(?m)^(?=@@ |diff --git )", diff)
        out.append((sha, date, subject, body.strip(), [h for h in hunks if h.startswith("@@ ")]))
    return out


def touches(hunk, names):
    """True when a changed line of the hunk is inside one of the named definitions, or names one. Git heads a hunk with
    the definition above it, which is not always the one that changed."""
    head, _, rest = hunk.partition("\n")
    start = defined(head.rpartition("@@ ")[2]) if head.count("@@") > 1 else None
    here = start[0] if start else None
    for line in rest.split("\n"):
        found = defined(line[1:]) if line[:1] in ("+", "-", " ") else None
        here = found[0] if found else here
        if line[:1] in ("+", "-") and line[1:].strip() and (here in names or any(has(n).search(line) for n in names)):
            return True
    return False


def its_history(target, windows=WINDOWS):
    """(items, days looked back, a note). Two weeks first, wider only while the named code itself was not touched."""
    p, names = target.project, target.all_names()
    found, about, days = [], [], None
    for days in windows:
        found = commits(p.root, list(target.names), days)
        if found is None:
            return [], None, "no Git history could be read here, so the past of this code is not known from this packet"
        about = [any(touches(h, names) for h in c[4]) if names else True for c in found]
        if any(about):
            break
    if not found:
        return [], days, "Git has no earlier change to this code"
    items = []
    for (sha, date, subject, body, hunks), direct in sorted(zip(found, about), key=lambda x: not x[1]):
        text = f"### {date} `{sha}` {packet.inline(' '.join(said(subject)))}\n"
        if direct:
            mine = [h for h in hunks if not names or touches(h, names)][:3]
            cut = [packet.text_lines(h)[:24] for h in mine]
            text += "".join([f"{packet.inline(line)}\n" for line in said(body) if line.strip()][:4])
            text += packet.block("\n".join(packet.clip(line) for lines in cut for line in lines)) if cut else ""
        items.append(Item("Recent history of it", sha, text, f"{date} {sha}"))
    looked = f"the last {days} days" if days else "all of it"
    touched = "the named code was changed in it" if names and any(about) else "only its file was changed in it" if names else "its file was changed in it"
    return items, days, f"Searched {looked}; {touched}."


def change_together(target):
    """The files that most often changed in the same commit as the named ones, by count. A list, not their contents."""
    p, named, counts, total = target.project, set(target.names), {}, 0
    text = git(p.root, "log", "-n", "200", "--no-merges", "--full-diff", "--diff-filter=M", "--no-renames", "--name-only", "--relative", "--format=%x1e", "--",
               *(f":(literal){rel}" for rel in named))
    for part in (text or "").split("\x1e")[1:]:
        files = {f for f in part.split("\n") if f}
        if files & named and len(files) <= TOGETHER:
            total += 1
            for f in files - named:
                counts[f] = counts.get(f, 0) + 1
    listed = set(p.code) | set(p.docs) | p.tests
    often = sorted((-n, f) for f, n in counts.items() if n >= 2 and n * 4 >= total and f in listed)[:12]
    if not often:
        return []
    lines = "".join(f"- `{packet.inline(f)}` ({-n} of {total})\n" for n, f in often)
    return [Item("Files that usually change with it", "", f"Of the commits that changed the named files. Decide for each whether this job touches it too.\n{lines}", "the list")]


def how_written(target):
    """The nearest changelog's newest entry, the pull request template and the last commit message, to copy the style of."""
    p, out = target.project, []
    logs = sorted((rel for rel in p.docs if is_changelog(rel) and p.lines(rel)), key=lambda rel: (-closeness(rel, target.names), rel.count("/"), rel))
    if logs:
        out.append(Item("How changes are written up here", logs[0], block(logs[0], p.lines(logs[0]), range(1, 15), 0, " (its newest entries)")))
    template = next((rel for rel in p.docs if re.search(r"(?i)(^|/)pull_request_template\.(md|txt)$", rel) and p.lines(rel)), None)
    if template:
        out.append(Item("How changes are written up here", template, block(template, p.lines(template), range(1, 41), 0)))
    last = git(p.root, "log", "-1", "--no-merges", "--format=%s%n%n%b")
    if last and last.strip():
        lines = said(last.strip())
        out.append(Item("How changes are written up here", "commit message", "### The last commit message\n" + packet.block("\n".join(lines[:12]).rstrip())))
    return out


# ---- places a brief or a reader names without a path -----------------------------------------------------------------

def by_symbol(project, text, most=4):
    """[(as written, rel, line)] for the functions a text names, each defined in at most two places; and those found nowhere."""
    found, unknown = [], []
    for m in NAMED.finditer(text):
        written = m[1] or m[2] or m[3]
        owner, _, name = written.rpartition(".")
        places = project.index.get(name) or [(rel, n) for rel in sorted(project.tests) for n, d, _ in project.definitions(rel) if d == name]
        owner = owner.rpartition(".")[2]
        if owner:                                              # Van.pack or van.pack: the class or the file says which one
            places = [(rel, n) for rel, n in places if Path(rel).stem == owner or any(d == owner for _, d, _ in project.definitions(rel))] or places
        if 0 < len(places) <= 2:
            found += [(written, *place) for place in places]
        elif not places and (m[1] or m[2]):
            unknown.append(written)
        if len(found) >= most:
            break
    return list(dict.fromkeys(found)), list(dict.fromkeys(unknown))


def asked_for(path, notes=None):
    """What a reader said was missing: the symbol_or_range of each missing_context entry of a needs_context answer.
    ValueError, naming the file and why, for any answer that is not shown to be one. notes: a list that gets a line
    when the answer's receipt is too old to show the file is the one its run wrote."""
    reply = accepted_answer(Path(path), notes if notes is not None else [])
    if reply["status"] != "needs_context":
        raise ValueError(f"{path} asked for nothing: its status is {reply['status']}, not needs_context")
    wants = [m["symbol_or_range"].strip() for m in reply["missing_context"]]
    if not wants:
        raise ValueError(f"{path} asked for nothing, so there is no wider packet to build")
    return wants


# ---- which answers may widen a packet ---------------------------------------------------------------------------------
# run_oneshot.py --contract (Bare Agents) writes NAME.answer.md and appends a row to results.jsonl beside it; an object
# found inside prose is saved as NAME.recovered.json and counts only when the run accepted it (--accept-embedded-json).
# Its rules are re-stated here, not imported: the two plugins are installed apart.

CONTRACT = ("status", "answer", "evidence", "proposed_edits", "missing_context", "uncertainties")
STATUSES = ("complete", "needs_context", "cannot_answer")
JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*)\n```", re.DOTALL | re.IGNORECASE)    # Bare's, the whole answer
DEEPEST = 64
RUN_ARTEFACT = re.compile(r"[0-9a-f]{6}\.part")      # an answer being written, or an earlier one a rerun set aside
NEW_ROW = ("packet_path", "prompt_sha256", "answer_name", "answer_sha256")    # a launcher that records its answer's digest
RETRY = "Run the agent again into a fresh --out-dir and pass the answer that run saves"


def strict_object(text):
    """The one JSON object TEXT is, by Bare's strict rules, or None: no repeated key, finite numbers, at most 64 deep."""
    def unique(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError("repeated key")
        return dict(pairs)

    def finite(number):
        value = float(number)
        if not math.isfinite(value):
            raise ValueError("not finite")
        return value
    try:
        obj = json.loads(text, object_pairs_hook=unique, parse_float=finite, parse_constant=finite)
    except (ValueError, RecursionError):
        return None
    level = [obj]
    for _ in range(DEEPEST):
        level = [c for item in level if isinstance(item, (dict, list)) for c in (item.values() if isinstance(item, dict) else item)]
    return obj if isinstance(obj, dict) and not any(isinstance(item, (dict, list)) for item in level) else None


def whole_object(text):
    """The object an answer's whole text is, or the one closed ```json fence around all of it is; else None."""
    s = text.strip()
    if s.startswith("```"):
        fence = JSON_FENCE.fullmatch(s)
        return strict_object(fence[1]) if fence else None
    return strict_object(s)


KEY_READ = re.compile(r'\{\s*"(?:[^"\\]|\\.)*"')   # an object that got as far as its first key


def bracket_end(text, i):
    """The index after the bracket that closes the one opened at i, strings skipped; -1 if it never closes."""
    depth, quoted = 0, False
    while i < len(text):
        c = text[i]
        if quoted:
            i += c == "\\"
            quoted = c != '"'
        elif c == '"':
            quoted = True
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def outer_object(text):
    """(start, end) of the one top-level object inside prose, found as Bare's find_answer_object finds the object it
    recovers; None when there is not exactly one. What is nested inside that object is never taken for it."""
    decoder, found, i, depths = json.JSONDecoder(), [], 0, None
    while True:
        i = min((p for p in (text.find("{", i), text.find("[", i)) if p >= 0), default=-1)
        if i < 0:
            break
        try:
            value, end = decoder.raw_decode(text, i)
        except (ValueError, RecursionError) as exc:
            pos = getattr(exc, "pos", None)
            if pos is not None and not KEY_READ.search(text, i, pos):
                i += 1                                # a bracket in prose, such as [0, 1): step past it
                continue
            i = bracket_end(text, i)                  # a broken object: never step inside it
            if i < 0:
                return None
            # A closer too many after it, as Bare counts: the bracket depth from i ever goes below zero. Worked out once for
            # the whole text (running depth, and the lowest it reaches from each point on), not by counting again each time.
            if depths is None:
                depths = [0]
                for c in text:
                    depths.append(depths[-1] + (c in "{[") - (c in "}]"))
                lowest = depths[:]
                for k in range(len(lowest) - 2, -1, -1):
                    lowest[k] = min(lowest[k], lowest[k + 1])
            if i < len(text) and lowest[i + 1] < depths[i]:
                return None
            continue
        if isinstance(value, dict) or any(isinstance(v, (dict, list)) for v in value):
            found.append((value, i, end))
        i = end
    return found[0][1:] if len(found) == 1 and isinstance(found[0][0], dict) else None


def loose_whole(text):
    """True when the whole answer, or one closed fence around it, is JSON by the lenient rules: then it is not prose,
    whatever strict rule it breaks."""
    s = text.strip()
    fence = JSON_FENCE.fullmatch(s) if s.startswith("```") else None
    try:
        json.loads(fence[1] if fence else s)
    except (ValueError, RecursionError):
        return False
    return True


def same_json(a, b):
    """Equal in value and in JSON type: 1, 1.0 and true are three answers."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same_json(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same_json(x, y) for x, y in zip(a, b))
    return a == b


def contract_errors(obj):
    """Why OBJ is not an answer of the reader contract run_oneshot.py --contract checks, or an empty list."""
    errors = [f"no {f}" for f in CONTRACT if f not in obj]
    if obj.get("status") not in STATUSES:
        errors.append(f"status is {obj.get('status')!r}, not one of {', '.join(STATUSES)}")
    if not isinstance(obj.get("answer", ""), str):
        errors.append("answer is not text")
    for kind, fields in (("evidence", ("file", "claim")), ("proposed_edits", ("file", "rationale")),
                         ("missing_context", ("symbol_or_range", "reason")), ("uncertainties", ())):
        items = obj.get(kind, [])
        if not isinstance(items, list):
            errors.append(f"{kind} is not a list")
            continue
        for n, item in enumerate(items):
            if kind == "uncertainties":
                if not isinstance(item, str) or not item.strip():
                    errors.append(f"uncertainties[{n}] is not text")
                continue
            if not isinstance(item, dict) or any(not isinstance(item.get(f), str) or not item[f].strip() for f in fields):
                errors.append(f"{kind}[{n}] lacks {' or '.join(fields)}")
                continue
            if kind == "missing_context":
                continue
            start, end = item.get("start_line"), item.get("end_line")
            if type(start) is not int or type(end) is not int or not 1 <= start <= end:
                errors.append(f"{kind}[{n}] has no lines from start_line to end_line")
            if kind == "proposed_edits" and not isinstance(item.get("replacement"), str):
                errors.append(f"{kind}[{n}] has no replacement")
    return errors                                     # a blank complete answer is refused anyway: it asks for nothing


def contract_object(path, text, how):
    """The answer TEXT holds, checked as the reader contract; ValueError otherwise. how: what TEXT is, for the error."""
    obj = whole_object(text)
    if obj is None:
        if how == "answer" and not loose_whole(text) and outer_object(text) is not None:
            raise ValueError(f"{path} is prose around a JSON object, not one JSON object. Only a run with "
                             f"--accept-embedded-json can accept that object. {RETRY}")
        raise ValueError(f"{path} is not one JSON object: it is cut short, holds more than one, repeats a key or has a "
                         "number that is not finite")
    errors = contract_errors(obj)
    if errors:
        raise ValueError(f"{path} is not an answer of the reader contract: {'; '.join(errors[:3])}")
    return obj


def leaf(value):
    return value.replace("\\", "/").rpartition("/")[2] if isinstance(value, str) else None


def receipts_of(folder):
    """results.jsonl in FOLDER, read once, as its rows; None when there is none. ValueError for a log that cannot be
    trusted: unreadable, torn, or a line that is not one JSON object."""
    log = folder / "results.jsonl"
    try:
        raw = log.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(f"{log} cannot be read ({exc}), so the run of this answer cannot be told") from None
    if raw and not raw.endswith(b"\n"):
        raise ValueError(f"{log} is torn: its last line has no end, so the last run of this answer cannot be told")
    rows = []
    for n, line in enumerate(raw.split(b"\n"), 1):
        if line.strip():
            try:
                row = strict_object(line.decode("utf-8"))
            except UnicodeDecodeError:
                row = None
            if row is None:
                raise ValueError(f"results.jsonl line {n} in {folder} is not one JSON object, so the last run of this "
                                 "answer cannot be told")
            rows.append(row)
    return rows


def names(row):
    """The answer file names a row is about: answer_name, the answer it spelt, and for a row that names neither, the
    answer of its packet."""
    said = {leaf(row.get(k)) for k in ("answer_name", "answer")} - {None}
    if not said and isinstance(row.get("packet"), str):
        said = {leaf(row["packet"]).rpartition(".")[0] + ".answer.md"}
    return said


def one_file(folder, written, name):
    """True when the leaf WRITTEN names the file NAME in FOLDER on this system: the same name as the system compares
    names (Windows ignores case), or, for names that differ only in case, the same file (a case-blind disk elsewhere).
    Two names that differ in case stay two files on a disk that keeps them apart."""
    if written is None:
        return False
    if os.path.normcase(written) == os.path.normcase(name):
        return True
    return written.casefold() == name.casefold() and same_file(folder / written, folder / name)


def same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def as_text(path):
    """A path as this system compares names, worked out from its text alone: nothing on disk, or on a network, is asked."""
    return os.path.normcase(os.path.normpath(path.replace("\\", "/")))


def same_parent(written, other, folders):
    """True when two paths a row wrote name one folder as written, and, when written in full, that folder is one of
    FOLDERS (this answer's folder as given and as the system names it). Compared as text only: a path a receipt wrote
    is never looked up, and a relative one is not resolved, as the run that wrote it may have had another working folder."""
    if not isinstance(written, str) or not isinstance(other, str):
        return False
    a, b = (as_text(os.path.dirname(p)) for p in (written, other))
    return a == b and (not os.path.isabs(written) or a in {as_text(str(f)) for f in folders})


def accepted_answer(path, notes):
    """The reader contract object PATH holds, once it is shown to be one its run accepted, or one a person gave. The
    last row in results.jsonl beside it that is about its answer decides, a failed or unstarted run included; with no
    such row it is a person's answer, judged by the strict rules alone. Names are compared as this system compares
    them, and suffixes in any case, so another spelling of a run's file is still that run's file. PATH is first named
    as the system names it: a trailing dot or space, a stream suffix or a short 8.3 name is the same file."""
    given = Path(os.path.abspath(path))
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"{given} cannot be read ({exc})") from None
    if RUN_ARTEFACT.fullmatch(path.name.casefold()):
        raise ValueError(f"{path} is a run artefact: an answer being written, or an earlier one a rerun set aside. {RETRY}")
    side = path.name.casefold().endswith(".recovered.json")
    name = path.name[:-len(".recovered.json")] + ".answer.md" if side else path.name
    rows = receipts_of(path.parent) or []
    judged = {}                                       # each name a row gives is judged once, however many rows give it

    def is_this(n):
        if n not in judged:
            judged[n] = one_file(path.parent, n, name)
        return judged[n]
    mine = [r for r in rows if any(is_this(n) for n in names(r))]
    if not mine:
        if side:
            raise ValueError(f"{path} is a recovered object no run accepted: results.jsonl beside it has no row for "
                             f"{name}. {RETRY}")
        return contract_object(path, read_text(path), "answer")
    row = mine[-1]
    if not all(is_this(n) for n in names(row)):
        raise ValueError(f"the last receipt for {name} names two answers (answer and answer_name disagree). {RETRY}")
    modern = any(k in row for k in NEW_ROW)
    if modern or "run_id" in row:                     # Bare Agents 2.8.7 to 2.8.12 record run_id without the fields of NEW_ROW
        run = row.get("run_id")
        if not isinstance(run, str) or not run:
            raise ValueError(f"the last receipt for {name} does not say which run wrote it (run_id). {RETRY}")
        if sum(r.get("run_id") == run for r in mine) > 1:
            raise ValueError(f"two receipts of one run are about {name}, so its last run cannot be told. {RETRY}")
    if row.get("ok") is not True:
        raise ValueError(f"the last run of {name} failed or was not started ({row.get('error') or 'no error given'}). "
                         f"An earlier answer is not used. {RETRY}")
    contract = row.get("contract")
    if not isinstance(contract, dict) or contract.get("ok") is not True:
        raise ValueError(f"the run of {name} did not check its answer against the reader contract (--contract). {RETRY}")
    if contract.get("status") != "needs_context":
        raise ValueError(f"{path} asked for nothing: its run recorded status {contract.get('status')}, not needs_context")
    answer_path = path.with_name(name)
    raw = read_bytes(answer_path)
    if modern:
        size = row.get("answer_bytes")
        if not isinstance(row.get("answer_sha256"), str) or type(size) is not int:
            raise ValueError(f"the receipt for {name} does not record its answer's bytes (answer_sha256, answer_bytes). {RETRY}")
        if row["answer_sha256"] != hashlib.sha256(raw).hexdigest() or size != len(raw):
            raise ValueError(f"{answer_path} is not the answer its run wrote (sha256 and length differ): it was changed "
                             f"after the run. {RETRY}")
    else:
        size = row.get("answer_bytes")                # Bare Agents 2.8.12 and earlier: a length at most, no digest
        if size is not None and (type(size) is not int or size != len(raw)):
            raise ValueError(f"{answer_path} is not the length its run recorded (answer_bytes): it was changed after "
                             f"the run. {RETRY}")
        notes.append(f"{answer_path}: its run's launcher recorded no answer digest (answer_sha256), so this file is "
                     f"matched to that run by its name{' and length' if size is not None else ''} only. Bare Agents 2.8.13 and later record the digest.")
    if contract.get("recovered") is True:
        stem = name[:-len(".answer.md")] if name.casefold().endswith(".answer.md") else name
        rf = contract.get("recovered_file")
        if not one_file(path.parent, leaf(rf), stem + ".recovered.json") or not same_parent(rf, row.get("answer"), (path.parent, given.parent)):
            where = os.path.dirname(rf) if isinstance(rf, str) else rf
            raise ValueError(f"the receipt for {name} accepted a recovered object it names as {rf!r} (folder {where!r}), "
                             f"and this answer is in {given.parent}: they are not shown to be one pair, so it is not used. "
                             f"If the folder was moved after the run, {RETRY.lower()}")
        sidecar = path.with_name(stem + ".recovered.json")
        obj = contract_object(sidecar, read_text(sidecar), "recovered")
        text = decoded(answer_path, raw, "utf-8")
        span = outer_object(text)
        if span is None or not same_json(strict_object(text[span[0]:span[1]]), obj):
            raise ValueError(f"{sidecar} is not the object its answer {name} holds. {RETRY}")
        return obj
    if side:
        raise ValueError(f"the last run of {name} did not accept {path.name}: only an object a run accepted with "
                         f"--accept-embedded-json counts. Pass {name} instead")
    return contract_object(path, decoded(path, raw, "utf-8-sig"), "answer")


def read_bytes(path):
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ValueError(f"{path} cannot be read ({exc})") from None


def decoded(path, raw, codec):
    try:
        return raw.decode(codec)
    except UnicodeDecodeError:
        raise ValueError(f"{path} is not UTF-8 text") from None


def read_text(path):
    return decoded(path, read_bytes(path), "utf-8-sig")


def as_name(want):
    """A reader's request with a lone name put in backticks, so `rain`, rain() and rain all read as a function."""
    bare = re.fullmatch(r"[A-Za-z_$][\w$.]*", want)
    return f"`{want}`" if bare and not packet.mentions(want) else want
