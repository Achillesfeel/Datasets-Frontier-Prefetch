"""Tests for meaning_packet.py. Offline."""
import contextlib
import fnmatch
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import types
import unicodedata
import unittest
import unittest.mock
import zipfile
from pathlib import Path

import numpy as np
import pytest

import meaning_packet as mp

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


def test_render_survives_surrogate_path():
    rel = "caf\udce9.py"                      # how Python gives a file name that is not valid UTF-8
    body = "\n".join(["value = 1"] * 5)
    out = mp.render([(rel, 1, 5, body)], 10_000)
    assert "### caf?.py lines 1-5" in out and "value = 1" in out
    out.encode("utf-8")
    # The first chunk does not fit whole, so the shortened cut is used; it must be writable too.
    small = mp.render([(rel, 1, 5, body)], len(mp.HEADING) + 70)
    assert "### caf?.py lines 1-2" in small
    small.encode("utf-8")


def test_probe_clock_and_rows(monkeypatch):
    """A coarse time.time() that does not move during the pass, and a device that takes 1/1024 s per row computed.
    Both devices then run at 1024 chunks a second, and the probe must say so for each."""
    clock = {"rows": 0}

    class FakeEmbedder:
        fell_back = False

        def __init__(self, given, device, batch=mp.DEFAULT_BATCH, pool="cls"):
            self.device = device

        def embed(self, texts):
            # By hand: the probe's 4 rows of 512 tokens are 2,048 tokens, a sample chunk is 122 tokens and goes in the
            # 128 bucket, so a card call holds 16 rows; the 32-chunk sample is two full calls, 32 rows on any device.
            clock["rows"] += 32

    fake_time = types.SimpleNamespace(time=lambda: 1000.0, perf_counter=lambda: clock["rows"] / 1024,
                                      sleep=lambda seconds: None)
    monkeypatch.setattr(mp, "time", fake_time)
    monkeypatch.setattr(mp, "Embedder", FakeEmbedder)
    monkeypatch.setattr(mp, "quiet", contextlib.nullcontext)
    assert mp.time_device(None, "cpu", "cls") == 1024.0
    assert mp.time_device(None, "dml:0", "cls") == 1024.0


def test_failing_dml0_does_not_hide_dml1(tmp_path, monkeypatch):
    # dml:0 exists but cannot run the model; dml:1 is the real card; dml:2 and dml:3 do not exist.
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(__version__="0.0-test"))
    monkeypatch.setattr(mp, "devices", lambda: ["cpu", "dml:0", "dml:1", "dml:2", "dml:3"])
    answers = {"cpu": 10.0, "dml:0": None, "dml:1": 95.0, "dml:2": None, "dml:3": None}
    timed = []

    def fake_time(given, device, pool):
        timed.append(device)
        return answers[device]

    monkeypatch.setattr(mp, "time_device", fake_time)
    best, speeds = mp.fastest(str(tmp_path), "cls", fresh=True)
    assert "dml:1" in timed, "dml:1 was never timed after dml:0 failed"
    assert best == "dml:1"
    assert speeds == {"cpu": 10.0, "dml:1": 95.0}
    saved = json.loads((tmp_path / mp.CHOICE_FILE).read_text(encoding="utf-8"))
    assert saved["fastest"] == "dml:1"


class Row(list):
    def __matmul__(self, q):
        return sum(a * b for a, b in zip(self, q))


class Scores(list):
    def tolist(self):
        return list(self)


class Matrix:
    """Stands in for a model's chunk vectors and counts the work rank asks of it."""

    def __init__(self, rows):
        self.rows, self.row_reads, self.products = rows, 0, 0

    def __getitem__(self, i):
        self.row_reads += 1
        return Row(self.rows[i])

    def __matmul__(self, q):
        self.products += 1
        return Scores(sum(a * b for a, b in zip(r, q)) for r in self.rows)


def test_one_product_per_model():
    docs = ["a.py\nalpha", "b.py\nbravo", "c.py\ncharlie"]
    kw = mp.Keywords(docs)
    first = Matrix([[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]])
    second = Matrix([[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]])
    order = mp.rank(kw, "zebra", [first, second], [[0.0, 1.0], [0.0, 1.0]], len(docs))
    assert order == [1, 2, 0]
    # one vectorised product per model, and no per-chunk row read or dot product
    assert (first.products, second.products) == (1, 1)
    assert (first.row_reads, second.row_reads) == (0, 0)


def test_failed_main_replace_restores_wide_packet(tmp_path, monkeypatch):
    first = tmp_path / "PACKETS" / "a.md"
    wide = first.parent / "wide" / "a.md"
    chunks = [("app/gate.py", 1, 2, "def allow(word):\n    return True")]
    mp.write_packets(first, "the old report", chunks, 1, 2000, 4000)
    old_main, old_wide = first.read_bytes(), wide.read_bytes()
    assert b"the old report" in old_wide

    real = mp.replace_file

    def locked(tmp, path):
        if Path(path) == first:
            raise PermissionError("held open by another program")
        real(tmp, path)

    monkeypatch.setattr(mp, "replace_file", locked)
    with pytest.raises(PermissionError):
        mp.write_packets(first, "the new report", chunks, 1, 2000, 4000)

    assert first.read_bytes() == old_main
    # the failed row must not leave a new wide packet beside the old main packet
    assert wide.read_bytes() == old_wide
    assert not list(first.parent.rglob("*.tmp"))


def test_failed_row_leaves_no_old_packet(tmp_path):
    root, reports, out = tmp_path / "proj", tmp_path / "reports", tmp_path / "out"
    (root / "app").mkdir(parents=True)
    (root / "app" / "report.py").write_text(
        "def average(rows):\n    total = sum(r['n'] for r in rows)\n    return total / len(rows)\n",
        encoding="utf-8", newline="\n")
    reports.mkdir()
    (reports / "a.md").write_text("where is the average of rows computed\n", encoding="utf-8")
    argv = ["--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out),
            "--wide-bytes", "60000", "--keywords-only"]
    assert mp.main(argv) == 0
    assert (out / "a.md").is_file() and (out / "wide" / "a.md").is_file()

    # Run 2: a.md is now empty, and b.md's output path holds a file that is not a meaning packet.
    (reports / "a.md").write_text("", encoding="utf-8")
    (reports / "b.md").write_text("where is the average of rows computed\n", encoding="utf-8")
    (out / "b.md").write_text("my own notes\n", encoding="utf-8")
    assert mp.main(argv) == 1
    assert not (out / "a.md").exists(), "the packet of run 1 is still there for a failed report"
    assert not (out / "wide" / "a.md").exists(), "the wide packet of run 1 is still there for a failed report"
    assert (out / "b.md").read_text(encoding="utf-8") == "my own notes\n"


def test_live_leaves_out_reports(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "app").mkdir(parents=True)
    (root / "reports").mkdir()
    code = "def average(rows):\n    total = sum(r['n'] for r in rows)\n    return total / len(rows)"
    (root / "app" / "report.py").write_text(code + "\n", encoding="utf-8", newline="\n")
    report = root / "reports" / "bug.md"
    report.write_text("the average of the rows is wrong\n", encoding="utf-8", newline="\n")
    index = tmp_path / "index"
    index.mkdir()
    (index / "LIVE.json").write_text(json.dumps({"root": str(root.resolve()), "card": "cpu"}), encoding="utf-8")
    fake_count = types.SimpleNamespace(bind_root=lambda r, i, create=False: Path(r).resolve())
    monkeypatch.setitem(sys.modules, "count", fake_count)
    asked = []

    def fake_holder(live_index, path, payload):
        asked.append((path, payload))
        if path == "/refresh":
            return {"changed_files": 0}
        return {"searched": 2, "chunks": [["reports/bug.md", 1, 1, "the average of the rows is wrong"],
                                           ["app/report.py", 1, 3, code]]}

    monkeypatch.setattr(mp, "ask_holder", fake_holder)
    out_dir = tmp_path / "out"
    rows = mp.build_live(root, str(index), [report], out_dir, 24000, 0)
    assert rows[0]["ok"], rows
    packet = (out_dir / "bug.md").read_text(encoding="utf-8")
    assert "### app/report.py" in packet
    assert "### reports/bug.md" not in packet, "the report's own text was ranked into its packet"
    chunk_calls = [payload for path, payload in asked if path == "/chunks"]
    assert chunk_calls and chunk_calls[0]["max_bytes"] > 24000


class Num(float):
    def __matmul__(self, other):
        return float(self) * float(other)


class Model:
    """Likes texts that hold `word`. Fails on its call number `fail`, counted from 1."""
    fell_back = False

    def __init__(self, word="target", device="card", fail=0):
        self.word, self.device, self.fail, self.calls = word, device, fail, 0

    def embed(self, texts):
        self.calls += 1
        if self.calls == self.fail:
            raise RuntimeError("out of memory")
        return [Num(1.0 if self.word in t or "report" in t else 0.0) for t in texts]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root, self.out = self.base / "proj", self.base / "out"
        self.write("proj/app.py", "def average(rows):\n    return sum(rows)\n")
        self.report = self.write("reports/a.md", "average rows")

    def write(self, rel, text):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        return p

    def build(self, *reports, embedders=None, max_bytes=8000, wide=0, **more):
        return mp.build_all(self.root, list(reports) or [self.report], self.out, max_bytes, wide, embedders, **more)

    def main(self, *more):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                code = mp.main(["--root", str(self.root), "--report", str(self.report), "--out-dir", str(self.out), *more])
            except SystemExit as exc:
                code = exc.code
        return code, err.getvalue()


class Render(unittest.TestCase):
    def test_a_report_with_no_room_for_a_line_does_not_grind_through_the_project(self):
        picked = [(f"m{i}.py", 1, 40, "\n".join(["value = compute(rows)" * 3] * 40)) for i in range(2000)]
        taken = []

        def counted():
            for chunk in picked:
                taken.append(chunk[0])
                yield chunk
        with unittest.mock.patch.object(mp.code_packet, "clip", side_effect=lambda s: s) as clip:
            self.assertEqual(mp.render(counted(), 100, "h" * 20, "value"), "")
        self.assertLessEqual(len(taken), 256)         # the chunks themselves: however render reaches clip
        self.assertGreater(clip.call_count, 0)        # else the count below is of nothing: render reached clip another way
        self.assertLessEqual(clip.call_count, 10_496)  # 256 chunks of 41 lines, written out: a larger SKIPS must not pass

    def test_the_widest_cut_that_fits_is_still_chosen(self):
        body = "\n".join("needle" if i == 9 else "x" * 50 for i in range(40))
        text = mp.render([("a.py", 1, 40, body)], 500, "", "needle")
        self.assertIn("   10  needle\n", text)
        self.assertLessEqual(len(text.encode()), 500)
        self.assertGreater(len(text.encode()) + 58, 500)


class Words(Base):
    def test_a_report_in_another_alphabet_finds_its_code(self):
        self.write("proj/z.py", "# повторная загрузка файла\nx = 1\n")
        row = self.build(self.write("reports/r.md", "Почему загрузка не работает?"))[0]
        self.assertTrue(row["ok"], row)
        text = (self.out / "r.md").read_text(encoding="utf-8")
        self.assertIn("### z.py", text.split("\n### ", 1)[0] + "\n### " + text.split("\n### ")[1])

    def test_ascii_words_are_cut_as_before(self):
        self.assertEqual(mp.words("parseHTMLPage my_var2 HTTP 9abc ab running"),
                         ["parse", "htmlpage", "var2", "http", "abc", "running"])
        self.assertEqual(mp.code_words("running files being uses where"), ["running", "files", "being", "uses", "runn", "file"])

    def test_a_word_only_the_gate_knows_is_a_miss_not_the_first_files(self):
        row = self.build(self.write("reports/r.md", "averages"))[0]
        self.assertTrue(row.get("no_match"), row)


class Fusion(Base):
    def test_a_chunk_with_no_keyword_gets_nothing_from_its_place_in_the_project(self):
        for i in range(400):
            self.write(f"proj/f{i:03}.py", "plain = 1\n" if i < 399 else "target = 1\n")
        self.build(self.write("reports/r.md", "report average"), embedders=[Model()], max_bytes=2000)
        shown = [b.split(" ")[0] for b in (self.out / "r.md").read_text(encoding="utf-8").split("\n### ")[1:]]
        self.assertEqual(set(shown[:2]), {"app.py", "f399.py"})


class ModelFailsWhileRunning(Base):
    def test_out_of_memory_on_the_project_leaves_keywords_and_a_note(self):
        none = self.write("reports/none.md", "xylophone")
        good, miss = self.build(self.report, none, embedders=[Model(fail=1)])
        self.assertEqual((good["ok"], good["method"], good["models"], good["ran_on"]), (True, "keywords", 0, "cpu"))
        self.assertIn("a model failed on card: RuntimeError", good["note"])
        self.assertTrue(miss["no_match"])

    def test_the_other_model_still_ranks(self):
        for fail in (1, 2):
            row = self.build(embedders=[Model(fail=fail), Model(device="other")])[0]
            self.assertEqual((row["ok"], row["method"], row["models"], row["ran_on"]), (True, "keywords+meaning", 1, "other"))

    def test_a_first_report_that_matches_nothing_is_a_miss_once_the_model_is_gone(self):
        self.assertTrue(self.build(self.write("reports/n.md", "xylophone"), embedders=[Model(fail=1)])[0]["no_match"])


class Writes(Base):
    def test_a_failed_wide_packet_leaves_no_new_main_packet(self):
        self.write("out/wide", "a file where the folder should go")
        row = self.build(wide=20_000)[0]
        self.assertFalse(row["ok"])
        self.assertEqual([p.name for p in self.out.iterdir()], ["wide"])

    def test_an_interrupted_write_leaves_the_old_packet_whole(self):
        self.assertTrue(self.build()[0]["ok"])
        before = (self.out / "a.md").read_bytes()

        def cut(path, mode="r", **more):
            fh = open(path, mode, **more)
            if "w" in mode:
                real = fh.write

                def write(text):
                    real(text[:50])
                    raise KeyboardInterrupt
                fh.write = write
            return fh
        with unittest.mock.patch.object(mp, "open", cut, create=True), self.assertRaises(KeyboardInterrupt):
            self.build()
        self.assertEqual((self.out / "a.md").read_bytes(), before)
        self.assertEqual(len(list(self.out.iterdir())), 1)

    @unittest.skipUnless(np, "needs numpy")
    def test_an_interrupted_vector_cache_leaves_no_partial_file(self):
        def cut(fh, **arrays):
            fh.write(b"half")
            raise KeyboardInterrupt
        before = sorted(p.name for p in self.base.iterdir())
        with unittest.mock.patch.object(np, "savez", cut), self.assertRaises(KeyboardInterrupt):
            mp.VectorCache(self.base).save(self.base / "v.npz", {b"k" * 16: np.zeros(3, np.float32)}, [b"k" * 16])
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), before)    # no half v.npz either, under any name


class ReportsInsideTheProject(Base):
    def test_reports_and_earlier_packets_are_not_the_code_they_ask_for(self):
        self.out = self.root / "packets"
        one, two = self.write("proj/reports/one.md", "average rows"), self.write("proj/reports/two.md", "average rows too")
        for _ in range(2):
            rows = self.build(one, two, wide=20_000)
            self.assertEqual([(r["ok"], r["chunks_in_project"]) for r in rows], [(True, 1), (True, 1)])
            self.assertNotIn("### reports/", (self.out / "one.md").read_text(encoding="utf-8"))


class DeviceChoice(Base):
    def fastest(self, speed):
        ort = types.SimpleNamespace(__version__="1", get_available_providers=lambda: [])
        with unittest.mock.patch.dict(sys.modules, onnxruntime=ort), unittest.mock.patch.object(mp, "time_device", return_value=speed):
            return mp.fastest(str(self.base), "cls")

    def test_a_choice_file_that_is_not_an_object_is_timed_again(self):
        for text in ("null", "[]", "3"):
            self.write(mp.CHOICE_FILE, text)
            self.assertEqual(self.fastest(5.0), ("cpu", {"cpu": 5.0}))

    def test_a_run_where_no_device_worked_is_not_kept_as_a_choice(self):
        self.assertEqual(self.fastest(None), ("cpu", {}))
        self.assertFalse((self.base / mp.CHOICE_FILE).exists())
        self.fastest(5.0)
        self.assertEqual(json.loads((self.base / mp.CHOICE_FILE).read_text())["fastest"], "cpu")

    def test_bad_batch_and_device_values_are_refused(self):
        for value in ("\u00b2", "\u2460", "9" * 5000):
            code, err = self.main("--batch", value)
            self.assertEqual(code, 2)
            self.assertIn("--batch takes 1 to 256", err)
        for value in ("gpu", "cuda:0", "dml:x", "dml:"):
            with unittest.mock.patch.object(mp, "missing_parts", return_value=["a model"]):
                code, err = self.main("--device", value)
            self.assertEqual(code, 2, value)
            self.assertIn("--device takes auto, cpu, cuda or dml:N", err)


@unittest.skipUnless(np, "needs numpy")
class OneQuestionOnTheProcessor(unittest.TestCase):
    def test_only_a_card_pads_the_batch_with_empty_rows(self):
        shapes = []

        class Session:
            def run(self, _, feed):
                shapes.append(feed["input_ids"].shape)
                return [np.ones((*feed["input_ids"].shape, 4), np.float32)]
        e = mp.Embedder.__new__(mp.Embedder)
        e.np, e.budget, e.pad, e.pool, e.inputs, e.sess = np, 8192, 0, "cls", ["input_ids"], Session()
        e.tok = types.SimpleNamespace(encode_batch=lambda texts: [types.SimpleNamespace(ids=[1] * len(t)) for t in texts])
        for e.device in ("cpu", "dml:0"):
            self.assertEqual(e.embed(["x" * 60]).shape, (1, 4))
        self.assertEqual(shapes, [(1, 64), (128, 64)])


def test_decomposed_path_matches_composed_report():
    composed = "r\u00e9sum\u00e9_parser.py"
    # What a macOS directory listing returns for this name: each e followed by U+0301.
    listed = unicodedata.normalize("NFD", composed)
    assert listed != composed
    typed = "the r\u00e9sum\u00e9 reader drops a field"
    docs = [
        mp.as_doc(("app/other.py", 1, 2, "def other():\n    return 1")),
        mp.as_doc((f"app/{listed}", 1, 2, "def load(path):\n    return open(path)")),
    ]
    assert "r\u00e9sum\u00e9" in mp.words(docs[1])
    assert "sume" not in mp.words(docs[1])
    for tokens in (mp.words, mp.code_words):
        assert mp.Keywords(docs, tokens=tokens).order(typed, matched=True) == [1]


def test_tilde_model_dir_is_expanded(tmp_path, monkeypatch):
    home = tmp_path / "home"
    model = home / "models" / "bge"
    model.mkdir(parents=True)
    (model / "model.onnx").write_bytes(b"onnx")
    (model / "tokenizer.json").write_text("{}", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)                      # no folder named "~" here
    monkeypatch.setenv("HOME", str(home))         # POSIX
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows
    monkeypatch.delenv(mp.MODEL_ENV, raising=False)

    d, onnx = mp.model_dir("~/models/bge")
    assert onnx is not None, "a model under ~ was not found: the ~ was taken as a folder name"
    assert d == model
    assert onnx == model / "model.onnx"

    monkeypatch.setenv(mp.MODEL_ENV, "~/models/bge")
    d, onnx = mp.model_dir()
    assert onnx is not None
    assert d == model
    assert not any("a model in" in part for part in mp.missing_parts())


def test_mixed_case_model_counts_by_content(tmp_path):
    folder = tmp_path / "model"
    folder.mkdir()
    weights = folder / "Model.onnx"
    weights.write_bytes(b"weights")
    (folder / "tokenizer.json").write_text("{}", encoding="utf-8")
    e = object.__new__(mp.Embedder)           # no model, runtime or tokenizer needed for identity()
    e.pool, e.device, e.batch, e.runtime = "cls", "cpu", 16, "1 1"
    # What model_dir returns on a file system that ignores case: the lower-case spelling of the path.
    e.folder, e.onnx = folder, folder / "model.onnx"
    before = e.identity()
    stat = weights.stat()
    os.utime(weights, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    assert e.identity() == before, "the same weights with a new mtime must keep the same identity"
    weights.write_bytes(b"changed")
    assert e.identity() != before, "replaced weights must change the identity"


def make_embedder(folder):
    e = object.__new__(mp.Embedder)       # no model, runtime or tokenizer is loaded
    e.pool, e.device, e.batch, e.runtime = "cls", "cpu", 16, "1.0 1.0"
    e.folder, e.onnx = folder, folder / "model.onnx"
    return e


def test_finder_metadata_keeps_identity(tmp_path):
    (tmp_path / "model.onnx").write_bytes(b"model")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    (tmp_path / "weights.bin").write_bytes(b"weights")
    e = make_embedder(tmp_path)
    before = e.identity()

    # What macOS leaves behind when the folder is opened in Finder, or sits on exFAT or a network volume.
    (tmp_path / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    (tmp_path / "._model.onnx").write_bytes(b"\x00\x05\x16\x07")
    (tmp_path / "._weights.bin").write_bytes(b"\x00\x05\x16\x07")
    assert e.identity() == before, "Finder metadata must not change the vector cache key"

    # A real weights file of any name still counts.
    (tmp_path / "weights.bin").write_bytes(b"other weights, another size")
    assert e.identity() != before


def test_no_retry_off_windows(tmp_path, monkeypatch):
    tmp, dst = str(tmp_path / "a.tmp"), str(tmp_path / "a.npz")   # plain strings: no Path is built while os.name is patched
    tries, sleeps = [], []

    def refuse(src, target):
        tries.append((src, target))
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(mp.os, "replace", refuse)
    monkeypatch.setattr(mp.time, "sleep", sleeps.append)

    with monkeypatch.context() as m:
        m.setattr(mp.os, "name", "posix")
        with pytest.raises(PermissionError):
            mp.replace_file(tmp, dst)
    assert len(tries) == 1, f"POSIX: os.replace was tried {len(tries)} times"
    assert sleeps == [], f"POSIX: slept {len(sleeps)} times before raising"

    tries.clear()
    with monkeypatch.context() as m:                      # Windows keeps its 20 tries
        m.setattr(mp.os, "name", "nt")
        with pytest.raises(PermissionError):
            mp.replace_file(tmp, dst)
    assert len(tries) == 20 and len(sleeps) == 19


def test_same_pid_runs_do_not_share_a_temp_file(tmp_path, monkeypatch):
    # A stand-in numpy, so the test needs no extra package: save only stacks the vectors and writes them.
    fake = types.SimpleNamespace(
        uint8=None, float32=None,
        frombuffer=lambda data, kind: types.SimpleNamespace(reshape=lambda *shape: data),
        stack=lambda rows: types.SimpleNamespace(astype=lambda kind: rows),
        savez=lambda fh, **arrays: fh.write(b"vectors"))
    monkeypatch.setitem(sys.modules, "numpy", fake)
    # Two containers have separate PID namespaces, so both runs can be PID 7.
    monkeypatch.setattr(mp.os, "getpid", lambda: 7)
    path = tmp_path / "abc.npz"
    kept = {b"k" * 16: [0.0]}
    first, second = mp.VectorCache(tmp_path), mp.VectorCache(tmp_path)
    real, temps = mp.replace_file, []

    def replace(tmp, target):
        temps.append(tmp)
        if len(temps) == 1:                   # the other run saves between this run's write and its replace
            second.save(path, kept, list(kept))
        real(tmp, target)

    monkeypatch.setattr(mp, "replace_file", replace)
    first.save(path, kept, list(kept))
    assert len(temps) == 2
    assert temps[0] != temps[1], "both runs wrote the same temp file"
    assert first.unsaved == "" and second.unsaved == ""
    assert path.read_bytes() == b"vectors"
    assert list(tmp_path.iterdir()) == [path]


class FakeArray:
    def reshape(self, *shape):
        return self

    def astype(self, kind):
        return self


def test_killed_run_temp_file_is_swept(tmp_path, monkeypatch):
    # A run ended by SIGTERM or SIGHUP runs no finally block, so its <hash>.<pid>.tmp stays in the cache folder.
    # No such signal can be delivered here, so the file such a run leaves is planted as it would be found.
    fake = types.SimpleNamespace(uint8=None, float32=None, frombuffer=lambda *a: FakeArray(),
                                 stack=lambda rows: FakeArray(), savez=lambda fh, **arrays: fh.write(b"saved"))
    monkeypatch.setitem(sys.modules, "numpy", fake)
    week_ago = time.time() - 7 * 86400
    stale = tmp_path / ("b" * 32 + ".999999.tmp")      # left by a killed run long ago
    stale.write_bytes(b"half a cache")
    os.utime(stale, (week_ago, week_ago))
    fresh = tmp_path / ("c" * 32 + ".999998.tmp")      # another run is writing this one now
    fresh.write_bytes(b"being written")
    other = tmp_path / "notes.tmp"                     # not a cache file: never touched
    other.write_bytes(b"mine")
    os.utime(other, (week_ago, week_ago))

    key = b"k" * 16
    path = tmp_path / ("a" * 32 + ".npz")
    cache = mp.VectorCache(tmp_path)
    cache.save(path, {key: [0.0]}, [key])

    assert cache.unsaved == ""
    assert path.read_bytes() == b"saved"
    assert fresh.exists()
    assert other.exists()
    assert not stale.exists(), "the temporary file of a killed run was never removed"
    assert sorted(p.name for p in tmp_path.glob("*.tmp")) == [fresh.name, other.name]


def test_choice_kept_when_model_folder_is_read_only(tmp_path, monkeypatch):
    model = tmp_path / "opt" / "models" / "bge"
    model.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    fake = types.SimpleNamespace(__version__="1.0.0", get_available_providers=lambda: ["CPUExecutionProvider"])
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)

    # What a root-owned or read-only mounted model folder does on Linux and macOS: every write in it is refused.
    real_write = Path.write_text

    def write_text(self, *args, **kwargs):
        if self.parent == model:
            raise PermissionError(13, "Permission denied", str(self))
        return real_write(self, *args, **kwargs)
    monkeypatch.setattr(Path, "write_text", write_text)

    timed = []

    def time_device(given, device, pool):
        timed.append(device)
        return 5.0
    monkeypatch.setattr(mp, "time_device", time_device)

    first = mp.fastest(str(model), "cls")
    second = mp.fastest(str(model), "cls")

    assert first == ("cpu", {"cpu": 5.0})
    assert second == first
    assert not (model / mp.CHOICE_FILE).exists()
    assert timed == ["cpu"], f"the second run timed the devices again: {timed}"


def test_write_packets_without_write_text_newline(tmp_path, monkeypatch):
    def write_text_39(self, data, encoding=None, errors=None):
        # Path.write_text as it is in Python 3.9: no newline parameter.
        with self.open(mode="w", encoding=encoding, errors=errors) as f:
            return f.write(data)

    monkeypatch.setattr(Path, "write_text", write_text_39)
    chunk = ("app/report.py", 1, 2, "def average(rows):\n    return sum(rows) / len(rows)")
    out = tmp_path / "out" / "r.md"
    row = mp.write_packets(out, "why is the average wrong", [chunk], 1, 24000, 0)
    assert row["ok"] is True
    data = out.read_bytes()
    assert data.startswith(mp.MARKER.encode("utf-8"))
    assert b"app/report.py lines 1-2" in data
    assert b"\r\n" not in data
    assert len(data) == row["bytes"]
    assert not list(out.parent.glob("*.tmp"))


def test_report_typed_in_other_case_is_excluded(tmp_path, monkeypatch):
    root = tmp_path / "app"
    (root / "notes").mkdir(parents=True)
    (root / "gate.py").write_text("def allow(target):\n    return target.startswith('job/')\n", encoding="utf-8")
    (root / "notes" / "bug.md").write_text("The allow gate lets a wrong target through.\n", encoding="utf-8")
    (root / "notes" / "other.md").write_text("Notes about the allow gate and its target.\n", encoding="utf-8")
    typed = root / "Notes" / "bug.md"          # the same file, typed in another letter case
    if not typed.exists():
        pytest.skip("needs a case-insensitive volume")
    # On macOS resolve() keeps the case the user typed; Windows restores the case on disk. Simulate macOS.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    seen = []
    real = mp.chunks

    def spy(*args, **kwargs):
        got = real(*args, **kwargs)
        seen.extend(got)
        return got

    monkeypatch.setattr(mp, "chunks", spy)
    mp.build_all(root, [typed], tmp_path / "out", 24000, 0)
    rels = {c[0].lower() for c in seen}
    assert "notes/other.md" in rels            # the folder is indexed
    assert "notes/bug.md" not in rels          # the report itself is not


def test_same_folder_other_spelling(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "sub").mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    index = tmp_path / "index"
    index.mkdir()
    fake_count = types.SimpleNamespace(bind_root=lambda r, i, create=False: Path(r))
    monkeypatch.setitem(sys.modules, "count", fake_count)
    monkeypatch.setattr(mp, "ask_holder", lambda *args: {"changed_files": 0})

    # Windows paths already ignore case, so the POSIX mismatch is simulated with a spelling
    # that differs as a string on every platform but is the same folder on disk.
    spelled = root / "sub" / ".."
    assert Path(str(spelled)) != root and spelled.samefile(root)
    live = index / "LIVE.json"
    live.write_text(json.dumps({"root": str(spelled), "card": "cpu"}), encoding="utf-8")
    assert mp.build_live(root, index, [], tmp_path / "out", 24000, 0) == []

    # A holder of a different folder, or of one that is gone, is still refused.
    for wrong in (other, tmp_path / "missing"):
        live.write_text(json.dumps({"root": str(wrong), "card": "cpu"}), encoding="utf-8")
        with pytest.raises(ValueError, match="another root"):
            mp.build_live(root, index, [], tmp_path / "out", 24000, 0)


def test_probe_advice_fits_posix(tmp_path, monkeypatch):
    # Parts are missing whatever this machine has installed, so probe() gives its install advice.
    monkeypatch.setattr(mp, "missing_parts", lambda given=None: ["onnxruntime"])
    folder = str(tmp_path / "model")

    monkeypatch.setattr(mp.sys, "platform", "win32")
    windows = mp.probe(folder, "cls", "keywords only")
    monkeypatch.setattr(mp.sys, "platform", "linux")
    linux = mp.probe(folder, "cls", "keywords only")
    monkeypatch.setattr(mp.sys, "platform", "darwin")
    mac = mp.probe(folder, "cls", "keywords only")
    monkeypatch.undo()

    # Windows keeps its advice and every system keeps the same fields.
    assert "onnxruntime-directml" in windows["to_enable_meaning"]
    assert windows["method"] == linux["method"] == mac["method"] == "keywords"
    for out in (linux, mac):
        advice = out["to_enable_meaning"]
        # onnxruntime-directml has no Linux or macOS wheel, so it must not be offered there.
        assert "onnxruntime-directml" not in advice
        # The plain package, which runs on the processor, must be named.
        assert "numpy onnxruntime tokenizers" in advice
        assert "tokenizer.json" in advice


def test_reports_folder_on_posix(tmp_path, monkeypatch, capsys):
    def put(rel, data=b"the average of the rows is wrong\n"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    put("proj/app/report.py", b"def average(rows):\n    return sum(rows) / len(rows)\n")
    for name in ("bug.md", "bug.MD", "Notes.MD"):     # on Windows bug.MD only rewrites bug.md
        put(f"reports/{name}")
    for name in ("._bug.md", "._Notes.MD"):
        put(f"reports/{name}", b"\x00\x05\x16\x07")
    folder = tmp_path / "reports"
    real_glob, real_iterdir = Path.glob, Path.iterdir

    def posix_glob(self, pattern, **kw):              # letter case counts unless the caller says otherwise
        last = str(pattern).replace("\\", "/").rsplit("/", 1)[-1]
        return (p for p in real_glob(self, pattern, **kw)
                if kw.get("case_sensitive") is False or fnmatch.fnmatchcase(p.name, last))

    def posix_iterdir(self):                          # a case-sensitive folder lists both twins
        found = list(real_iterdir(self))
        if self == folder and "bug.MD" not in [p.name for p in found]:
            found.append(self / "bug.MD")
        return iter(found)

    monkeypatch.setattr(Path, "glob", posix_glob)
    monkeypatch.setattr(Path, "iterdir", posix_iterdir)

    def run(*args):
        try:
            code = mp.main(["--root", str(tmp_path / "proj"), "--out-dir", str(tmp_path / "out"),
                            "--keywords-only", "--jsonl", *args])
        except SystemExit as exc:
            code = exc.code
        out, err = capsys.readouterr()
        return code, sorted(json.loads(line)["report"] for line in out.splitlines()), err

    assert run("--reports-dir", str(folder))[:2] == (0, ["Notes.MD", "bug.md"])
    named = put("other/notes.md")
    assert run("--report", named, "--reports-dir", str(folder))[:2] == (0, ["bug.md", "notes.md"])
    code, _, err = run("--report", put("other/BUG.md"), "--reports-dir", str(folder))
    assert code == 2 and "letter case" in err
    code, _, err = run("--reports-dir", str(tmp_path / "gone"))
    assert code == 2 and "no reports found" in err and "cannot list" in err
    code, rows, err = run("--report", named, "--reports-dir", str(tmp_path / "gone"))
    assert (code, rows) == (0, ["notes.md"]) and "cannot list" in err
    composed = put("a/caf\u00e9.md")
    put("b/cafe\u0301.md")
    twins = ("--report", composed, "--reports-dir", str(tmp_path / "b"))
    assert run(*twins)[0] == 0                        # off macOS the two spellings are two names
    monkeypatch.setattr(sys, "platform", "darwin")
    code, _, err = run(*twins)
    assert code == 2 and "report names must be distinct" in err


PROJECT = {
    "app/gate.py": "def allow(word, target):\n    # the write gate: only job folders may be written\n    return target.startswith('job/')\n",
    "app/report.py": "def average(rows):\n    total = sum(r['n'] for r in rows)\n    return total / len(rows)\n",
    "app/dates.py": "import datetime\n\ndef parse_day(text):\n    return datetime.date.fromisoformat(text)\n",
    "README.md": "# app\nA small tool.\n",
    "data/rows.json": '{"average": 1, "rows": []}\n',
    ".env": "KEY=hunter2 average rows\n",
    "node_modules/x/average.py": "def average(rows): pass\n",
}


def make(base, files):
    for rel, content in files.items():
        p = Path(base, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = mp.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue()


class FakeEmbedder:
    """Scores a text by whether it holds the word 'datetime': enough to tell meaning ranking apart from keywords."""
    device = "fake-card"

    def embed(self, texts):
        return [Vec(1.0 if "datetime" in t or "calendar" in t else 0.0) for t in texts]


class Vec:
    def __init__(self, x):
        self.x = x

    def __matmul__(self, other):
        return self.x * other.x

    def __float__(self):
        return float(self.x)


def shown_lines(packet):
    """[(path, line number, text)] of every numbered line in a packet, checking each heading against its lines."""
    out = []
    for block in packet.split("\n### ")[1:]:
        head, *body = block.rstrip("\n").split("\n")
        rel, span = head.rsplit(" lines ", 1)
        a, b = map(int, span.split("-"))
        got = [(rel, int(line[:5]), line[7:]) for line in body]
        assert [n for _, n, _ in got] == list(range(a, b + 1)), head
        out += got
    return out


class MeaningPacket(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root, self.reports, self.out = self.base / "proj", self.base / "reports", self.base / "packets"
        make(self.root, PROJECT)

    def tearDown(self):
        self.tmp.cleanup()

    def report(self, name, text):
        make(self.reports, {name: text})
        return self.reports / name

    def test_repeated_lines_keep_their_first_copy_and_correct_number(self):
        pieces = [("a.py", 2, 4, "b\nc\nd"), ("a.py", 1, 3, "a\nb\nc"),
                  ("a.py", 3, 5, "c\nd\ne"), ("b.py", 1, 2, "a\nb")]
        self.assertEqual(list(mp.compact(pieces)), [pieces[0], ("a.py", 1, 1, "a"),
                                                   ("a.py", 5, 5, "e"), pieces[-1]])

    def test_dense_top_result_still_returns_numbered_evidence(self):
        make(self.root, {"a.py":"\n".join("x"*120 if i!=20 else "retry_backoff = 4" for i in range(1,41))})
        r = self.report("r.md","Where is retry backoff set?")
        row = mp.build_all(self.root,[r],self.out,4000,0)[0]
        self.assertTrue(row["ok"])
        self.assertIn("   20  retry_backoff = 4",(self.out/"r.md").read_text())
        self.assertLessEqual(row["bytes"],4000)

    def test_no_success_for_oversize_header(self):
        r = self.report("big.md", "average rows " * 300)     # matches code, so only the size can refuse it
        row = mp.build_all(self.root,[r],self.out,2000,0)[0]
        self.assertFalse(row["ok"])
        self.assertNotIn("no_match", row)
        self.assertIn("do not fit", row["error"])
        self.assertFalse((self.out/"big.md").exists())

    def test_code_first_excludes_test_clues_and_abstains_on_no_match(self):
        make(self.root, {"tests/test_me.py":"average "*50, "docs/guide.md":"average "*30})
        rr = [self.report("normal.md","average rows"),self.report("missing.md","xylophone")]
        good, bad = mp.build_all(self.root,rr,self.out,8000,0,code_first=True)
        self.assertTrue(good["ok"])
        text = (self.out/"normal.md").read_text()
        self.assertNotIn("test_me.py",text)
        self.assertNotIn("guide.md",text)
        self.assertFalse(bad["ok"])
        self.assertIn("docs/guide.md",{c[0] for c in mp.chunks(self.root)})

    def test_left_over_space_takes_later_chunks_that_fit_in_rank_order(self):
        first = ("a.py", 1, 10, "\n".join(f"a{i} = {i}" for i in range(10)))
        large = ("b.py", 1, 40, "\n".join("b" * 70 for _ in range(40)))
        small = ("c.py", 1, 3, "c1 = 1\nc2 = 2\nc3 = 3")
        last = ("d.py", 1, 2, "d1 = 1\nd2 = 2")
        text = mp.render([first, large, small, last], 1000)
        self.assertNotIn("### b.py", text)
        self.assertLess(text.index("### a.py"), text.index("### c.py"))
        self.assertLess(text.index("### c.py"), text.index("### d.py"))
        self.assertLessEqual(len(text.encode("utf-8")), 1000)

    def test_no_source_line_is_shown_twice_without_code_first(self):
        source = [f"average_{i} = rows[{i}]" for i in range(1, 201)]
        make(self.root, {"big.py": "\n".join(source) + "\n"})
        r = self.report("a.md", "average rows")
        for code_first in (False, True):
            row = mp.build_all(self.root, [r], self.out, 4_000, 24_000, code_first=code_first)[0]
            self.assertTrue(row["ok"])
            for path, limit in ((self.out / "a.md", 4_000), (self.out / "wide" / "a.md", 24_000)):
                self.assertLessEqual(len(path.read_bytes()), limit)
                lines = [x for x in shown_lines(path.read_text(encoding="utf-8")) if x[0] == "big.py"]
                self.assertEqual([x for x in lines if x[2] != source[x[1] - 1]], [])
                self.assertEqual(len(lines) - len({x[1] for x in lines}), 0, "source lines shown twice")
            self.assertEqual({x[1] for x in lines}, set(range(1, 201)))      # the wide packet lost none of them

    def test_overlapping_chunks_from_the_holder_are_trimmed_too(self):
        body = [f"x{i} = {i}" for i in range(1, 101)]
        picked = [["a.py", a, b, "\n".join(body[a - 1:b])] for a, b in ((31, 70), (1, 40), (61, 100), (31, 70))]
        text = mp.render(picked, 24_000)
        self.assertEqual([line for line in text.split("\n") if line.startswith("###")],
                         ["### a.py lines 31-70", "### a.py lines 1-30", "### a.py lines 71-100"])
        self.assertEqual(sorted(n for _, n, _ in shown_lines(text)), list(range(1, 101)))

    def test_lines_of_a_chunk_that_did_not_fit_are_still_shown_by_its_neighbour(self):
        body = ["b" * 70] * 30 + [f"x{i} = {i}" for i in range(31, 71)]
        picked = [("a.py", 1, 1, "a = 1"), ("b.py", 1, 40, "\n".join(body[:40])), ("b.py", 31, 70, "\n".join(body[30:]))]
        text = mp.render(picked, 1_000)
        self.assertNotIn("lines 1-40", text)
        self.assertIn("### b.py lines 31-70\n   31  x31 = 31\n", text)

    def test_a_report_that_matches_nothing_is_an_explicit_miss(self):
        rr = [self.report("normal.md", "average rows"), self.report("none.md", "xylophone quantum"),
              self.report("asks.md", "Why does the zorbulator flicker when it is cold?")]
        good, none, asks = mp.build_all(self.root, rr, self.out, 8000, 0)
        self.assertTrue(good["ok"])
        for row in (none, asks):
            self.assertFalse(row["ok"])
            self.assertTrue(row["no_match"])
            self.assertIn("no matching keywords", row["error"])
        self.assertFalse((self.out / "none.md").exists())
        code, out = run("--root", str(self.root), "--report", str(rr[1]), "--out-dir", str(self.out), "--keywords-only")
        self.assertEqual((code, json.loads(out)[0]["no_match"]), (1, True))

    def test_keywords_find_the_code_a_report_is_about(self):
        self.report("zero.md", "The average of an empty list of rows crashes with a division by zero.\n")
        code, out = run("--root", str(self.root), "--reports-dir", str(self.reports), "--out-dir", str(self.out), "--keywords-only")
        row = json.loads(out)[0]
        text = (self.out / "zero.md").read_text(encoding="utf-8")
        self.assertEqual((code, row["ok"], row["method"], row["ran_on"]), (0, True, "keywords", "cpu"))
        self.assertTrue(text.startswith(mp.MARKER + "\n"))
        self.assertIn("# The report\n\nThe average of an empty list", text)
        first = text.index("### app/report.py lines 1-3")
        self.assertLess(first, text.index("### app/gate.py"))
        self.assertIn("    3      return total / len(rows)", text)

    def test_secrets_packages_and_data_files_are_never_chunked(self):
        names = {c[0] for c in mp.chunks(self.root)}
        self.assertEqual(names, {"app/gate.py", "app/report.py", "app/dates.py", "README.md"})

    def test_long_files_are_cut_into_overlapping_chunks(self):
        make(self.root, {"big.py": "".join(f"x{i} = {i}\n" for i in range(1, 101))})
        spans = [(a, b) for rel, a, b, _ in mp.chunks(self.root) if rel == "big.py"]
        self.assertEqual(spans, [(1, 40), (31, 70), (61, 100)])

    def test_never_over_the_limit(self):
        make(self.root, {f"m{i}.py": "def average(rows):\n" + "    pass\n" * 60 for i in range(40)})
        r = self.report("a.md", "average rows")
        rows = mp.build_all(self.root, [r], self.out, 4_000, 0)
        self.assertLessEqual(len((self.out / "a.md").read_bytes()), 4_000)
        self.assertLessEqual(rows[0]["bytes"], 4_000)

    def test_wide_packet_for_a_second_pass_is_larger_and_separate(self):
        make(self.root, {f"m{i}.py": "def average(rows):\n" + "    pass\n" * 60 for i in range(40)})
        self.report("a.md", "average rows")
        code, _ = run("--root", str(self.root), "--reports-dir", str(self.reports), "--out-dir", str(self.out),
                      "--max-bytes", "4000", "--wide-bytes", "12000", "--keywords-only")
        small, wide = (self.out / "a.md").read_bytes(), (self.out / "wide" / "a.md").read_bytes()
        self.assertEqual(code, 0)
        self.assertLess(len(small), len(wide))
        self.assertLessEqual(len(wide), 12_000)

    def test_meaning_ranking_is_merged_with_keywords(self):
        r = self.report("d.md", "A calendar string in the wrong form is not rejected politely.\n")
        keywords_only = mp.build_all(self.root, [r], self.base / "k", 24_000, 0)
        merged = mp.build_all(self.root, [r], self.base / "m", 24_000, 0, FakeEmbedder())
        self.assertEqual((keywords_only[0]["method"], merged[0]["method"], merged[0]["ran_on"]), ("keywords", "keywords+meaning", "fake-card"))
        text = (self.base / "m" / "d.md").read_text(encoding="utf-8")
        self.assertLess(text.index("### app/dates.py"), text.index("### app/gate.py"))

    def test_fusion_prefers_what_both_rankings_like(self):
        self.assertEqual(mp.fuse([5, 7, 9], [7, 9, 5])[0], 7)      # second and first beats first and third
        self.assertEqual(mp.fuse([0, 1], [0, 1]), [0, 1])

    def test_same_input_same_packet(self):
        r = self.report("a.md", "average of rows")
        mp.build_all(self.root, [r], self.base / "one", 24_000, 0)
        mp.build_all(self.root, [r], self.base / "two", 24_000, 0)
        self.assertEqual((self.base / "one" / "a.md").read_bytes(), (self.base / "two" / "a.md").read_bytes())

    def test_without_the_optional_parts_it_falls_back_and_says_so(self):
        self.report("a.md", "average of rows")
        with unittest.mock.patch.object(mp, "missing_parts", return_value=["onnxruntime", "a model in X"]):
            code, out = run("--root", str(self.root), "--reports-dir", str(self.reports), "--out-dir", str(self.out))
        row = json.loads(out)[0]
        self.assertEqual((code, row["method"]), (0, "keywords"))
        self.assertIn("meaning ranking needs: onnxruntime, a model in X", row["note"])

    def test_probe_reports_what_is_missing_and_the_batch_sizes(self):
        with unittest.mock.patch.object(mp, "missing_parts", return_value=["onnxruntime"]):
            code, out = run("--probe")
        got = json.loads(out)
        self.assertEqual((code, got["method"], got["batch_sizes"]), (0, "keywords", {"low": 8, "middle": 16, "upper": 32}))
        self.assertIn("to_enable_meaning", got)

    def test_empty_report_is_a_failed_row_and_the_rest_still_build(self):
        self.report("a.md", "average of rows")
        self.report("b.md", "   \n")
        code, out = run("--root", str(self.root), "--reports-dir", str(self.reports), "--out-dir", str(self.out), "--keywords-only", "--jsonl")
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(code, 1)
        self.assertEqual([(r["report"], r["ok"]) for r in rows], [("a.md", True), ("b.md", False)])

    def test_an_existing_file_that_is_not_a_packet_is_not_replaced(self):
        self.report("a.md", "average of rows")
        make(self.out, {"a.md": "my notes\n"})
        code, out = run("--root", str(self.root), "--reports-dir", str(self.reports), "--out-dir", str(self.out), "--keywords-only")
        self.assertEqual(code, 1)
        self.assertEqual((self.out / "a.md").read_text(encoding="utf-8"), "my notes\n")

    def test_bad_input_is_refused(self):
        a = self.report("a.md", "x")                        # one bad input in each call; keywords only, so no model can start
        self.assertEqual(run("--root", str(self.base / "nope"), "--report", str(a), "--out-dir", str(self.out), "--keywords-only")[0], 2)
        code, out = run("--root", str(self.root), "--report", str(self.reports / "nope.md"), "--out-dir", str(self.out), "--keywords-only")
        self.assertEqual((code, json.loads(out)[0]["ok"]), (1, False))      # a missing report is a failed row, not a usage error
        self.assertEqual(run("--root", str(self.root), "--out-dir", str(self.out))[0], 2)
        self.assertEqual(run("--root", str(self.root), "--reports-dir", str(self.reports), "--out-dir", str(self.out),
                             "--max-bytes", "5000", "--wide-bytes", "4000")[0], 2)
        self.assertEqual(run("--root", str(self.root), "--reports-dir", str(self.reports), "--out-dir", str(self.out), "--batch", "huge")[0], 2)


def model(folder):
    (folder / "model.onnx").write_bytes(b"graph")
    (folder / "tokenizer.json").write_bytes(b"{}")
    (folder / "weights.bin").write_bytes(b"aaaa")
    e = object.__new__(mp.Embedder)
    e.pool, e.device, e.batch, e.runtime = "cls", "cpu", 16, "1 1"
    e.folder, e.onnx = folder, folder / "model.onnx"
    return e


def test_replaced_weights_of_same_size_and_time_change_identity(tmp_path):
    e = model(tmp_path)
    weights = tmp_path / "weights.bin"
    stamp = 1_700_000_000_000_000_000
    os.utime(weights, ns=(stamp, stamp))
    before = e.identity()
    weights.write_bytes(b"bbbb")
    os.utime(weights, ns=(stamp, stamp))
    assert e.identity() != before


def test_a_new_time_alone_keeps_identity(tmp_path):
    e = model(tmp_path)
    weights = tmp_path / "weights.bin"
    os.utime(weights, ns=(1_700_000_000_000_000_000,) * 2)
    before = e.identity()
    os.utime(weights, ns=(1_600_000_000_000_000_000,) * 2)
    assert e.identity() == before


def test_new_device_with_same_runtime_version_is_timed(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(__version__="1.0"))
    available, timed = ["cpu"], []
    monkeypatch.setattr(mp, "devices", lambda: list(available))
    monkeypatch.setattr(mp, "choice_files", lambda given: (tmp_path / "choice.json",))

    def time_device(given, device, pool):
        timed.append(device)
        return {"cpu": 10.0, "cuda": 90.0}[device]

    monkeypatch.setattr(mp, "time_device", time_device)
    monkeypatch.setattr(mp, "card_load", lambda: None)      # not this machine's own card, which may be busy now
    assert mp.fastest(None, "cls")[0] == "cpu"
    available.append("cuda")
    assert mp.fastest(None, "cls")[0] == "cuda"
    assert timed == ["cpu", "cpu", "cuda"]
    assert mp.fastest(None, "cls")[0] == "cuda"
    assert timed == ["cpu", "cpu", "cuda"]


def test_missing_relative_folder_is_seen_inside_root(tmp_path, monkeypatch):
    root = tmp_path / "project"
    sub = root / "sub"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    real = Path.resolve

    def old_resolve(self, strict=False):
        # Windows before Python 3.10: a relative path that does not exist comes back unchanged.
        if not self.is_absolute() and not self.exists():
            return self
        return real(self, strict)

    monkeypatch.setattr(Path, "resolve", old_resolve)
    assert mp.inside(Path("new") / "cache", root)
    assert not mp.inside(tmp_path / "elsewhere", root)


def project(tmp_path):
    """A one-file project, a reports folder with one report, and where the packets go."""
    root, reports, out = tmp_path / "proj", tmp_path / "reports", tmp_path / "out"
    root.mkdir()
    reports.mkdir()
    (root / "app.py").write_text("def retry_limit():\n    return 3\n", encoding="utf-8")
    (reports / "r.md").write_text("the retry_limit is wrong\n", encoding="utf-8")
    return root, reports, out


def test_import_and_keywords_run_without_a_home_folder(tmp_path):
    root, reports, out = project(tmp_path)
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in {"HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", mp.MODEL_ENV, mp.MODEL_PLACES_ENV}}
    # Where the password database could still name a home, the fault needs a user without an entry: not built here.
    check = subprocess.run([sys.executable, "-c", "from pathlib import Path\ntry:\n    Path.home()\nexcept RuntimeError:\n    print('none')"],
                           env=env, capture_output=True, text=True, timeout=60)
    if check.stdout.strip() != "none":
        raise unittest.SkipTest("this system still finds a home folder without the variables")
    got = subprocess.run([sys.executable, str(SCRIPTS / "meaning_packet.py"), "--keywords-only", "--root", str(root),
                          "--reports-dir", str(reports), "--out-dir", str(out)], env=env, capture_output=True, text=True, timeout=100)
    assert got.returncode == 0, got.stderr[-400:]
    assert json.loads(got.stdout)[0]["ok"] is True
    # With no model named and no home there is no default model: asked for, it is lacking, not a traceback.
    code = "import json, meaning_packet as mp; print(json.dumps([mp.default_models(), mp.model_dir()[1], [str(p) for p in mp.MODEL_PLACES]]))"
    got = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(SCRIPTS), capture_output=True, text=True, timeout=100)
    assert got.returncode == 0, got.stderr[-400:]
    assert json.loads(got.stdout) == [[[None, "cls"]], None, []]


def test_file_grown_after_the_scan_is_not_read(tmp_path, monkeypatch):
    (tmp_path / "small.py").write_text("keep = 1\n", encoding="utf-8")
    (tmp_path / "grown.py").write_bytes(b"x = 1\n" * (mp.MAX_FILE_BYTES // 6 + 10))
    # The scan saw grown.py while it was still small.
    monkeypatch.setattr(mp.folder_packet, "scan", lambda root: ([("grown.py", 10), ("small.py", 9)],))
    seen = {c[0] for c in mp.chunks(tmp_path)}
    assert seen == {"small.py"}


def test_file_swapped_for_a_link_after_the_scan_is_not_read(tmp_path, monkeypatch):
    root, outside = tmp_path / "proj", tmp_path / "outside.py"
    root.mkdir()
    outside.write_text("private = 'outside the root'\n", encoding="utf-8")
    (root / "small.py").write_text("keep = 1\n", encoding="utf-8")
    try:
        os.symlink(outside, root / "swapped.py")
    except OSError:
        # Windows without the right to make links: a plain file that lstat calls a link stands in for one.
        (root / "swapped.py").write_text("private = 'outside the root'\n", encoding="utf-8")
        real = os.lstat

        def lstat(path, *args, **kwargs):
            st = real(path, *args, **kwargs)
            if Path(path).name != "swapped.py":
                return st
            return os.stat_result((stat.S_IFLNK | 0o777,) + tuple(st)[1:])

        monkeypatch.setattr(mp.os, "lstat", lstat)
    # The scan saw swapped.py while it was still a plain file.
    monkeypatch.setattr(mp.folder_packet, "scan", lambda root: ([("small.py", 9), ("swapped.py", 30)],))
    got = mp.chunks(root)
    assert {c[0] for c in got} == {"small.py"}
    assert not any("outside the root" in c[3] for c in got)


def holder(folder):
    """An Embedder with only what identity() reads: no runtime and no model is loaded."""
    e = object.__new__(mp.Embedder)
    e.pool, e.device, e.batch, e.runtime, e.folder, e.onnx = "cls", "cpu", 4, "test", folder, folder / "model.onnx"
    return e


def model_folder(tmp_path):
    (tmp_path / "model.onnx").write_bytes(b"weights")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return tmp_path


def test_file_that_vanishes_before_it_is_opened_does_not_crash_identity(tmp_path, monkeypatch):
    folder = model_folder(tmp_path)
    before = holder(folder).identity()
    stray = folder / "stray.json"
    stray.write_text("{}", encoding="utf-8")

    def opened(path, *args, **kwargs):
        if Path(path) == stray:               # another run removes it between is_file() and open()
            stray.unlink()
        return open(path, *args, **kwargs)

    monkeypatch.setattr(mp, "open", opened, raising=False)
    assert holder(folder).identity() == before


def test_temporary_file_of_another_run_does_not_change_identity(tmp_path):
    folder = model_folder(tmp_path)
    before = holder(folder).identity()
    (folder / "prefetch-device.1234.tmp").write_text("half written", encoding="utf-8")
    assert holder(folder).identity() == before


def interrupted_write(tmp_path, monkeypatch, at):
    """Write both packets over an earlier pair, with Ctrl-C just after replacement number `at` (1 is the wide packet)."""
    first = tmp_path / "out" / "r.md"
    wide = first.parent / "wide" / "r.md"
    wide.parent.mkdir(parents=True)
    first.write_text(mp.MARKER + "\nOLD MAIN\n", encoding="utf-8", newline="\n")
    wide.write_text(mp.MARKER + "\nOLD WIDE\n", encoding="utf-8", newline="\n")
    real, calls = mp.replace_file, []

    def replace_then_interrupt(tmp, path):
        real(tmp, path)
        calls.append(path)
        if len(calls) == at:
            raise KeyboardInterrupt

    monkeypatch.setattr(mp, "replace_file", replace_then_interrupt)
    try:
        mp.write_packets(first, "the report", [("app.py", 1, 1, "x = 1")], 1, 3000, 6000)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError("the interrupt did not leave write_packets")
    return first.read_text(encoding="utf-8"), wide.read_text(encoding="utf-8")


def test_interrupt_after_the_wide_packet_is_replaced_puts_the_old_one_back(tmp_path, monkeypatch):
    main, wide = interrupted_write(tmp_path, monkeypatch, 1)
    assert ("OLD MAIN" in main, "OLD WIDE" in wide) == (True, True)


def test_interrupt_after_the_main_packet_is_replaced_puts_both_old_ones_back(tmp_path, monkeypatch):
    main, wide = interrupted_write(tmp_path, monkeypatch, 2)
    assert ("OLD MAIN" in main, "OLD WIDE" in wide) == (True, True)


def test_folder_named_like_a_report_is_not_a_report(tmp_path, capsys):
    root, reports, out = project(tmp_path)
    (reports / "notes.md").mkdir()
    code = mp.main(["--keywords-only", "--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out)])
    rows = json.loads(capsys.readouterr().out)
    assert [r["report"] for r in rows] == ["r.md"]
    assert code == 0


def refused(argv, capsys):
    """The message main refuses these arguments with, or an empty string when it runs them."""
    try:
        mp.main(argv)
    except SystemExit as exc:
        return f"{exc.code} {capsys.readouterr().err}"
    capsys.readouterr()
    return ""


def test_empty_model_dir_is_refused(tmp_path, monkeypatch, capsys):
    root, reports, out = project(tmp_path)
    monkeypatch.delenv(mp.MODEL_ENV, raising=False)
    monkeypatch.setattr(mp, "missing_parts", lambda given=None: ["numpy"])     # whatever is installed, no model starts here
    for given in ("", "@mean", "  "):
        got = refused(["--model-dir", given, "--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out)], capsys)
        assert got.startswith("2 ") and "--model-dir is empty" in got, (given, got)
    assert refused(["--probe", "--model-dir", ""], capsys).startswith("2 ")


def test_note_says_keywords_only_when_every_model_fails_to_load(tmp_path, monkeypatch, capsys):
    root, reports, out = project(tmp_path)
    monkeypatch.setattr(mp, "missing_parts", lambda given=None: [])            # every part is there

    def broken(given, pool, fresh=False):
        raise RuntimeError("the runtime does not load")

    monkeypatch.setattr(mp, "fastest", broken)
    code = mp.main(["--model-dir", str(tmp_path / "model"), "--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out)])
    row = json.loads(capsys.readouterr().out)[0]
    assert (code, row["method"]) == (0, "keywords")
    assert row["note"] == "keywords only; a model did not load: RuntimeError"


def test_note_is_unchanged_while_another_model_still_ranks(tmp_path, monkeypatch, capsys):
    root, reports, out = project(tmp_path)
    monkeypatch.setattr(mp, "missing_parts", lambda given=None: [])

    class Vector:
        def __matmul__(self, other):
            return 1.0

    class Loaded:
        fell_back, device = False, "cpu"

        def __init__(self, given, device, batch, pool):
            if given.endswith("bad"):
                raise RuntimeError("this one does not load")

        def embed(self, texts):
            return [Vector() for _ in texts]

    monkeypatch.setattr(mp, "Embedder", Loaded)
    code = mp.main(["--device", "cpu", "--model-dir", str(tmp_path / "bad"), "--model-dir", str(tmp_path / "good"),
                    "--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out)])
    row = json.loads(capsys.readouterr().out)[0]
    assert (code, row["method"], row["note"]) == (0, "keywords+meaning", "a model did not load on cpu: RuntimeError")


PAD = 9


class BucketWords:
    """A tokenizer: one token per word, the word's number as its id."""

    def encode_batch(self, texts):
        return [type("Encoding", (), {"ids": [int(w) for w in text.split()]})() for text in texts]


class Session:
    """A model. Every token's hidden state is (id, 1, 0), pads included, as a real model answers for pads too.
    With whole=True the first token holds the row instead, as [CLS] does: (sum of ids seen, tokens seen,
    hidden places that hold anything but the pad id)."""

    def __init__(self, np, whole):
        self.np, self.whole, self.shapes = np, whole, []

    def run(self, names, feed):
        np = self.np
        ids, mask = feed["input_ids"], feed["attention_mask"]
        self.shapes.append(ids.shape)
        hidden = np.stack([ids, np.ones_like(ids), np.zeros_like(ids)], axis=2).astype(np.float32)
        if self.whole:
            hidden[:, 0, :] = np.stack([(ids * mask).sum(1), mask.sum(1), ((1 - mask) * (ids != PAD)).sum(1)], axis=1)
        return [hidden]


def embedder(np, device, pool):
    e = mp.Embedder.__new__(mp.Embedder)                    # no model is loaded
    e.np, e.batch, e.pool, e.budget = np, 2, pool, 128      # 128 tokens a call: two rows of 64, one of anything longer
    e.tok, e.pad, e.sess, e.device = BucketWords(), PAD, Session(np, pool == "cls"), device
    e.inputs = ["input_ids", "attention_mask"]
    return e


def unit(np, rows):
    rows = np.asarray(rows, dtype=np.float32)
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


class BucketedRowsOffline(unittest.TestCase):
    # Buckets 128, 64, 128, 64, 256, 64, visited shortest first, so the calls reorder the texts, and the
    # three short ones need two calls.
    lengths = [100, 2, 70, 3, 130, 1]

    def texts(self):
        return [" ".join(str(10 * (i + 1) + t % 7) for t in range(n)) for i, n in enumerate(self.lengths)]

    def sums(self):
        return [sum(10 * (i + 1) + t % 7 for t in range(n)) for i, n in enumerate(self.lengths)]

    def test_cls_vectors_come_back_in_input_order_with_pads_masked(self):
        import numpy as np
        want = unit(np, [(s, n, 0) for s, n in zip(self.sums(), self.lengths)])
        shapes = {}
        for device in ("cpu", "dml:0"):
            e = embedder(np, device, "cls")
            got = e.embed(self.texts())
            self.assertEqual(got.shape, (6, 3), device)
            np.testing.assert_allclose(got, want, rtol=1e-5, atol=1e-6, err_msg=device)
            shapes[device] = e.sess.shapes
        # On a card every call of a length is full; the processor gets only the rows there are.
        self.assertEqual(shapes["cpu"], [(2, 64), (1, 64), (1, 128), (1, 128), (1, 256)])
        self.assertEqual(shapes["dml:0"], [(2, 64), (2, 64), (1, 128), (1, 128), (1, 256)])

    def test_mean_vectors_count_only_real_tokens(self):
        import numpy as np
        want = unit(np, [(s / n, 1, 0) for s, n in zip(self.sums(), self.lengths)])   # a counted pad would pull towards 9
        for device in ("cpu", "dml:0"):
            got = embedder(np, device, "mean").embed(self.texts())
            np.testing.assert_allclose(got, want, rtol=1e-5, atol=1e-6, err_msg=device)

    def test_long_texts_either_side_of_a_short_one_keep_their_places(self):
        import numpy as np
        got = embedder(np, "cpu", "cls").embed(["1 " * 300, "5", "2 " * 300])
        np.testing.assert_allclose(got, unit(np, [(300, 300, 0), (5, 1, 0), (600, 300, 0)]), rtol=1e-5, atol=1e-6)


FILES = 30


class CacheVec(float):
    def __matmul__(self, other):
        return float(self) * float(other)


class Counting:
    """Stands in for mp.Embedder. The vector depends on every byte of the text and on the model."""
    calls = texts = 0

    def __init__(self, given="m", device="fake-card", batch=16, pool="cls"):
        self.given, self.device, self.pool, self.fell_back = str(given), device, pool, False

    def identity(self):
        return f"{self.given} {self.pool}"

    def embed(self, texts):
        Counting.calls += 1
        Counting.texts += len(texts)
        out = []
        for t in texts:
            digest = hashlib.sha256((self.given + t).encode()).digest()
            out.append(np.frombuffer(digest, np.uint8).astype(np.float32) / 255 if np else CacheVec(digest[0]))
        return np.stack(out) if np else out


def spent():
    got = Counting.calls, Counting.texts
    Counting.calls = Counting.texts = 0
    return got


class CacheBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root, self.out, self.cache = self.base / "proj", self.base / "out", self.base / "cache"
        self.root.mkdir()
        for i in range(FILES):
            (self.root / f"m{i}.py").write_text(f"def average_{i}(rows):\n    return sum(rows) / {i + 1}\n", encoding="utf-8")
        self.report = self.base / "a.md"
        self.report.write_text("average of rows", encoding="utf-8")
        spent()

    def main(self, out, *more, models=("one", "two"), report=None):
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(io.StringIO()), \
                unittest.mock.patch.object(mp, "Embedder", Counting), \
                unittest.mock.patch.object(mp, "missing_parts", return_value=[]):
            try:
                code = mp.main(["--root", str(self.root), "--report", str(report or self.report), "--out-dir", str(self.base / out),
                                "--device", "cuda", "--jsonl", *(x for m in models for x in ("--model-dir", m)), *more])
            except SystemExit as exc:
                return exc.code, None, None
        packet = self.base / out / "a.md"
        return code, json.loads(text.getvalue()), packet.read_bytes() if packet.is_file() else None


class NothingToRank(CacheBase):
    def failed(self, error, max_bytes=8000):
        row = mp.build_all(self.root, [self.report], self.out, max_bytes, 0, [Counting("one"), Counting("two")])[0]
        self.assertFalse(row["ok"])
        self.assertIn(error, row["error"])
        self.assertEqual((row["method"], row["ran_on"], row["models"]), ("keywords+meaning", "fake-card", 2))
        self.assertEqual(spent(), (0, 0), "embedded the project for a report that cannot get a packet")

    def test_an_empty_report_embeds_nothing(self):
        self.report.write_text("  \n", encoding="utf-8")
        self.failed("the report is empty")

    def test_a_missing_report_embeds_nothing(self):
        self.report.unlink()
        self.failed("a.md")

    def test_an_output_that_may_not_be_replaced_embeds_nothing(self):
        self.out.mkdir()
        (self.out / "a.md").write_text("my notes\n", encoding="utf-8")
        self.failed("is not a meaning packet; not replaced")
        self.assertEqual((self.out / "a.md").read_text(encoding="utf-8"), "my notes\n")

    def test_a_report_too_long_for_its_packet_embeds_nothing(self):
        self.report.write_text("average " * 500, encoding="utf-8")
        self.failed("do not fit", 2000)

    def test_one_usable_report_among_failed_ones_embeds_the_project_once(self):
        empty = self.base / "empty.md"
        empty.write_text("", encoding="utf-8")
        rows = mp.build_all(self.root, [empty, self.report], self.out, 8000, 0, [Counting("one"), Counting("two")])
        self.assertEqual([r["ok"] for r in rows], [False, True])
        self.assertEqual(spent(), (4, 2 * (FILES + 1)))


class VectorCache(CacheBase):
    def test_a_second_identical_run_embeds_only_the_report_and_writes_the_same_bytes(self):
        code, plain, packet = self.main("plain")
        self.assertEqual((code, spent()), (0, (4, 2 * (FILES + 1))))
        self.assertNotIn("vectors", plain)
        flag = "--vector-cache", str(self.cache)
        code, first, cold = self.main("cold", *flag)
        self.assertEqual((code, cold, spent()), (0, packet, (4, 2 * (FILES + 1))))
        code, second, warm = self.main("warm", *flag)
        self.assertEqual((code, warm, spent()), (0, packet, (2, 2)))
        self.assertEqual((first["vectors"], second["vectors"]),
                         ({"embedded": 2 * FILES, "reused": 0}, {"embedded": 0, "reused": 2 * FILES}))

    def test_only_a_changed_or_moved_file_is_embedded_again(self):
        flag = "--vector-cache", str(self.cache)
        self.main("one", *flag)
        spent()
        (self.root / "m3.py").write_text("def changed(rows):\n    return rows\n", encoding="utf-8")
        (self.root / "m4.py").rename(self.root / "moved.py")      # same text, but its path is part of what is embedded
        _, row, got = self.main("two", *flag)
        self.assertEqual((spent(), row["vectors"]), ((4, 6), {"embedded": 4, "reused": 2 * FILES - 4}))
        self.assertEqual(got, self.main("fresh")[2])

    def test_another_model_never_gets_these_vectors(self):
        flag = "--vector-cache", str(self.cache)
        self.main("one", *flag, models=("one",))
        self.assertEqual(self.main("two", *flag, models=("two",))[1]["vectors"], {"embedded": FILES, "reused": 0})
        self.assertEqual(self.main("mean", *flag, models=("one@mean",))[1]["vectors"], {"embedded": FILES, "reused": 0})

    def test_a_code_first_run_keeps_the_vectors_it_did_not_use(self):
        (self.root / "notes.md").write_text("average rows\n", encoding="utf-8")
        flag = "--vector-cache", str(self.cache)
        self.main("one", *flag, models=("one",))
        (self.root / "m3.py").write_text("changed = 1\n", encoding="utf-8")
        self.main("two", *flag, "--code-first", models=("one",))
        self.assertEqual(self.main("three", *flag, models=("one",))[1]["vectors"], {"embedded": 0, "reused": FILES + 1})

    def test_unused_vectors_are_dropped_beyond_the_limit_and_used_ones_never(self):
        self.cache.mkdir()
        docs = [[f"{side}{i}" for i in range(20)] for side in "ab"]
        with unittest.mock.patch.object(mp.VectorCache, "KEEP", 25):
            for part in docs:
                mp.VectorCache(self.cache).embed(Counting(), part)
            last = mp.VectorCache(self.cache)
            last.embed(Counting(), docs[1])
            self.assertEqual((last.embedded, last.reused), (0, 20))
            last.embed(Counting(), docs[0])
            self.assertEqual((last.embedded, last.reused), (15, 25))
            mp.VectorCache(self.cache).embed(Counting(), docs[0] + docs[1])      # one run that uses more than KEEP
            after = mp.VectorCache(self.cache)
            after.embed(Counting(), docs[0] + docs[1])
            self.assertEqual((after.embedded, after.reused), (0, 40))

    def test_a_damaged_cache_is_embedded_again(self):
        flag = "--vector-cache", str(self.cache)
        packet = self.main("one", *flag, models=("one",))[2]
        file, = self.cache.iterdir()
        whole = file.read_bytes()
        flipped = bytearray(whole)
        flipped[len(whole) // 2] ^= 1
        for damaged in (b"", b"junk", whole[:-40], bytes(flipped)):
            file.write_bytes(damaged)
            _, row, again = self.main("two", *flag, models=("one",))
            self.assertEqual((row["vectors"]["embedded"], again), (FILES, packet))
            self.assertEqual(self.main("three", *flag, models=("one",))[1]["vectors"]["embedded"], 0)

    def test_a_cache_that_cannot_be_saved_still_gives_the_packet_and_a_note(self):
        real = os.replace

        def full(src, dst):                       # packets are put in place with os.replace too, and those must work
            if str(dst).endswith(".npz"):
                raise OSError("disk full")
            real(src, dst)
        with unittest.mock.patch.object(mp.os, "replace", side_effect=full):
            code, row, packet = self.main("one", "--vector-cache", str(self.cache), models=("one",))
        self.assertEqual(code, 0)
        self.assertIn("vector cache was not saved", row["note"])
        self.assertTrue(packet)
        self.assertEqual(list(self.cache.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "only Windows refuses for a moment, and only there is it tried again: elsewhere a refusal is permanent")
    def test_a_file_held_for_a_moment_is_still_saved(self):
        real, tries = mp.os.replace, []

        def held(*paths):
            tries.append(paths)
            if len(tries) < 3:
                raise PermissionError("held")
            real(*paths)
        with unittest.mock.patch.object(mp.os, "replace", held):
            _, row, _ = self.main("one", "--vector-cache", str(self.cache), models=("one",))
        self.assertNotIn("note", row)
        self.assertEqual(len(list(self.cache.glob("*.npz"))), 1)

    def test_the_cache_holds_no_project_text_or_path(self):
        self.main("one", "--vector-cache", str(self.cache))
        files = list(self.cache.iterdir())
        self.assertEqual(len(files), 2)
        for file in files:
            self.assertRegex(file.name, r"\A[0-9a-f]{32}\.npz\Z")
            with np.load(file, allow_pickle=False) as f:      # read as stored: text in an array or compressed is seen too
                arrays = {name: f[name] for name in f.files}
            self.assertEqual({name: (a.dtype, a.shape) for name, a in arrays.items()},
                             {"keys": (np.dtype(np.uint8), (FILES, 16)), "vecs": (np.dtype(np.float32), (FILES, 32))})
            with zipfile.ZipFile(file) as z:
                stored = b"".join(z.read(name) for name in z.namelist())
            for word in ("average", "m3.py"):
                for coding in ("utf-8", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
                    self.assertNotIn(word.encode(coding), stored, f"{word} as {coding}")

    def refused(self, value, why, *more):
        before, said = sorted(self.base.rglob("*")), io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch.object(mp, "Embedder", side_effect=AssertionError("a model was loaded")), \
                unittest.mock.patch.object(mp, "missing_parts", return_value=[]), self.assertRaises(SystemExit) as stop:
            mp.main(["--root", str(self.root), "--report", str(self.report), "--out-dir", str(self.out),
                     "--device", "cuda", "--model-dir", "one", "--vector-cache", value, *more])
        self.assertEqual(stop.exception.code, 2)
        self.assertIn(why, said.getvalue())
        self.assertEqual(sorted(self.base.rglob("*")), before)

    def test_an_empty_folder_name_is_refused(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.base)
        for value in ("", "  "):
            with self.subTest(value=value):
                self.refused(value, "is empty")

    def test_a_folder_inside_the_project_is_refused(self):
        inside = [self.root, self.root / "new" / "cache", self.base / "other" / ".." / "proj" / "cache"]
        if os.name == "nt":
            inside += [Path(str(self.root).swapcase()) / "cache", Path("\\\\?\\" + str(self.root.resolve())) / "cache"]
        for value in inside:
            with self.subTest(value=str(value)):
                self.refused(str(value), "inside --root")

    def test_a_link_into_the_project_is_refused(self):
        link = self.base / "link"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.root), str(link))      # needs no special right, unlike a symlink
        else:
            link.symlink_to(self.root, target_is_directory=True)
        self.refused(str(link / "cache"), "inside --root")

    def test_a_folder_beside_the_project_with_a_longer_name_is_used(self):
        beside = self.base / "proj-cache"
        self.assertEqual(self.main("one", "--vector-cache", str(beside), models=("one",))[0], 0)
        self.assertEqual(len(list(beside.glob("*.npz"))), 1)

    def test_it_is_refused_where_nothing_is_embedded_here(self):
        # exit 2 is every usage error (--live-index also refuses --device), so each refusal is told by its own words
        for other in (("--live-index", str(self.base)), ("--keywords-only",)):
            with self.subTest(other=other[0]):
                self.refused(str(self.cache), "--vector-cache is for meaning ranking", *other)
        self.refused(str(self.report), "--vector-cache cannot be used")
        self.assertFalse(self.cache.exists())


class Identity(unittest.TestCase):
    def test_it_follows_the_model_files_content_and_not_the_timing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for name in ("model.onnx", "model.onnx_data", "tokenizer.json"):
                (d / name).write_bytes(b"1")
            e = object.__new__(mp.Embedder)
            e.folder, e.onnx, e.pool, e.device, e.batch, e.runtime = d, d / "model.onnx", "cls", "cpu", 16, "1"
            seen = [e.identity()]
            (d / mp.CHOICE_FILE).write_text("{}", encoding="utf-8")
            self.assertEqual(e.identity(), seen[0])
            for name in ("model.onnx", "model.onnx_data", "tokenizer.json"):
                (d / name).write_bytes(b"2")
                seen.append(e.identity())
            for field, value in (("pool", "mean"), ("device", "dml:0"), ("batch", 8), ("runtime", "2")):
                setattr(e, field, value)
                seen.append(e.identity())
            self.assertEqual(len(set(seen)), len(seen))


class RefusedForItsOwnReason(CacheBase):
    def run_main(self, *more):
        """(exit code, stderr, times the holder was asked). No --device or --model-dir, which --live-index refuses too."""
        said, rows = io.StringIO(), [{"ok": True}]
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch.object(mp, "build_live", return_value=rows) as holder, \
                unittest.mock.patch.object(mp, "Embedder", side_effect=AssertionError("a model was loaded")), \
                unittest.mock.patch.object(mp, "missing_parts", return_value=[]):
            try:
                code = mp.main(["--root", str(self.root), "--report", str(self.report), "--out-dir", str(self.out), *more])
            except SystemExit as exc:
                code = exc.code
        return code, said.getvalue(), holder.call_count

    def both(self, *other):
        self.assertEqual(self.run_main(*other)[0], 0, "the control must pass, or exit 2 below proves nothing")
        asked = self.run_main(*other)[2]
        code, said, again = self.run_main(*other, "--vector-cache", str(self.cache))
        self.assertEqual(code, 2)
        self.assertIn("--vector-cache is for meaning ranking", said)
        self.assertFalse(self.cache.exists())
        return asked, again

    def test_a_live_index_run_is_refused_only_because_of_the_cache_flag(self):
        self.assertEqual(self.both("--live-index", str(self.base)), (1, 0), "the holder is asked without the flag, never with it")

    def test_a_keywords_only_run_is_refused_only_because_of_the_cache_flag(self):
        self.assertEqual(self.both("--keywords-only"), (0, 0))
        self.assertTrue((self.out / "a.md").is_file(), "the control wrote its packet")
