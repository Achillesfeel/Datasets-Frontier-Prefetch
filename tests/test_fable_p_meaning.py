"""Offline tests for faults found in a review of meaning_packet.py. Models are stand-ins: nothing is downloaded."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
import unittest.mock

try:
    import numpy as np
except ImportError:
    np = None

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("meaning_packet", scripts / "meaning_packet.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)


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
    def test_a_report_with_no_room_for_a_line_does_not_grind_through_the_project(self):  # F184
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
    def test_a_report_in_another_alphabet_finds_its_code(self):  # F185
        self.write("proj/z.py", "# повторная загрузка файла\nx = 1\n")
        row = self.build(self.write("reports/r.md", "Почему загрузка не работает?"))[0]
        self.assertTrue(row["ok"], row)
        text = (self.out / "r.md").read_text(encoding="utf-8")
        self.assertIn("### z.py", text.split("\n### ", 1)[0] + "\n### " + text.split("\n### ")[1])

    def test_ascii_words_are_cut_as_before(self):
        self.assertEqual(mp.words("parseHTMLPage my_var2 HTTP 9abc ab running"),
                         ["parse", "htmlpage", "var2", "http", "abc", "running"])
        self.assertEqual(mp.code_words("running files being uses where"), ["running", "files", "being", "uses", "runn", "file"])

    def test_a_word_only_the_gate_knows_is_a_miss_not_the_first_files(self):  # F195
        row = self.build(self.write("reports/r.md", "averages"))[0]
        self.assertTrue(row.get("no_match"), row)


class Fusion(Base):
    def test_a_chunk_with_no_keyword_gets_nothing_from_its_place_in_the_project(self):  # F192
        for i in range(400):
            self.write(f"proj/f{i:03}.py", "plain = 1\n" if i < 399 else "target = 1\n")
        self.build(self.write("reports/r.md", "report average"), embedders=[Model()], max_bytes=2000)
        shown = [b.split(" ")[0] for b in (self.out / "r.md").read_text(encoding="utf-8").split("\n### ")[1:]]
        self.assertEqual(set(shown[:2]), {"app.py", "f399.py"})


class ModelFailsWhileRunning(Base):  # F196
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
    def test_a_failed_wide_packet_leaves_no_new_main_packet(self):  # F193
        self.write("out/wide", "a file where the folder should go")
        row = self.build(wide=20_000)[0]
        self.assertFalse(row["ok"])
        self.assertEqual([p.name for p in self.out.iterdir()], ["wide"])

    def test_an_interrupted_write_leaves_the_old_packet_whole(self):  # F193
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
    def test_an_interrupted_vector_cache_leaves_no_partial_file(self):  # F189
        def cut(fh, **arrays):
            fh.write(b"half")
            raise KeyboardInterrupt
        before = sorted(p.name for p in self.base.iterdir())
        with unittest.mock.patch.object(np, "savez", cut), self.assertRaises(KeyboardInterrupt):
            mp.VectorCache(self.base).save(self.base / "v.npz", {b"k" * 16: np.zeros(3, np.float32)}, [b"k" * 16])
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), before)    # no half v.npz either, under any name


class ReportsInsideTheProject(Base):
    def test_reports_and_earlier_packets_are_not_the_code_they_ask_for(self):  # F194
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

    def test_a_choice_file_that_is_not_an_object_is_timed_again(self):  # F190
        for text in ("null", "[]", "3"):
            self.write(mp.CHOICE_FILE, text)
            self.assertEqual(self.fastest(5.0), ("cpu", {"cpu": 5.0}))

    def test_a_run_where_no_device_worked_is_not_kept_as_a_choice(self):  # F191
        self.assertEqual(self.fastest(None), ("cpu", {}))
        self.assertFalse((self.base / mp.CHOICE_FILE).exists())
        self.fastest(5.0)
        self.assertEqual(json.loads((self.base / mp.CHOICE_FILE).read_text())["fastest"], "cpu")

    def test_bad_batch_and_device_values_are_refused(self):  # F199, F200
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
class OneQuestionOnTheProcessor(unittest.TestCase):  # F187, F192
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


if __name__ == "__main__":
    unittest.main()
