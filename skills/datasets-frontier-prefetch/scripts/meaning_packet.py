#!/usr/bin/env python3
"""Build a meaning packet: the code a plain-language report is about, when the report names no file.

The project is cut into 40-line chunks. Each report ranks them by keywords (BM25, standard library only) and,
when an embedding model and a runtime are present, by meaning on the graphics card. The rankings are merged, and
the best chunks fill the packet up to --max-bytes, numbered. The project is indexed once for all the reports.

It reads only inside --root, never follows a link out of it, and never opens a file that looks like a secret.
Without the optional parts (numpy, onnxruntime, tokenizers and a model folder) it still works, on keywords alone.
With no --model-dir it uses every default model installed (both of bge-small and jina code when both are there),
else one, else keywords alone. Chunks are padded only to the next of 64, 128, 256 or 512 tokens.

Usage:
  meaning_packet.py --root PROJECT --reports-dir REPORTS --out-dir PACKETS [--max-bytes 24000] [--wide-bytes 60000]
  meaning_packet.py --live-index INDEX --root PROJECT --reports-dir REPORTS --out-dir PACKETS [--code-first]
  meaning_packet.py --probe [--model-dir DIR]        what this machine has, how fast each device is, and batch sizes
--live-index asks the running holder.py of INDEX instead of reading and embedding the project. The holder refreshes
once per batch and uses its own model, so --model-dir, --device, --batch and --keywords-only are refused with it.
INDEX must be live and belong to PROJECT. There is no fallback: otherwise the run is refused.
--vector-cache DIR keeps each model's vectors in DIR, so a later run embeds only new and changed chunks. DIR must be
outside PROJECT.
Each REPORTS/<name>.md gives PACKETS/<name>.md, and with --wide-bytes also PACKETS/wide/<name>.md for a second
pass. Without it, an earlier wide packet stays when the report succeeds, and the row's note says so. When the report
fails, its earlier packets go.
Prints one JSON row per report: report, out, bytes, method (keywords, or keywords+meaning), ran_on, note.
The suffix may be in any letter case (.MD). Such a file is passed over when another report has its name in other letter
case, and the ._ files macOS leaves beside others are never reports.
Exit 0 when every report got a packet, 1 when one failed, 2 when the input is refused.
"""
import argparse
from array import array
import contextlib
from collections import Counter, OrderedDict
import hashlib
import heapq
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
import time
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))
import folder_packet  # noqa: E402
import packet as code_packet  # noqa: E402

MARKER = "# Meaning packet (built by prefetch meaning_packet.py)"
DEFAULT_MAX_BYTES = 24_000
CHUNK, STEP = 40, 30                      # lines in a chunk, and how far on the next one starts
MAX_FILE_BYTES = 400_000
MAX_TOKENS = 512
DEFAULT_BATCH = 16
BATCHES = {"low": 8, "middle": 16, "upper": 32}
DATA = frozenset((".log", ".out", ".err", ".json", ".jsonl", ".csv", ".tsv", ".lock"))
CODE = frozenset(folder_packet.TEXT) - DATA
MODEL_ENV = "PREFETCH_MODEL_DIR"
try:
    HOME_CACHE = Path.home() / ".cache" / "prefetch"
except (RuntimeError, KeyError):          # no home folder (KeyError before Python 3.10; a service, a container user): no default model, and the import still works
    HOME_CACHE = None
DEFAULT_MODEL = HOME_CACHE / "bge-small-en-v1.5" if HOME_CACHE else None
# With no --model-dir and no PREFETCH_MODEL_DIR, every default model found in these places is used and the
# rankings merged:
# the small model plus the code model found the most (47 of 54 bugs, against 41 and 38 alone).
MODEL_PLACES_ENV = "PREFETCH_MODEL_PLACES"   # more folders to look in, joined as PATH is (; on Windows, : elsewhere)
MODEL_PLACES = ((HOME_CACHE,) if HOME_CACHE else ()) + tuple(
    Path(os.path.expanduser(p)) for p in os.environ.get(MODEL_PLACES_ENV, "").split(os.pathsep) if p.strip())
DEFAULT_MODELS = ((("bge-small-en-v1.5", "bge-small"), "cls"), (("jina-embeddings-v2-base-code", "jina-code"), "mean"))
BUCKETS = (64, 128, 256, 512)             # a chunk is padded only to the next of these, not always to 512
BATCH_REPORTS = 16                        # most reports in one request to a live holder
BATCH_BYTES = 1_000_000                   # most report text in such a request, and where its answer stops growing


# ---- chunks ---------------------------------------------------------------------------------------------------

def implementation(rel):
    path = Path(rel.lower())
    return (path.suffix not in {".md", ".txt", ".rst", ".markdown", ".yml", ".yaml", ".toml", ".ini", ".cfg"}
            and not {"tests", "test", "__tests__", "spec", "evals"}.intersection(path.parts[:-1])
            and not path.name.startswith("test_") and not path.stem.endswith(("_test", ".test", ".spec")))


def identities(paths):
    """What the file system calls each of these files, whatever the spelling of its path. One it cannot name is left out."""
    out = set()
    for p in paths:
        with contextlib.suppress(OSError, ValueError):
            st = os.stat(p)
            if st.st_ino:                     # 0 where the file system gives no identity
                out.add((st.st_dev, st.st_ino))
    return out


def read_text_file(path):
    """A file's bytes, or None when it is now a link or longer than MAX_FILE_BYTES: the scan's checks may be out of date."""
    if stat.S_ISLNK(os.lstat(path).st_mode):
        return None
    # O_NOFOLLOW, where there is one, also refuses a link put there after the check above.
    with open(os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)), "rb") as fh:
        data = fh.read(MAX_FILE_BYTES + 1)
    return None if len(data) > MAX_FILE_BYTES else data


def chunks(root, code_first=False, skip=(), skip_files=()):
    """Pieces of every code and prose file in the project: (relative path, first line, last line, text). The files in
    skip, as relative paths, and packets this script wrote are left out. So are the files in skip_files, as paths:
    the file system compares those, so another letter case or spelling of the same file does not matter."""
    texts = folder_packet.scan(root)[0]
    if code_first:
        texts = [(rel, n) for rel, n in texts if implementation(rel)]
    same = identities(skip_files)
    out = []
    for rel, size in sorted(texts):
        if Path(rel).suffix.lower() not in CODE or size > MAX_FILE_BYTES or rel in skip:
            continue
        try:
            if same:
                st = os.stat(Path(root) / rel)
                if (st.st_dev, st.st_ino) in same:
                    continue
            data = read_text_file(Path(root) / rel)
        except OSError:
            continue
        if data is None:
            continue
        text = code_packet.decode(data)[0]
        if text.startswith(MARKER):
            continue
        out.extend((rel, a, b, body) for a, b, body, _ in file_chunks(text))
    return out


def file_chunks(text):
    """One file's chunks: (first line, last line, text, hash of the text). The one chunk rule, shared with index.py."""
    lines = code_packet.text_lines(text)
    out = []
    for a in range(0, max(1, len(lines)), STEP):
        part = lines[a:a + CHUNK]
        if part and any(s.strip() for s in part):
            body = "\n".join(part)
            out.append((a + 1, a + len(part), body, hashlib.blake2b(body.encode("utf-8", "replace"), digest_size=10).hexdigest()))
        if a + CHUNK >= len(lines):
            break
    return out


def as_doc(chunk):
    return f"{chunk[0]}\n{chunk[3]}"


def unseen(chunk, seen):
    """The runs of a chunk's lines whose numbers are not in seen, each as a chunk of its own."""
    rel, start, _, body = chunk
    runs, last = [], None
    for number, line in enumerate(body.split("\n"), start):
        if number in seen:
            continue
        if last is None or number != last + 1:
            runs.append((number, []))
        runs[-1][1].append(line)
        last = number
    return [(rel, first, first + len(lines) - 1, "\n".join(lines)) for first, lines in runs]


def compact(picked):
    """Emit a source line only once, retaining the first (highest ranked) copy."""
    shown = {}
    for chunk in picked:
        seen = shown.setdefault(chunk[0], set())
        for run in unseen(chunk, seen):
            seen.update(range(run[1], run[2] + 1))
            yield run


HEADING = "## Code chosen for this report, most relevant first\n"
SKIPS = 256                               # chunks render passes over for size before it stops looking for one that fits


def encodable(text):
    """text with each lone surrogate, as in a file name that is not UTF-8, replaced by ?, so it can be written."""
    return text.encode("utf-8", "replace").decode("utf-8")


def render(picked, limit, head="", query=""):
    """The chosen chunks in rank order, numbered, never over the byte limit. A chunk that does not fit is passed
    over and later, smaller ones fill the space left, still in rank order. Lines already in the packet are left
    out of a later chunk; lines of a chunk that was passed over are not in it, so a neighbour still shows them."""
    text = head + HEADING
    size = len(text.encode("utf-8"))
    if size >= limit:
        return ""
    blocks, skipped, shown, terms = [], 0, {}, None
    for rel, a, b, body in (run for chunk in picked for run in unseen(chunk, shown.get(chunk[0], ()))):
        block = encodable(f"\n### {rel} lines {a}-{b}\n" + "\n".join(
            f"{a + i:5}  {code_packet.clip(s)}" for i, s in enumerate(body.split("\n"))) + "\n")
        cost = len(block.encode("utf-8"))
        if size + cost > limit:
            if not blocks:
                # Keep the highest-ranked evidence, even if 40 dense lines do not fit.
                lines = body.split("\n")
                terms = set(code_words(query)) if terms is None else terms
                centre = max(range(len(lines)), key=lambda i: len(terms.intersection(code_words(lines[i]))))

                def short(width):
                    lo = min(max(centre - width // 2, 0), len(lines) - width)
                    return encodable(f"\n### {rel} lines {a + lo}-{a + lo + width - 1}\n" + "\n".join(
                        f"{a + i:5}  {code_packet.clip(lines[i])}" for i in range(lo, lo + width)) + "\n")
                # Every wider cut holds the centre line, so when that line alone does not fit none does.
                if len(lines) > 1 and size + len(short(1).encode("utf-8")) <= limit:
                    return text + next(cut for cut in map(short, range(len(lines) - 1, 0, -1))
                                       if size + len(cut.encode("utf-8")) <= limit)
            skipped += 1
            if skipped >= SKIPS:
                break
            continue
        blocks.append(block)
        shown.setdefault(rel, set()).update(range(a, b + 1))
        size += cost
    return text + "".join(blocks) if blocks else ""


# ---- keywords (always available) ------------------------------------------------------------------------------

WORD = re.compile(r"[^\W\d]\w+")           # letters of any alphabet
PARTS = re.compile(r"_|(?<=[a-z])(?=[A-Z])")


def words(text):
    out = []
    for w in WORD.findall(unicodedata.normalize("NFC", text)):   # macOS lists file names decomposed
        if "_" not in w and w.islower():      # most words: nothing to split
            if len(w) > 2:
                out.append(w)
        else:
            out += [p.lower() for p in PARTS.split(w) if len(p) > 2]
    return out


QUESTION_WORDS = frozenset("where does what why how are the will when must for and from with that which under there "
                          "then one this our each two more can these you whose has have after same into again".split())


ENDINGS = ("ing", "ed", "s")


def code_words(text):
    terms = [w for w in words(text) if w not in QUESTION_WORDS]
    return terms + [w[:-len(end)] for w in terms if w.endswith(ENDINGS)
                    for end in ENDINGS if w.endswith(end) and len(w) >= 4 + len(end)]


class TermCounts:
    """Word counts of recently ranked docs, covering at most `room` characters; the least recently used go first.
    The key is a digest of the whole doc, path included, so a changed doc never gets old counts. No doc text or
    query is kept. The counts are shared: never change them."""
    MOST = 20_000                         # a longer doc is counted afresh each time, so a few cannot push out the rest

    def __init__(self, room):
        self.room, self.kept, self.lock = room, OrderedDict(), threading.Lock()

    def get(self, doc, tokens):
        if len(doc) > self.MOST:
            return Counter(tokens(doc))
        key = tokens, hashlib.blake2b(doc.encode("utf-8", "surrogatepass"), digest_size=16).digest()
        with self.lock:
            if key in self.kept:
                self.kept.move_to_end(key)
                return self.kept[key][0]
        counts, cost = Counter(tokens(doc)), len(doc) + 200    # 200: the overhead of even a tiny entry
        with self.lock:
            if key not in self.kept:                       # another question may have stored it meanwhile
                self.kept[key] = counts, cost
                self.room -= cost
                while self.room < 0:
                    self.room += self.kept.popitem(last=False)[1][1]
        return counts


class Keywords:
    """BM25 over the chunks, built once. term_counts, a TermCounts, may supply the counts of chunks seen before."""

    def __init__(self, docs, k1=1.5, b=0.75, tokens=words, term_counts=None):
        self.tokens = tokens
        self.paths = [d.partition("\n")[0] for d in docs] if tokens is code_words else []
        self.counts = [term_counts.get(d, tokens) if term_counts else Counter(tokens(d)) for d in docs]
        self.sizes = [sum(c.values()) for c in self.counts]
        self.avg = (sum(self.sizes) / len(docs)) if docs else 1.0
        self.df = Counter(w for c in self.counts for w in c)
        self.k1, self.b = k1, b

    def order(self, query, matched=False):
        """Every chunk number, best first; with matched, only those that share a word with the query, and for code_words
        also a leading chunk that directly follows such a chunk in the same file."""
        n, scores = len(self.counts), [0.0] * len(self.counts)
        for w in sorted(set(self.tokens(query))):
            if w not in self.df:
                continue
            idf = math.log(1 + (n - self.df[w] + 0.5) / (self.df[w] + 0.5))
            for i, c in enumerate(self.counts):
                f = c.get(w, 0)
                if f:
                    scores[i] += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.sizes[i] / self.avg))
        return by_score(scores, self.paths, matched)


def by_score(scores, paths, matched=False):
    """Chunk numbers by keyword score, best first. paths is empty, or the file of each chunk. matched leaves out the
    chunks that score nothing, whose order is only the order of the files. With paths, one that directly follows a
    scoring chunk of its file may still take a leading slot."""
    n = len(scores)
    base = sorted((i for i in range(n) if scores[i] > 0 or not matched), key=lambda i: (-scores[i], i))
    if not paths:
        return base
    # A matching comment or declaration can precede its implementation.
    # Rescore only the four leading slots. Leave the rest in keyword order.
    def adjusted(i):
        prev = scores[i - 1] if i and paths[i] == paths[i - 1] else 0
        return (-(scores[i] + 0.25 * prev), i)
    top = heapq.nsmallest(4, range(n), key=adjusted)
    if matched:
        top = [i for i in top if adjusted(i)[0] < 0]
    return top + [i for i in base if i not in top]


class KeywordTable:
    """Keywords for changing selections from fixed docs. doc(p) gives doc number p, which is tokenised once, when
    first selected. No query is kept."""

    def __init__(self, doc, k1=1.5, b=0.75, tokens=words):
        self.doc, self.k1, self.b, self.tokens = doc, k1, b, tokens
        self.sizes, self.paths = {}, {}                    # doc number -> its word count, and its path for code_words
        self.places = {}                                   # word -> doc number, count, doc number, count, ...
        self.lock = threading.Lock()

    def _add(self, p):
        doc = self.doc(p)
        counts = Counter(self.tokens(doc))
        for w, f in counts.items():
            places = self.places.get(w)
            if places is None:
                places = self.places[w] = array("I")
            places.extend((p, f))
        if self.tokens is code_words:
            self.paths[p] = doc.partition("\n")[0]
        self.sizes[p] = sum(counts.values())

    def order(self, query, picked):
        """Exactly Keywords([doc(p) for p in picked]).order(query): the same sums in the same order."""
        terms, slot, n = sorted(set(self.tokens(query))), {p: i for i, p in enumerate(picked)}, len(picked)
        scores = [0.0] * n
        with self.lock:
            for p in picked:
                if p not in self.sizes:
                    self._add(p)
            sizes = [self.sizes[p] for p in picked]
            avg = (sum(sizes) / n if n else 0) or 1.0      # 0 only when no doc has a word, so nothing is scored
            norms = [self.k1 * (1 - self.b + self.b * size / avg) for size in sizes]
            for w in terms:
                pairs = iter(self.places.get(w, ()))
                hits = [(slot[p], f) for p, f in zip(pairs, pairs) if p in slot]
                if not hits:
                    continue
                idf = math.log(1 + (n - len(hits) + 0.5) / (len(hits) + 0.5))
                for i, f in hits:
                    scores[i] += idf * f * (self.k1 + 1) / (f + norms[i])
            paths = [self.paths[p] for p in picked] if self.tokens is code_words else []
        return by_score(scores, paths)


def fuse(*orders, k=60, count=0):
    """Reciprocal rank fusion: a chunk ranked high by both methods beats one ranked top by a single method.
    With count, the chunks 0 to count - 1 that an order leaves out are tied after the rest and share the middle rank."""
    score = Counter()
    for order in orders:
        for rank, i in enumerate(order):
            score[int(i)] += 1.0 / (k + rank)
        if len(order) < count:
            for i in set(range(count)).difference(order):
                score[i] += 1.0 / (k + (len(order) + count - 1) / 2)
    return sorted(score, key=lambda i: (-score[i], i))


# ---- meaning (optional: numpy, onnxruntime, tokenizers and a model folder) -------------------------------------

def model_dir(given=None):
    d = given or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
    if d is None:                             # no home folder: the default is named for the message and never looked in
        return Path("~", ".cache", "prefetch", "bge-small-en-v1.5"), None
    d = Path(os.path.expanduser(d))
    onnx = next((p for p in (d / "onnx" / "model.onnx", d / "model.onnx") if p.is_file()), None)
    return (d, onnx) if onnx and (d / "tokenizer.json").is_file() else (d, None)


def default_models():
    """[(folder, pooling)] when no --model-dir is given: PREFETCH_MODEL_DIR alone if set, else each default model
    installed in one of MODEL_PLACES (both when both are there), else [(None, "cls")], which falls back to keywords."""
    env = os.environ.get(MODEL_ENV)
    if env:
        return [(env[:-5], "mean") if env.endswith("@mean") else (env, "cls")]
    found = []
    for names, pool in DEFAULT_MODELS:
        d = next((place / n for n in names for place in MODEL_PLACES if model_dir(place / n)[1]), None)
        if d:
            found.append((str(d), pool))
    return found or [(None, "cls")]


def missing_parts(given=None):
    """What stands between this machine and meaning ranking: an empty list means it can run."""
    import importlib.util
    lacking = [m for m in ("numpy", "onnxruntime", "tokenizers") if importlib.util.find_spec(m) is None]
    d, onnx = model_dir(given)
    if onnx is None:
        lacking.append(f"a model in {d} (model.onnx and tokenizer.json)")
    return lacking


def devices():
    """The devices this onnxruntime build can use, as names for --device."""
    import onnxruntime as ort
    have = ort.get_available_providers()
    out = ["cpu"]
    if "CUDAExecutionProvider" in have:
        out.append("cuda")
    if sys.platform == "win32" and "DmlExecutionProvider" in have:
        out += [f"dml:{i}" for i in range(4)]
    return out


def budget_for(batch):
    """Tokens in one card call: --batch counts rows at the full 512 tokens, so batch 16 is 8,192 tokens."""
    return batch * MAX_TOKENS


def plan(lengths, budget):
    """[(bucket length, [chunk numbers])], one item per card call. Each chunk goes to the smallest bucket that
    holds it, and a call holds budget // length rows, so short chunks go many at a time."""
    groups = {}
    for i, n in enumerate(lengths):
        groups.setdefault(next((b for b in BUCKETS if n <= b), MAX_TOKENS), []).append(i)
    out = []
    for length in sorted(groups):
        rows = max(1, budget // length)
        out += [(length, groups[length][s:s + rows]) for s in range(0, len(groups[length]), rows)]
    return out


class Embedder:
    def __init__(self, given, device, batch=DEFAULT_BATCH, pool="cls"):
        import numpy as np
        import onnxruntime as ort
        import tokenizers
        from tokenizers import Tokenizer
        self.np, self.batch, self.pool, self.budget = np, batch, pool, budget_for(batch)
        d, onnx = model_dir(given)
        self.tok = Tokenizer.from_file(str(d / "tokenizer.json"))
        self.tok.no_padding()
        self.tok.enable_truncation(MAX_TOKENS)
        self.pad = self.tok.token_to_id("[PAD]") or self.tok.token_to_id("<pad>") or 0
        so = ort.SessionOptions()
        so.enable_mem_pattern = False
        so.log_severity_level = 3
        if device == "cpu":
            prov = ["CPUExecutionProvider"]
        elif device == "cuda":
            prov = ["CUDAExecutionProvider", "CPUExecutionProvider"]
        else:
            prov = [("DmlExecutionProvider", {"device_id": int(device.split(":")[1])}), "CPUExecutionProvider"]
        with quiet():
            self.sess = ort.InferenceSession(str(onnx), so, providers=prov)
        self.inputs = [i.name for i in self.sess.get_inputs()]
        self.device, self.folder, self.onnx = device, d, onnx
        self.runtime = f"{ort.__version__} {tokenizers.__version__}"
        self.fell_back = device != "cpu" and self.sess.get_providers()[0] == "CPUExecutionProvider"

    def embed(self, texts):
        np = self.np
        ids = [e.ids for e in self.tok.encode_batch(list(texts))]
        out = None
        for length, where in plan([len(r) for r in ids], self.budget):
            # On a card every call of a length is full: each shape compiles once. The processor would only do idle work.
            rows = len(where) if self.device == "cpu" else max(1, self.budget // length)
            arr = np.full((rows, length), self.pad, dtype=np.int64)
            mask = np.zeros((rows, length), dtype=np.int64)
            for r, i in enumerate(where):
                arr[r, :len(ids[i])] = ids[i]
                mask[r, :len(ids[i])] = 1
            mask[len(where):, 0] = 1                          # an empty row still needs one token to attend to
            feed = {"input_ids": arr, "attention_mask": mask, "token_type_ids": np.zeros_like(arr)}
            hidden = self.sess.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
            if self.pool == "cls":
                vec = hidden[:, 0, :]
            else:
                m = mask[:, :, None].astype(np.float32)
                vec = (hidden * m).sum(1) / np.maximum(m.sum(1), 1)
            vec = (vec / np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-9))[:len(where)]
            if out is None:
                out = np.zeros((len(ids), vec.shape[1]), dtype=np.float32)
            out[where] = vec
        return out

    def identity(self):
        """Everything besides the text that decides a vector, for VectorCache. The tokenizer and every file
        beside the model count by content, so a replaced model never gets the old one's vectors. One that cannot be read
        counts by size and modification time."""
        parts = [self.pool, self.device, self.batch, self.runtime, MAX_TOKENS, BUCKETS]
        for path in sorted({self.folder / "tokenizer.json", *self.onnx.parent.iterdir()}):
            if (not path.is_file() or path.name == CHOICE_FILE or path.name == ".DS_Store" or path.name.startswith("._")
                    or re.search(r"\.[0-9]+(\.[0-9a-f]+)?\.tmp$", path.name)):   # a file another run is still writing
                continue
            digest = hashlib.sha256()             # of every file: an ONNX model may keep its weights in a file of any name
            try:
                with open(path, "rb") as fh:
                    while block := fh.read(1 << 20):
                        digest.update(block)
                parts.append((path.name, digest.hexdigest()))
            except OSError:                       # a file beside the model that this user cannot open must not lose the model
                try:
                    st = path.stat()
                except FileNotFoundError:         # another run removed it since it was listed
                    continue
                parts.append((path.name, st.st_size, st.st_mtime_ns))
        return repr(parts)


def replace_file(tmp, path):
    for left in range(19, -1, -1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:               # on Windows another run or a virus scanner may hold it for a moment
            if not left or os.name != "nt":      # anywhere else the refusal is permanent
                raise
            time.sleep(0.05)


class VectorCache:
    """Vectors of earlier runs, one .npz file in `folder` for each model, its settings and the library versions; files
    of earlier combinations are not removed. A file holds a digest of each embedded text and its vector as
    float32, unrounded. No project text or path is stored. The digest covers the whole text a model sees, path
    included. file_chunks' hash does not, so it would give a copied or moved file the vector of another path.
    A run that finds nothing makes the very call an uncached run makes, and one that finds everything gets those same
    vectors back. After an edit the new chunks go in a smaller call, where a card may round the last digits otherwise."""
    KEEP = 50_000                             # most vectors in a file, unless one project alone has more
    STALE = 3600                              # seconds after which another run's temporary file counts as left behind

    def __init__(self, folder):
        self.folder, self.embedded, self.reused, self.unsaved = Path(folder), 0, 0, ""

    def load(self, path):
        import numpy as np
        try:
            with np.load(path, allow_pickle=False) as f:      # a damaged file fails its zip checksum
                keys, vecs = f["keys"], f["vecs"]
            if keys.shape == (len(vecs), 16) and keys.dtype == np.uint8 and vecs.ndim == 2 and vecs.dtype == np.float32:
                return {k.tobytes(): v for k, v in zip(keys, vecs)}
        except Exception:                     # none yet, or damaged: everything is embedded again
            pass
        return {}

    def embed(self, embedder, docs):
        import numpy as np
        path = self.folder / (hashlib.blake2b(embedder.identity().encode("utf-8"), digest_size=16).hexdigest() + ".npz")
        kept = self.load(path)
        keys = [hashlib.blake2b(d.encode("utf-8", "surrogatepass"), digest_size=16).digest() for d in docs]
        new = [i for i, k in enumerate(keys) if k not in kept]
        self.embedded += len(new)
        self.reused += len(docs) - len(new)
        if new:
            kept.update(zip([keys[i] for i in new], embedder.embed([docs[i] for i in new])))
            self.save(path, kept, keys)
        return np.stack([kept[k] for k in keys])

    def save(self, path, kept, keys):
        """Least recently used first, so those go when there are more than KEEP. A run that embeds nothing new does not
        save, so its use of a vector does not count."""
        import numpy as np
        used = dict.fromkeys(keys)
        spare = [k for k in kept if k not in used]
        order = spare[max(0, len(spare) + len(used) - self.KEEP):] + list(used)
        for old in path.parent.glob("*.tmp"):  # left by a run that was killed, which runs no finally
            with contextlib.suppress(OSError):
                if re.fullmatch(r"[0-9a-f]{32}\.[0-9]+(\.[0-9a-f]{16})?\.tmp", old.name) and time.time() - old.stat().st_mtime > self.STALE:
                    old.unlink()
        tmp = path.with_suffix(f".{os.getpid()}.{os.urandom(8).hex()}.tmp")   # a PID repeats across containers and hosts
        try:
            with open(tmp, "wb") as fh:
                np.savez(fh, keys=np.frombuffer(b"".join(order), np.uint8).reshape(-1, 16),
                         vecs=np.stack([kept[k] for k in order]).astype(np.float32))
            replace_file(tmp, path)
        except OSError as exc:
            self.unsaved = f"the vector cache was not saved: {type(exc).__name__}"
        finally:                              # also when the run is interrupted
            with contextlib.suppress(OSError):
                tmp.unlink()


PROBE_BATCH = 4
CHOICE_FILE = "prefetch-device.json"


@contextlib.contextmanager
def quiet():
    """ONNX writes provider diagnostics to stdout as well as stderr. Keep CLI JSON clean."""
    with open(os.devnull, "w", encoding="utf-8") as sink:
        sys.stdout.flush()
        sys.stderr.flush()
        saved = {}
        try:
            for fd in (1, 2):
                saved[fd] = os.dup(fd)
                os.dup2(sink.fileno(), fd)
            with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                yield
        finally:
            for fd, old in saved.items():
                os.dup2(old, fd)
                os.close(old)


def time_device(given, device, pool):
    """Chunks a second on one device, or None when the device cannot run the model."""
    # Enough rows to fill every card call in any bucket, so each device is timed on the same rows it is credited with.
    sample = ["def example(value):\n    return value + 1\n" * 12] * (budget_for(PROBE_BATCH) // BUCKETS[0])
    try:
        with quiet():
            e = Embedder(given, device, PROBE_BATCH, pool)
            if e.fell_back:
                return None
            e.embed(sample)                   # load and compile
            t = time.perf_counter()               # time.time() steps about 15.6 ms on Windows before Python 3.13
            e.embed(sample)
        return round(len(sample) / max(time.perf_counter() - t, 1e-6), 1)
    except Exception:                         # no such device, or a model the device cannot run
        return None


def choice_files(given):
    """Where the device choice is kept: beside the model, and for a model folder that cannot be written, per user."""
    d = model_dir(given)[0]
    name = hashlib.blake2b(os.path.abspath(d).encode("utf-8", "surrogatepass"), digest_size=10).hexdigest()
    try:
        return d / CHOICE_FILE, Path.home() / ".cache" / "prefetch" / "devices" / f"{name}-{CHOICE_FILE}"
    except (RuntimeError, KeyError):          # no home folder: beside the model or nowhere
        return (d / CHOICE_FILE,)


DEVICE_ENV = "PREFETCH_DEVICE"             # the user's own choice in place of auto, for every script that ranks or indexes
BUSY = 40                                 # per cent: a card this busy three times running is in use by another program
RETRY = 86_400                            # seconds before a card that failed is tried again
load_seen = None                          # (when, load): two models chosen together ask the card once
busy_note = ""                            # why the last automatic choice was the processor, or empty


def card_load():
    """How busy the NVIDIA card is in per cent, or None when this machine cannot say. The lowest of three readings, so
    a moment's work does not count; a quiet card needs only one."""
    lowest = None
    for reading in range(3):
        try:
            done = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                                  capture_output=True, text=True, timeout=5)
            now = max(int(line) for line in done.stdout.split("\n") if line.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            return lowest
        lowest = now if lowest is None else min(lowest, now)
        if lowest < BUSY:
            break
        if reading < 2:
            time.sleep(0.25)
    return lowest


def spare_card(choice):
    """The chosen device, or the processor for this run when the card is busy with something else, such as a game."""
    global busy_note, load_seen
    if choice == "cpu":
        busy_note = ""
        return choice
    fresh = load_seen is None or time.monotonic() - load_seen[0] > 5
    if fresh:
        load_seen = time.monotonic(), card_load()
    load, busy_note = load_seen[1], ""
    if load is not None and load >= BUSY:
        busy_note = f"the graphics card is {load}% busy with another program, so this run used the processor; {DEVICE_ENV}={choice} uses the card anyway"
        if fresh:
            print(busy_note, file=sys.stderr, flush=True)
        return "cpu"
    return choice


def fastest(given, pool, fresh=False):
    """(device name, {device: chunks a second}) over every device that works. A laptop often lists its built-in
    graphics chip before its real card, so the choice is made by timing, not by order. The answer is kept beside
    the model, or per user when the model folder cannot be written, so only the first run pays for the timing;
    --probe times again. A card that failed is tried again after a day. A card busy with another program is left alone
    for this run, and is not timed then, or it would be remembered as slow."""
    global busy_note
    own = os.environ.get(DEVICE_ENV, "").strip()
    if own and own != "auto" and not fresh:
        busy_note = ""
        return own, {}
    import onnxruntime as ort
    keeps, have = choice_files(given), devices()
    for keep in () if fresh else reversed(keeps):     # the user's own file first: it exists only where the shared one could not be written
        try:
            saved = json.loads(keep.read_text(encoding="utf-8"))
            # The runtime packages share version numbers, so a new list of devices is the sign that another one is installed.
            if (isinstance(saved, dict) and saved.get("runtime") == ort.__version__ and saved.get("devices") == have
                    and saved.get("fastest") in have):
                speeds = saved.get("chunks_per_second", {})
                failed = saved["fastest"] == "cpu" and any(d not in speeds for d in have)
                if not failed or time.time() - keep.stat().st_mtime < RETRY:
                    return spare_card(saved["fastest"]), speeds
        except (OSError, ValueError):
            pass
    card = next((d for d in have if d != "cpu"), "cpu")
    if not fresh and spare_card(card) != card:
        return "cpu", {}
    speeds = {}
    for d in have:
        s = time_device(given, d, pool)   # None is also a chip that cannot run the model, so the ones after it are still timed
        if s is not None:
            speeds[d] = s
    if not speeds:                            # not even the processor: no choice to keep, so the next run times again
        return "cpu", speeds
    best = max(speeds, key=speeds.get)
    for keep in keeps:
        try:
            if keep is not keeps[0]:
                keep.parent.mkdir(parents=True, exist_ok=True)
            keep.write_text(json.dumps({"runtime": ort.__version__, "devices": have, "fastest": best, "chunks_per_second": speeds}),
                            encoding="utf-8")
            for old in keeps[keeps.index(keep) + 1:]:
                with contextlib.suppress(OSError):
                    old.unlink()              # it would be read first and hide this newer choice
            break
        except OSError:                       # a model folder this user cannot write: keep it per user instead
            pass
    return best, speeds


# ---- the job --------------------------------------------------------------------------------------------------

def rank(kw, text, vecs, queries, count):
    """vecs and queries: for each model, the vectors of the chunks and of the report."""
    if not vecs:
        return kw.order(text)
    meaning = []
    for v, q in zip(vecs, queries):
        # one product per model, not one row and one product per chunk, unless the rows came as a plain list
        scores = [float(x @ q) for x in v] if isinstance(v, list) else (v @ q).tolist()
        meaning.append(sorted(range(count), key=lambda i: (-scores[i], i)))
    return fuse(kw.order(text, matched=True), *meaning, count=count)


NO_FIT = "report and code do not fit, shorten the report or increase --max-bytes"


def packet_plan(first, text, max_bytes, wide_bytes):
    """(the packet's head, [(path, byte limit)]), or ValueError when no ranking could give this report a packet."""
    head = f"{MARKER}\nA script chose this code for the report below; the files themselves are the truth.\n\n# The report\n\n{text}\n\n"
    targets = [(first, max_bytes)] + ([(first.parent / "wide" / first.name, wide_bytes)] if wide_bytes else [])
    blocked = next((str(p) for p, _ in targets if p.exists() and not code_packet.is_packet(p, MARKER)), None)
    if blocked:
        raise ValueError(f"{blocked} exists and is not a meaning packet; not replaced")
    if len((head + HEADING).encode("utf-8")) >= max_bytes:
        raise ValueError(NO_FIT)
    return head, targets


def write_packets(first, text, selected, count, max_bytes, wide_bytes):
    head, targets = packet_plan(first, text, max_bytes, wide_bytes)
    from itertools import tee
    bodies = [render(chunks, limit, head, text) for (_, limit), chunks in zip(targets, tee(selected, len(targets)))]
    if not all(bodies):
        raise ValueError(NO_FIT)
    ready = []
    try:
        for (path, _), body in zip(targets, bodies):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"packet.{os.getpid()}.tmp")
            ready.append((tmp, path))
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
        done = []
        try:
            for tmp, path in reversed(ready):     # the main packet last, so a failed row leaves no new one
                old = path.read_bytes() if path.exists() else None
                done.append((tmp, path, old))     # first: an interrupt just after the replacement is put back too
                replace_file(tmp, path)
        except BaseException:                     # nor a new wide packet beside the old main one: put those back
            for tmp, path, old in done:
                with contextlib.suppress(OSError):
                    if old is None:
                        path.unlink()
                    else:
                        tmp.write_bytes(old)
                        replace_file(tmp, path)
            raise
    finally:
        for tmp, _ in ready:
            with contextlib.suppress(OSError):
                tmp.unlink()
    return {"ok": True, "out": str(targets[0][0]), "bytes": len(bodies[0].encode("utf-8")),
            "chunks_in_project": count}


def drop_stale(rows, out_dir):
    """Remove the packets an earlier run left for the reports that failed in this one, so nothing reads an old packet
    as the current one. A file that is not a meaning packet is left alone."""
    for row in rows:
        if row["ok"]:
            continue
        for path in (out_dir / row["report"], out_dir / "wide" / row["report"]):
            with contextlib.suppress(OSError):
                if path.is_file() and code_packet.is_packet(path, MARKER):
                    path.unlink()


def note_old_wide(rows, out_dir):
    """For a run that writes no wide packets: say in the row when an earlier run's wide packet is still there. It is
    not removed, since it may still be wanted. A file that is not a meaning packet, or cannot be read, gets no note."""
    for row in rows:
        path = out_dir / "wide" / row["report"]
        with contextlib.suppress(OSError, ValueError):
            if row["ok"] and path.is_file() and code_packet.is_packet(path, MARKER):
                left = f"a wide packet of an earlier run was left and may be out of date: {path}"
                row["note"] = "; ".join(x for x in (row.get("note"), left) if x)


def build_all(root, reports, out_dir, max_bytes, wide_bytes, embedders=None, note="", code_first=False, cache=None):
    """embedders: none, one, or several models; each adds one ranking to the merge. The project is embedded when the
    first report that can get a packet needs it, or never. cache: a VectorCache of earlier runs' vectors. A model that
    fails while it runs is left out from then on, with a note, as one that does not load is."""
    top = Path(root).resolve()
    cs = chunks(root, code_first, {p.relative_to(top).as_posix() for p in (Path(r).resolve() for r in reports) if p.is_relative_to(top)},
                reports)
    docs = [as_doc(c) for c in cs]
    kw = Keywords(docs, tokens=code_words if code_first else words)
    embedders = [] if not embedders or not docs else list(embedders) if isinstance(embedders, (list, tuple)) else [embedders]
    vecs = None
    rows = []

    def ranking():
        return {"method": "keywords+meaning" if embedders else "keywords", "ran_on": embedders[0].device if embedders else "cpu",
                "models": len(embedders)} | ({"note": note} if note else {})

    def matches(text):
        return any(w in kw.df for w in kw.tokens(text) if w not in QUESTION_WORDS)

    def each_model(job):
        """job(embedder) for each model still in use; one that raises is dropped."""
        nonlocal note
        out = []
        for e in list(embedders):
            try:
                out.append(job(e))
            except Exception as exc:
                if vecs:
                    del vecs[len(out)]
                embedders.remove(e)
                note = "; ".join(x for x in (note, f"a model failed on {e.device}: {type(exc).__name__}") if x)
        return out
    for index, report in enumerate(reports):
        row = {"index": index, "report": report.name, "ok": False} | ranking()
        try:
            text = code_packet.decode(report.read_bytes())[0].strip()
        except OSError as exc:
            rows.append(row | {"error": str(exc)})
            continue
        if not text or not cs:
            why = "no implementation files, retry without --code-first" if code_first else "the project has no code or prose files"
            rows.append(row | {"error": "the report is empty" if not text else why})
            continue
        # Keywords alone and no word of the report in the project: chunk order would be unrelated code.
        no_match = {"no_match": True, "error": "no matching implementation keywords, supply a symbol or retry without --code-first"
                    if code_first else "no matching keywords in the project, supply a symbol or a word from the code"}
        if not embedders and not matches(text):
            rows.append(row | no_match)
            continue
        try:
            packet_plan(out_dir / report.name, text, max_bytes, wide_bytes)
        except (OSError, ValueError) as exc:
            rows.append(row | {"error": str(exc)})
            continue
        if vecs is None:
            vecs = each_model(lambda e: cache.embed(e, docs) if cache else e.embed(docs))
        queries = each_model(lambda e: e.embed([text])[0])
        row |= ranking()
        if not embedders and not matches(text):
            rows.append(row | no_match)
            continue
        order = rank(kw, text, vecs, queries, len(cs))
        try:
            selected = (cs[i] for i in order)
            if code_first:
                selected = compact(selected)
            rows.append(row | write_packets(out_dir / report.name, text, selected, len(cs), max_bytes, wide_bytes))
        except (OSError, ValueError) as exc:
            rows.append(row | {"error": str(exc)})
    drop_stale(rows, out_dir)
    if not wide_bytes:
        note_old_wide(rows, out_dir)
    if cache:
        for row in rows:
            row["vectors"] = {"embedded": cache.embedded, "reused": cache.reused}
            if cache.unsaved:
                row["note"] = "; ".join(x for x in (row.get("note"), cache.unsaved) if x)
    return rows


def ask_holder(live_index, path, payload):
    """bridge.call, with its exits and its printing turned into a ValueError that never carries the token."""
    import bridge
    import io
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            out = bridge.call(live_index, path, payload)
    except SystemExit as exc:
        raise ValueError("the holder refused the request; an older holder must be restarted" if exc.code == 4
                         else "the index is not live: its holder does not answer") from None
    except Exception as exc:
        raise ValueError(f"LIVE.json or the holder's answer is broken: {type(exc).__name__}") from None
    if not isinstance(out, dict):
        raise ValueError("the holder's answer is broken: not an object")
    return out


def live_chunks(out):
    """The holder's chunks as render takes them, or ValueError when any part is malformed."""
    cs, searched = out.get("chunks"), out.get("searched")
    if not isinstance(cs, list) or type(searched) is not int or bool(cs) != (searched > 0) or not all(
            isinstance(c, list) and [type(x) for x in c] == [str, int, int, str] and c[0] and 1 <= c[1] <= c[2]
            and len(c[3].split("\n")) <= c[2] - c[1] + 1 for c in cs):
        raise ValueError("the holder's answer is broken: malformed chunks")
    return cs, searched


def live_batches(reports, most):
    """The reports read in order, as lists of (index, text or the error that stopped it). A list holds at most
    `most` reports and BATCH_BYTES of text; a report larger than that is alone in its list."""
    batch, size = [], 0
    for index, report in enumerate(reports):
        cost = 0
        try:
            text = code_packet.decode(report.read_bytes())[0].strip()
            if not text:
                raise ValueError("the report is empty")
            cost = len(json.dumps(text)) + 2
        except (OSError, ValueError) as exc:
            text = exc
        if batch and (len(batch) >= most or size + cost > BATCH_BYTES):
            yield batch
            batch, size = [], 0
        batch.append((index, text))
        size += cost
    if batch:
        yield batch


def ask_many(live_index, texts, options):
    """(the holder's answers for the first of these texts, whether to batch again). No answers means the first text
    must be asked alone through /chunks, where its own error shows."""
    try:
        answers = ask_holder(live_index, "/chunks-many", {"reports": texts, **options}).get("answers")
    except ValueError:
        return [], False
    if not isinstance(answers, list) or len(answers) > len(texts) or not all(isinstance(x, dict) for x in answers):
        return [], False
    return answers, True


def build_live(root, live_index, reports, out_dir, max_bytes, wide_bytes, code_first=False):
    """build_all's rows, ranked by the holder of live_index. ValueError when it is not live or holds another root."""
    from count import bind_root
    bound = bind_root(root, live_index, create=False)
    try:
        live = json.loads((Path(live_index) / "LIVE.json").read_text(encoding="utf-8"))
        held_root, card = Path(live["root"]), live.get("card")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("the index is not live: no usable LIVE.json") from None
    try:                                                   # the file system compares, so another spelling of the folder passes
        same = held_root == bound or held_root.samefile(bound)
    except (OSError, ValueError):
        same = False
    if not same:
        raise ValueError("the live holder belongs to another root")
    fresh = ask_holder(live_index, "/refresh", {})
    if fresh.get("already_refreshing"):
        raise ValueError("the holder is in the middle of a refresh; try again when it ends")
    if "changed_files" not in fresh:
        raise ValueError("the holder's answer is broken: no refresh result")
    most = fresh.get("batch_reports")                      # an older holder does not send it: one report a request
    most = min(most, BATCH_REPORTS) if type(most) is int and most > 0 else 1
    # The holder has indexed the reports inside the root. Their chunks are dropped below, as build_all skips them,
    # so ask for the room they could have taken.
    top = Path(root).resolve()
    own, own_files = set(), identities(reports)
    for p in (Path(r).resolve() for r in reports):
        if p.is_relative_to(top):
            own.add(p.relative_to(top).as_posix())
        else:
            with contextlib.suppress(OSError):
                if inside(p, top):                         # the root in another spelling: top / the whole path is that path
                    own.add(p.as_posix())
    spare = 0
    for rel in own:
        with contextlib.suppress(OSError):
            spare += sum(len(body.encode("utf-8", "replace")) + 8 * (b - a + 1) + len(rel.encode("utf-8")) + 40
                         for a, b, body, _ in file_chunks(code_packet.decode((top / rel).read_bytes())[0]))
    options = {"max_bytes": max(max_bytes, wide_bytes) + min(spare, BATCH_BYTES), "code_first": code_first}
    rows, batching = [], most > 1
    for batch in live_batches(reports, most):
        waiting, answers = [text for _, text in batch if isinstance(text, str)], []
        for index, text in batch:
            report = reports[index]
            row = {"index": index, "report": report.name, "ok": False, "method": "keywords+meaning", "ran_on": card, "models": 1}
            try:
                if not isinstance(text, str):
                    raise text
                if not answers and batching and len(waiting) > 1:
                    answers, batching = ask_many(live_index, waiting, options)
                waiting.pop(0)
                out = answers.pop(0) if answers else ask_holder(live_index, "/chunks", {"report": text, **options})
                cs, searched = live_chunks(out)
                mine = own | {rel for rel in {c[0] for c in cs} if own_files & identities([top / rel])}
                cs = [c for c in cs if c[0] not in mine]
                if not cs:
                    raise ValueError("no implementation files, retry without --code-first" if code_first
                                     else "the project has no code or prose files")
                row["ran_on"] = out.get("ran_on", card)
                rows.append(row | write_packets(out_dir / report.name, text, cs, searched, max_bytes, wide_bytes))
            except (OSError, ValueError) as exc:
                rows.append(row | {"error": str(exc)})
    drop_stale(rows, out_dir)
    if not wide_bytes:
        note_old_wide(rows, out_dir)
    return rows


def finish(rows, jsonl):
    print("\n".join(json.dumps(r) for r in rows) if jsonl else json.dumps(rows, indent=1))
    return 0 if all(r["ok"] for r in rows) else 1


def will_use(models):
    """What a build with these models will merge: each folder that can run, or 'keywords only'."""
    ready = [f"{model_dir(d)[0]} ({pool})" for d, pool in models if not missing_parts(d)]
    return ready or "keywords only"


def probe(given, pool, use=None):
    lacking = missing_parts(given)
    out = {"model_dir": str(model_dir(given)[0]), "missing": lacking, "will_use": use or will_use([(given, pool)]), "batch_sizes": BATCHES,
           "example": "On one laptop (8 GB graphics card, 16 logical processors) a 33-million-parameter model ran at 95 chunks a "
                      "second on the card against 10 on the processor. Batch 16 used about 1 GB of the card's memory. Loading "
                      "three models at batch 32 used 6.3 GB and ran well; batch 64 filled all 8 GB and stalled."}
    if lacking:
        out["method"] = "keywords"
        out["to_enable_meaning"] = "pip install numpy onnxruntime-directml tokenizers (Windows, any graphics card) or onnxruntime-gpu " \
                                   "(NVIDIA with CUDA), then put an ONNX embedding model with its tokenizer.json in the model folder."
        if sys.platform != "win32":           # onnxruntime-directml has wheels for Windows only
            out["to_enable_meaning"] = "python3 -m pip install numpy onnxruntime tokenizers (runs on the processor), or onnxruntime-gpu in " \
                                       "place of onnxruntime (Linux, NVIDIA with CUDA), in a virtual environment when the system Python " \
                                       "refuses pip, then put an ONNX embedding model with its tokenizer.json in the model folder."
        return out
    best, speeds = fastest(given, pool, fresh=True)
    out |= {"method": "keywords+meaning", "chunks_per_second": speeds, "fastest": best}
    return out


def inside(folder, root):
    """Is folder, which need not exist yet, root itself or below it? Links are followed. The file system compares the
    folders, so another letter case or spelling of the same path does not matter."""
    folder = (Path.cwd() / folder).resolve()  # before Python 3.10 Windows may leave a missing relative path relative
    return any(p.exists() and p.samefile(root) for p in (folder, *folder.parents))


def packet_name(report):
    """A report's name as the packet folder may compare it: without letter case, and on macOS in one Unicode form."""
    return (unicodedata.normalize("NFC", report.name) if sys.platform == "darwin" else report.name).casefold()


def add_reports(reports, folder):
    """Add the folder's reports to the list. Returns why the folder could not be listed, or an empty string."""
    reports += sorted(p for p in folder.glob("*.md") if not p.name.startswith("._") and not os.path.isdir(p))
    # Outside Windows glob passes over .MD. Add those whose name is still free, so none makes the run be refused.
    taken = {packet_name(p) for p in reports}
    try:
        others = sorted(p for p in folder.iterdir()
                        if p.suffix.lower() == ".md" and not p.name.startswith("._") and not os.path.isdir(p))
    except OSError as exc:                    # glob hides this
        return f"cannot list --reports-dir: {exc}"
    for p in others:
        if packet_name(p) not in taken:
            taken.add(packet_name(p))
            reports.append(p)
    return ""


def load_models(models, wanted="auto", batch=DEFAULT_BATCH):
    """(embedders, a note on any that are missing or did not load) for [(folder, pooling)]. An empty list means keywords."""
    embedders, notes, lacked = [], [], []
    for given, pool in models:
        lacking = missing_parts(given)
        if lacking:                           # this model is left out; any other still runs
            lacked.append(lacking)
            continue
        try:
            device = fastest(given, pool)[0] if wanted == "auto" else wanted
            if wanted == "auto" and busy_note and busy_note not in notes:
                notes.append(busy_note)
        except Exception as exc:              # the runtime is installed but does not load: any other model or keywords still run
            notes.append(f"a model did not load: {type(exc).__name__}")
            continue
        if device.startswith("dml:") and sys.platform != "win32":
            fallback = "cuda" if "cuda" in devices() else "cpu"
            notes.append(f"{device} works only on Windows. Using {fallback}.")
            device = fallback
        try:
            e = Embedder(given, device, batch, pool)
            if e.fell_back:
                notes.append(f"{device} fell back to cpu")
                e.device = "cpu"
            embedders.append(e)
        except Exception as exc:
            notes.append(f"a model did not load on {device}: {type(exc).__name__}")
    if lacked:
        notes.insert(0, ("keywords only; meaning ranking needs: " if not embedders else "a model was left out; it needs: ")
                     + ", ".join(dict.fromkeys(x for one in lacked for x in one)))
    elif notes and not embedders:             # every model had its parts and none loaded
        notes.insert(0, "keywords only")
    return embedders, "; ".join(notes)


def best_places(root, text, most=3, skip_files=(), keywords_only=False):
    """([(relative path, line)], how they were found): where the code a plain-language text is about probably is. The
    same ranking as a meaning packet: keywords, merged with the local models on the fastest device when there are any."""
    cs = chunks(root, code_first=True, skip_files=skip_files)
    docs = [as_doc(c) for c in cs]
    kw = Keywords(docs, tokens=code_words)
    embedders, note = load_models(default_models()) if docs and not keywords_only else ([], "")
    vecs, queries = [], []
    for e in list(embedders):
        try:
            pair = e.embed(docs), e.embed([text])[0]
        except Exception as exc:                  # as in build_all: a model that fails is left out
            embedders.remove(e)
            note = f"a model failed on {e.device}: {type(exc).__name__}"
        else:
            vecs.append(pair[0])
            queries.append(pair[1])
    if not embedders and not any(w in kw.df for w in kw.tokens(text)):
        return [], "keywords"
    terms, places = set(code_words(text)), []
    for i in rank(kw, text, vecs, queries, len(cs)) if embedders else kw.order(text, matched=True):
        rel, a, _, body = cs[i]
        lines = body.split("\n")
        line = a + max(range(len(lines)), key=lambda n: len(terms.intersection(code_words(lines[n]))))
        if not any(rel == r and abs(line - n) < CHUNK for r, n in places):
            places.append((rel, line))
        if len(places) >= most:
            break
    return places, f"by meaning and keywords on {embedders[0].device}" if embedders else "by keywords alone" + (f"; {note}" if note else "")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build meaning packets: the code each plain-language report is about.")
    ap.add_argument("--root", help="The project folder. Nothing outside it is read.")
    ap.add_argument("--reports-dir", help="A folder of reports, one *.md each (the suffix in any letter case).")
    ap.add_argument("--report", action="append", default=[], help="One report file; repeat for more.")
    ap.add_argument("--out-dir", help="Where the packets go: <out-dir>/<report name>.")
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help=f"A packet's size limit (default {DEFAULT_MAX_BYTES:,}).")
    ap.add_argument("--wide-bytes", type=int, default=0, help="Also write a larger packet per report in <out-dir>/wide, for a second pass.")
    ap.add_argument("--model-dir", action="append", help=f"An embedding model's folder (default: ${MODEL_ENV}, else bge-small and jina code, each when found "
                    f"in {' or '.join(str(p) for p in MODEL_PLACES) or '$' + MODEL_PLACES_ENV}). "
                    "Repeat it to merge the rankings of several models; add @mean to a folder whose model needs mean pooling.")
    ap.add_argument("--device", default="auto", help="auto (time each device and use the fastest), cpu, cuda, or dml:N.")
    ap.add_argument("--batch", default=str(DEFAULT_BATCH), help="Chunks of 512 tokens embedded at once: a number, or low, middle or upper (8, 16, 32). "
                    "Shorter chunks go more at a time in the same tokens.")
    ap.add_argument("--keywords-only", action="store_true", help="Skip meaning ranking even when it is available.")
    ap.add_argument("--vector-cache", metavar="DIR", help="Keep each model's vectors in this folder, outside the project, and embed only chunks "
                    "that are not there yet. Each row then has vectors: how many were embedded and reused.")
    ap.add_argument("--code-first", action="store_true", help="Implementation questions only. Exclude common docs, tests and config, and match word variants.")
    ap.add_argument("--live-index", metavar="INDEX", help="Rank with the running holder.py of this index, which must belong to --root. "
                    "Refused, with no fallback, when it is not live.")
    ap.add_argument("--probe", action="store_true", help="Say what this machine has and how fast each device is, then stop.")
    ap.add_argument("--jsonl", action="store_true", help="Print each row as one JSON line.")
    a = ap.parse_args(argv)
    if a.live_index and a.probe:
        ap.error("--probe measures devices locally. Use bridge.py status for a live holder.")
    models = [(m[:-5], "mean") if m.endswith("@mean") else (m, "cls") for m in a.model_dir] if a.model_dir else default_models()
    if a.model_dir and not all(d.strip() for d, _ in models):     # it would silently be the default model
        ap.error("--model-dir is empty, perhaps from an unset variable; name a model's folder")
    if a.probe:
        use = will_use(models)
        print(json.dumps([probe(d, pool, use) for d, pool in models] if len(models) > 1 else probe(*models[0], use), indent=1))
        return 0
    batch = BATCHES.get(a.batch) or (int(a.batch) if a.batch.isdecimal() and len(a.batch) < 10 else 0)
    if not a.root or not a.out_dir or not (a.reports_dir or a.report):
        ap.error("give --root, --out-dir and either --reports-dir or --report")
    if not Path(a.root).is_dir():
        ap.error(f"not a folder: {a.root}")
    if not 1 <= batch <= 256 or a.max_bytes < 2000 or (a.wide_bytes and a.wide_bytes <= a.max_bytes):
        ap.error("--batch takes 1 to 256 (or low, middle, upper); --max-bytes at least 2000; --wide-bytes more than --max-bytes")
    reports = [Path(p) for p in a.report]
    unlisted = add_reports(reports, Path(a.reports_dir)) if a.reports_dir else ""
    if not reports:
        ap.error("no reports found" + (f"; {unlisted}" if unlisted else ""))
    if unlisted:
        print(unlisted, file=sys.stderr)
    if len({packet_name(p) for p in reports}) != len(reports):
        ap.error("report names must be distinct so each has its own packet; a difference in letter case alone is not enough")
    if a.vector_cache is not None and (a.live_index is not None or a.keywords_only):
        ap.error("--vector-cache is for meaning ranking in this run; leave it out with --live-index and --keywords-only")
    if a.live_index is not None:
        if a.model_dir or a.keywords_only or a.device != "auto" or batch != DEFAULT_BATCH:
            ap.error("--live-index uses the holder's own model; leave out --model-dir, --device, --batch and --keywords-only")
        try:
            rows = build_live(Path(a.root), a.live_index, reports, Path(a.out_dir), a.max_bytes, a.wide_bytes, a.code_first)
        except (OSError, ValueError) as exc:
            ap.error(str(exc))
        return finish(rows, a.jsonl)
    if not re.fullmatch(r"auto|cpu|cuda|dml:[0-9]+", a.device):
        ap.error(f"--device takes auto, cpu, cuda or dml:N, not {a.device}")
    if a.vector_cache is not None:
        if not a.vector_cache.strip():
            ap.error("--vector-cache is empty, perhaps from an unset variable; name a folder outside the project")
        try:
            if inside(Path(a.vector_cache), Path(a.root)):
                ap.error(f"--vector-cache is inside --root, where private vectors could be committed; use a folder outside the project: {a.vector_cache}")
            Path(a.vector_cache).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            ap.error(f"--vector-cache cannot be used: {exc}")
    embedders, note = load_models([] if a.keywords_only else models, a.device, batch)
    rows = build_all(Path(a.root), reports, Path(a.out_dir), a.max_bytes, a.wide_bytes, embedders, note, a.code_first,
                     VectorCache(a.vector_cache) if a.vector_cache is not None else None)
    return finish(rows, a.jsonl)


if __name__ == "__main__":
    sys.exit(main())
