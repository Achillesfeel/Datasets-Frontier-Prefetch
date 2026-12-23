"""Offline tests for meaning_packet.py. The keyword path needs only the standard library and is tested in full.
The meaning path is tested with a stand-in embedder, so no model, graphics card or extra package is needed."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("meaning_packet", scripts / "meaning_packet.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)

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


if __name__ == "__main__":
    unittest.main()
