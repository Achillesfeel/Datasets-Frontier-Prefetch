"""What a one-off meaning_packet.py run embeds: nothing when no report can get a packet, and with --vector-cache only
the chunks no earlier run embedded. The embedder is a stand-in that counts its calls and texts."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock
import zipfile

try:
    import numpy as np
except ImportError:
    np = None

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("meaning_packet", scripts / "meaning_packet.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)

FILES = 30


class Vec(float):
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
            out.append(np.frombuffer(digest, np.uint8).astype(np.float32) / 255 if np else Vec(digest[0]))
        return np.stack(out) if np else out


def spent():
    got = Counting.calls, Counting.texts
    Counting.calls = Counting.texts = 0
    return got


class Base(unittest.TestCase):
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


class NothingToRank(Base):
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


@unittest.skipIf(np is None, "vectors need numpy")
class VectorCache(Base):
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


if __name__ == "__main__":
    unittest.main()
