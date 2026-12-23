"""A numbered line in a packet is the line git, an editor and enumerate(open(path)) show (finding P2-1).
str.splitlines() also breaks at form feeds, \\x1c to \\x1e, \\x85, U+2028 and U+2029, so numbers drifted."""
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("meaning_packet", scripts / "meaning_packet.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)
import job_packet  # noqa: E402
import packet  # noqa: E402

# Every odd separator sits inside a line; each line ends with CRLF.
ODD = ["a = 1", "\x0c", "b = 2\x1cc\x1dd\x1ee", "f = 3\x85g", "h = 4\u2028i", "j = 5\u2029k", "target_marker = 6"]
# job_packet refuses every odd separator, each with its own name, so its file holds none.
JOB = ["a = 1", "", "target_marker = 3"]


def truth(path):
    """Lines as Python's own text reading numbers them (universal newlines: \\n, \\r\\n, \\r only)."""
    with open(path, encoding="utf-8") as f:
        return {n: line.rstrip("\r\n") for n, line in enumerate(f, 1)}


def numbered(text):
    """(path, number, text) for every numbered line under a '### path lines a-b' or '### path' heading."""
    out, rel = [], None
    for s in text.split("\n"):
        if s.startswith("### "):
            rel = re.sub(r" lines \d+-\d+$", "", s[4:])
        elif rel and re.match(r" *\d+  ", s):
            n, _, rest = s.lstrip(" ").partition("  ")
            out.append((rel, int(n), rest))
    return out


class LineNumbers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "proj"
        self.root.mkdir()
        self.src = self.root / "odd.py"
        self.src.write_bytes("".join(s + "\r\n" for s in ODD).encode("utf-8"))

    def test_fixture_is_what_an_editor_shows(self):
        self.assertEqual(list(truth(self.src).values()), ODD)
        self.assertEqual(packet.read_lines(self.src)[0], ODD)

    def test_meaning_chunks_number_lines_like_the_file(self):
        text = packet.decode(self.src.read_bytes())[0]
        spans = [(a, b) for a, b, _, _ in mp.file_chunks(text)]
        self.assertEqual(spans, [(1, len(ODD))])

    def check_packet(self, code_first):
        (self.base / "r").mkdir(exist_ok=True)
        report = self.base / "r" / "q.md"
        report.write_text("Where is target_marker set?", encoding="utf-8")
        out = self.base / ("cf" if code_first else "kw")
        row = mp.build_all(self.root, [report], out, 8000, 0, code_first=code_first)[0]
        self.assertTrue(row["ok"], row)
        shown = numbered((out / "q.md").read_bytes().decode("utf-8"))
        want = truth(self.src)
        self.assertIn(("odd.py", len(ODD), "target_marker = 6"), shown)
        self.assertEqual([(n, s) for _, n, s in shown], [(n, want[n]) for _, n, _ in shown])

    def test_meaning_packet_lines_match_the_file(self):
        self.check_packet(False)

    def test_code_first_packet_lines_match_the_file(self):
        self.check_packet(True)

    def test_render_and_compact_keep_odd_characters_inside_a_line(self):
        body = "x\x0cy\nz\u2028w"
        self.assertEqual(list(mp.compact([("a.py", 1, 2, body)])), [("a.py", 1, 2, body)])
        text = mp.render([("a.py", 1, 2, body)], 4000)
        self.assertEqual([(n, s) for _, n, s in numbered(text)], [(1, "x\x0cy"), (2, "z\u2028w")])

    def test_live_chunks_accept_odd_characters_inside_a_line(self):
        cs, _ = mp.live_chunks({"chunks": [["a.py", 1, 2, "x\x0cy\nz\u2028w"]], "searched": 1})
        self.assertEqual(len(cs), 1)

    def test_job_packet_lines_match_the_file(self):
        src = self.root / "job.py"
        src.write_bytes("".join(s + "\r\n" for s in JOB).encode("utf-8"))
        files = self.base / "files.json"
        files.write_text(json.dumps(["job.py"]), encoding="utf-8")
        job_packet.build(self.root, files, self.base / "job", 300_000)
        shown = numbered((self.base / "job" / "packet.md").read_bytes().decode("utf-8"))
        want = truth(src)
        self.assertEqual([(n, s) for _, n, s in shown], sorted(want.items()))

    def test_job_packet_refuses_each_odd_separator(self):
        files = self.base / "files.json"
        files.write_text(json.dumps(["job.py"]), encoding="utf-8")
        for mark in "\x0c\x1c\x1d\x1e\x85\u2028\u2029":
            with self.subTest(mark=f"U+{ord(mark):04X}"):
                (self.root / "job.py").write_bytes(f"a = 1{mark}b\r\ntarget_marker = 2\r\n".encode("utf-8"))
                with self.assertRaisesRegex(ValueError, f"control characters in job.py: U\\+{ord(mark):04X}$"):
                    job_packet.build(self.root, files, self.base / "job", 300_000)
                self.assertFalse((self.base / "job").exists())


class Agreement(unittest.TestCase):
    """The grouped check and the live index number lines exactly as the packets do (review follow-up to P2-1)."""

    SOURCE = "a = 1\u2028b\ntarget = 2\n"

    def test_question_check_accepts_the_line_after_a_separator(self):
        import questions
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()                 # as questions.py check passes it: a short name (RUNNER~1) is another path
            (root / "m.py").write_bytes(self.SOURCE.encode())
            body = ("report\n## Code chosen for this report, most relevant first\n\n### m.py lines 1-2\n"
                    "    1  a = 1\u2028b\n    2  target = 2\n")
            self.assertIs(questions.verify(root, body, {"file": "m.py", "line": 2, "quote": "target = 2"}), True)
            self.assertIs(questions.verify(root, body, {"file": "m.py", "line": 3, "quote": "target = 2"}), False)

    def test_live_index_confirms_on_the_same_line_number(self):
        from test_holder_refresh import bare, holder
        if holder is None:
            self.skipTest("numpy or onnxruntime missing")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "m.py").write_bytes(self.SOURCE.encode())
            held = bare(d)
            out = held.confirm("m.py", 2, "target = 2")
            self.assertTrue(out["confirmed"])
            self.assertTrue(out["on_that_exact_line"], out)
            self.assertEqual(held.fresh_lines("m.py", 2, 2)["lines"], [[2, "target = 2"]])


class HashLines(unittest.TestCase):
    """'#' starts a comment only where the language says so (review follow-up to P2-4)."""

    def test_hash_is_code_outside_hash_comment_languages(self):
        import questions
        for rel, quote in (("src/lib.rs", '#[cfg(feature = "fast")]'), ("App.swift", "#if DEBUG"), ("run.sh", "#!/bin/sh"),
                           ("a.c", "#include <stdio.h>"), ("tool.py", "#!/usr/bin/env python3")):
            self.assertFalse(questions.comment(rel, quote), (rel, quote))
        for rel, quote in (("tool.py", "# a note"), ("run.sh", "# a note"), ("a.c", "// a note"), ("a.js", "/* a note */"),
                           ("tool.py", '"""Docstring."""')):
            self.assertTrue(questions.comment(rel, quote), (rel, quote))


if __name__ == "__main__":
    unittest.main()
