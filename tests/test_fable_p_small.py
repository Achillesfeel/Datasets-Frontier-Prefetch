"""Offline checks for the reviewed faults in bridge.py, embed.py, reservation.py, questions.py and job_packet.py.
No model, card or network is used: the holder and the model session are small stand-ins."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import job_packet as job  # noqa: E402
import questions as q  # noqa: E402
import reservation  # noqa: E402

HAS_NUMPY = importlib.util.find_spec("numpy") is not None
WINDOWS = os.name == "nt"


def temp(case):
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    return Path(tmp.name).resolve()


def link_folder(case, target, link):
    try:
        if WINDOWS:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except PermissionError:
        case.skipTest("host denied creation of the directory link fixture")


class Holder(BaseHTTPRequestHandler):
    """Records each request and answers with whatever the test set."""
    seen, answer, status, extra = [], b"{}", 200, 0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Holder.seen.append((self.path, self.headers["X-Token"], body))
        self.send_response(Holder.status)
        self.send_header("Content-Length", str(len(Holder.answer) + Holder.extra))
        self.end_headers()
        self.wfile.write(Holder.answer)

    def log_message(self, *a):
        pass


class Bridge(unittest.TestCase):
    TOKEN = "tok-7f3a9"                               # found in the output in any form: bare, quoted or inside a longer text

    def setUp(self):
        self.dir = temp(self)
        self.server = HTTPServer(("127.0.0.1", 0), Holder)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        Holder.seen, Holder.answer, Holder.status, Holder.extra = [], b"{}", 200, 0
        self.live(json.dumps({"port": self.server.server_port, "token": self.TOKEN}))

    def live(self, text):
        (self.dir / "LIVE.json").write_text(text, encoding="utf-8")

    def run_bridge(self, *args, **env):
        r = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / "bridge.py"), str(self.dir), *args], capture_output=True,
                           timeout=60, stdin=subprocess.DEVNULL, env={**os.environ, **env})
        return r.returncode, r.stdout.decode("utf-8"), r.stderr.decode("utf-8", "replace")

    def assert_not_live(self, *args):
        code, out, err = self.run_bridge(*args)
        self.assertEqual((code, err), (3, ""), out)
        self.assertIs(json.loads(out)["live"], False)
        self.assertNotIn(self.TOKEN, out)

    def test_a_broken_notice_is_not_live(self):                                       # F106
        for text in ("", '{"port": 1', "{}", '{"port": 5}', "[]", '{"port": "x", "token": "tok-7f3a9"}', '{"port": 99999999, "token": "tok-7f3a9"}'):
            with self.subTest(text=text):
                self.live(text)
                self.assert_not_live("status")

    def test_a_broken_answer_is_not_live(self):                                       # F106
        for answer, extra in ((b"<html>", 0), (b'{"live": true}', 50)):
            with self.subTest(answer=answer):
                Holder.answer, Holder.extra = answer, extra
                self.assert_not_live("status")

    def test_a_proxy_never_sees_the_request(self):                                    # F106
        proxy = "http://127.0.0.1:9"
        code, out, _ = self.run_bridge("status", HTTP_PROXY=proxy, http_proxy=proxy, NO_PROXY="", no_proxy="")
        self.assertEqual((code, json.loads(out)), (0, {}))
        self.assertEqual(Holder.seen, [("/status", self.TOKEN, {})])

    def test_a_refusal_and_a_large_answer(self):
        Holder.answer, Holder.status = b"no", 403
        self.assertEqual(self.run_bridge("status")[:2], (4, "no\n" if not WINDOWS else "no\r\n"))
        Holder.answer, Holder.status = json.dumps({"x": "y" * 3_000_000}).encode(), 200
        code, out, _ = self.run_bridge("status")
        self.assertEqual((code, len(json.loads(out)["x"])), (0, 3_000_000))

    def test_a_flag_name_can_be_the_text(self):                                       # F107
        Holder.answer = b'{"places_in_all": 0, "shown": [], "packet": "p"}'
        for args, want in ((("find", "--limit"), {"text": "--limit", "limit": 20}),
                           (("find", "--limit", "--limit", "5"), {"text": "--limit", "limit": 5}),
                           (("find", "--out"), {"text": "--out", "limit": 20}),
                           (("confirm", "cli.py", "40", "--out"), {"path": "cli.py", "line": 40, "quote": "--out"}),
                           (("ask", "--limit", "--max-bytes", "900"), {"report": "--limit", "max_bytes": 900})):
            with self.subTest(args=args):
                Holder.seen = []
                self.assertEqual(self.run_bridge(*args)[0], 0)
                self.assertEqual(Holder.seen[0][2], want)

    def test_flags_still_work_before_or_after_the_text(self):
        Holder.answer = b'{"places_in_all": 0, "shown": [], "packet": "p"}'
        for args in (("find", "x", "--limit", "5"), ("find", "--limit", "5", "x")):
            Holder.seen = []
            self.assertEqual(self.run_bridge(*args)[0], 0)
            self.assertEqual(Holder.seen[0][2], {"text": "x", "limit": 5})
        out = self.dir / "a.md"
        self.assertEqual(self.run_bridge("ask", "--out", str(out), "x", "--max-bytes", "900")[0], 0)
        self.assertEqual((out.read_text(), Holder.seen[-1][2]), ("p", {"report": "x", "max_bytes": 900}))
        code, text, _ = self.run_bridge("find", "x", "--limit")
        self.assertEqual((code, text.splitlines()[0]), (2, "--limit needs a value"))

    def test_a_quote_split_by_the_shell_is_refused(self):                             # F108
        Holder.answer = b'{"confirmed": true, "note": "n", "places_in_all": 0, "shown": [], "packet": "p"}'
        for args in (("confirm", "a.py", "10", "return ", "ok if x"), ("lines", "a.py", "1", "2", "3"),
                     ("find", "two", "words"), ("ask", "two", "words"), ("copies", "a.py", "b.py"), ("status", "x"),
                     ("confirm", "a.py", "10"), ("find",)):
            with self.subTest(args=args):
                code, out, _ = self.run_bridge(*args)
                self.assertEqual(code, 2, out)
                self.assertIn("bridge.py INDEX status", out)
        self.assertEqual(Holder.seen, [])

    def test_the_client_starts_without_an_http_library(self):                         # F105
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import bridge; bridge.call(sys.argv[2], '/status', {});"
                "print(sorted({'urllib.request', 'http.client', 'ssl', 'email'} & set(sys.modules)))")
        r = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(SCRIPTS), str(self.dir)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "[]", r.stderr)


@unittest.skipUnless(HAS_NUMPY, "needs numpy")
class Embed(unittest.TestCase):
    def gpu(self, device, provider):
        import embed
        import numpy as np
        g = embed.Gpu.__new__(embed.Gpu)
        shapes = []

        def run(_, feed):
            ids = feed["input_ids"]
            shapes.append(ids.shape)
            return [np.stack([ids[:, :1] + 1, ids[:, 1:2] + 2], axis=2).astype(np.float32)]
        g.tok = types.SimpleNamespace(encode_batch=lambda texts: [types.SimpleNamespace(ids=[len(t), 7, 9]) for t in texts])
        g.sess = types.SimpleNamespace(run=run, get_providers=lambda: [provider])
        g.device, g.pad, g.inputs, g.pool, g.budget, g.buckets = device, 0, ["input_ids"], "cls", 4096, [64, 128, 256]
        g.fixed = provider != "CPUExecutionProvider"
        g.seconds, g.chunks, g.tokens = {"tokenise": 0.0, "card": 0.0}, 0, 0
        return g, shapes

    def test_a_short_batch_on_the_processor_runs_only_its_rows(self):                 # F117
        import numpy as np
        texts = ["x" * n for n in range(1, 71)]
        cpu, cpu_shapes = self.gpu("cpu", "CPUExecutionProvider")
        card, card_shapes = self.gpu("cuda", "CUDAExecutionProvider")
        self.assertTrue(np.array_equal(cpu.embed(texts), card.embed(texts)))
        self.assertEqual(cpu_shapes, [(64, 64), (6, 64)])
        self.assertEqual(card_shapes, [(64, 64), (64, 64)])                 # one fixed shape: compiled once

    def test_memory_of_the_first_of_two_cards(self):                                  # F119
        import embed
        for out, want in (("1024, 24576\n300, 8192\n", (1024, 24576)), ("5, 6\n", (5, 6)), ("", (None, None))):
            with unittest.mock.patch.object(embed.subprocess, "run", return_value=types.SimpleNamespace(stdout=out)):
                self.assertEqual(embed.card_memory(), want)


class Reserve(unittest.TestCase):
    def test_the_probe_creates_nothing_and_needs_a_file(self):                        # F226
        d = temp(self)
        for path in (d / "vectors-00009.npy", d / "none" / "a", d):
            with self.subTest(path=path):
                self.assertFalse(reservation.blocked(path))
        self.assertEqual(list(d.iterdir()), [])

    @unittest.skipUnless(WINDOWS, "reservations exist on Windows only")
    def test_a_failed_reservation_leaves_a_note(self):                                # F225
        d = temp(self)
        for name in ("files.jsonl", "texts-00001.json", "texts-00002.json"):
            (d / name).write_text("x")
        with open(d / "files.jsonl", "ab"), open(d / "texts-00001.json", "ab"):
            r = reservation.Reservation(d)
            self.addCleanup(r.release)
            self.assertEqual(r.hold_all(), 1)
            r.open_append()
        self.assertIsNone(r.append_handle)
        self.assertEqual(len(r.notes), 2, r.notes)
        for note, name in zip(r.notes, ("texts-00001.json", "files.jsonl")):
            self.assertIn(name, note)
            self.assertIn("error 32", note)
        self.assertTrue(reservation.blocked(d / "texts-00002.json"))


class Citations(unittest.TestCase):
    def verdict(self, rel, content, line, quote=None):
        root = temp(self)
        (root / rel).write_text(content, encoding="utf-8", newline="\n")
        lines = content.split("\n")
        quote = quote or lines[line - 1].strip()
        body = ("x\n## Code chosen for this report, most relevant first\n\n### " + f"{rel} lines 1-{len(lines)}\n"
                + "".join(f"{n:5}  {s}\n" for n, s in enumerate(lines, 1)))
        return q.verify(root, body, dict(file=rel, line=line, quote=quote))

    def check(self, rel, content, want):
        for line, expected in want.items():
            with self.subTest(rel=rel, line=line, text=content.split("\n")[line - 1]):
                self.assertEqual(self.verdict(rel, content, line), expected)

    def test_hash_marks_in_hash_comment_languages(self):                              # F222
        self.check("a.py", "#!/usr/bin/env python\n#!important: keep order\n#[TODO] remove\nx = 1\n",
                   {1: True, 2: "non_code", 3: "non_code", 4: True})
        self.check("a.rs", "#[derive(Debug)]\n#![allow(x)]\n", {1: True, 2: True})

    def test_python_docstring_lines(self):                                            # F222
        text = ('"""Module.\nReturns the cached value.\n"""\nSQL = """\nSELECT 1\n"""\ndef f(): "doc"\n\n\nclass A:\n'
                '    \'\'\'One.\n\n    Two "quoted".\'\'\'\n    x = 1\n')
        self.check("a.py", text, {1: "non_code", 2: "non_code", 3: "non_code", 5: True, 7: True, 11: "non_code", 13: "non_code", 14: True})
        self.check("b.py", 'print "old python"\nx = 1\n', {1: True, 2: True})          # does not parse: judged by the line alone

    def test_block_comment_lines(self):                                               # F222
        text = ("/**\n * Validates the token\n   plain words\n */\nint a = b\n  * c;\nfoo(\"src/*.js\");\nbar();\n/* one */\nbaz();\n"
                "/* two\n   end */ qux();\n")
        self.check("a.js", text, {1: "non_code", 2: "non_code", 3: "non_code", 4: "non_code", 5: True, 6: True, 7: True, 8: True,
                                  9: "non_code", 10: True, 11: "non_code", 12: True})

    def test_other_line_comments(self):                                               # F222
        self.check("a.sql", "-- the limit\nSELECT 1;\n", {1: "non_code", 2: True})
        self.check("a.lua", "-- the limit\nx = 1\n", {1: "non_code", 2: True})
        self.check("a.c", "--x;\n", {1: True})

    def test_a_receipt_may_hold_a_unicode_line_separator(self):                       # F223
        t = temp(self)
        a = argparse.Namespace(root=t / "src", job=t / "job", source=t / "packets", size=4, retry=None)
        a.root.mkdir()
        a.source.mkdir()
        (a.root / "a.py").write_text("x = 1\n")
        (a.source / "p.md").write_text(q.meaning_packet.MARKER + "\n\n## Code chosen for this report, most relevant first\n\n"
                                       "### a.py lines 1-1\n    1  x = 1\n")
        q.pack(a)
        (a.job / "out").mkdir()
        (a.job / "out" / "batch-0001.answer.md").write_text(json.dumps(
            [dict(id=1, status="complete", answer="x", file="a.py", line=1, quote="x = 1")]))
        for mark in ("\u2028", "\u2029", "\x85"):
            (a.job / "out" / "results.jsonl").write_text(json.dumps(
                {"answer": "batch-0001.answer.md", "ok": True, "note": "a" + mark + "b"}, ensure_ascii=False) + "\n\n", encoding="utf-8")
            self.assertEqual(q.check(a)[1], 0)


class JobPacket(unittest.TestCase):
    def setUp(self):
        self.base = temp(self)

    def project(self, at, names=("one.py",)):
        root = self.base / at
        for name in names:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(b"a = 1\n")
        (self.base / "files.json").write_text(json.dumps(list(names)))
        return root

    def build(self, root, out, files=None):
        return job.build(root, files or self.base / "files.json", out, 300_000)

    def test_where_the_project_is_kept_does_not_matter(self):                         # F159
        for n, folder in enumerate((".cache/checkouts/app", "node_modules/app", "credentials-service/app")):
            with self.subTest(folder=folder):
                root = self.project(folder)
                out = self.base / ".cache" / "jobs" / str(n)
                self.assertEqual(self.build(root, out)["files"], 1)
                self.assertTrue((out / "src" / "one.py").is_file())

    def test_secret_folders_and_names_are_still_refused(self):
        for folder in (".ssh/app", "credentials/app", ".aws"):
            with self.subTest(folder=folder), self.assertRaisesRegex(ValueError, "excluded"):
                self.build(self.project(folder), self.base / "job")
        root = self.project("app")
        (self.base / "secrets.json").write_text('["one.py"]')
        with self.assertRaisesRegex(ValueError, "excluded"):
            self.build(root, self.base / "job", self.base / "secrets.json")
        for name in ("credentials/x", ".cache/x", "node_modules/x.js", ".env"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "excluded"):
                self.build(self.project("app", (name,)), self.base / "job")

    def test_a_link_above_the_project_is_followed(self):                              # F160
        self.project("real/app")
        link_folder(self, self.base / "real", self.base / "link")
        (self.base / "real" / "files.json").write_text('["one.py"]')
        got = self.build(self.base / "link" / "app", self.base / "link" / "job", self.base / "link" / "files.json")
        self.assertEqual(Path(got["out"]), self.base / "real" / "job")
        with self.assertRaisesRegex(ValueError, "outside"):                 # the link cannot hide an output inside the project
            self.build(self.base / "real", self.base / "link" / "job2")
        with self.assertRaisesRegex(ValueError, "link or junction"):        # a project folder that is itself a link
            self.build(self.base / "link", self.base / "job")

    def test_a_folder_swapped_for_a_link_after_the_check_is_refused(self):            # F161
        root = self.project("app", ("docs/a.md",))
        (self.base / "private").mkdir()
        (self.base / "private" / "a.md").write_bytes(b"hidden\n")
        real = job.checked_path

        def swapped(path, *more):
            found = real(path, *more)
            if Path(path).name == "a.md":
                (root / "docs").rename(root / "old")
                link_folder(self, self.base / "private", root / "docs")
            return found
        with unittest.mock.patch.object(job, "checked_path", swapped), self.assertRaisesRegex(ValueError, "changed"):
            self.build(root, self.base / "job")

    @unittest.skipUnless(WINDOWS, "another spelling of one Windows folder")
    def test_an_output_inside_the_project_by_another_spelling_is_refused(self):       # F162
        root = self.project("app")
        with self.assertRaisesRegex(ValueError, "outside"):
            self.build(root, Path("\\\\?\\" + str(root / "job")))
        self.assertEqual([p.name for p in root.iterdir()], ["one.py"])

    def test_a_failed_run_leaves_no_new_folder(self):                                 # F163
        root = self.project("app")
        (self.base / "files.json").write_text('["one.py", "absent.py"]')
        (self.base / "kept").mkdir()
        for out in ("new/deep/job", "kept/new/job"):
            with self.assertRaises(OSError):
                self.build(root, self.base / out)
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ["app", "files.json", "kept"])
        self.assertEqual(list((self.base / "kept").iterdir()), [])

    @unittest.skipUnless(WINDOWS, "needs a file system that ignores case and reports the stored name")
    def test_a_name_in_another_case_is_refused(self):                                 # F164
        root = self.project("app", ("README.md",))
        (self.base / "files.json").write_text('["readme.md"]')
        with self.assertRaisesRegex(ValueError, "README.md"):
            self.build(root, self.base / "job")


if __name__ == "__main__":
    unittest.main()
