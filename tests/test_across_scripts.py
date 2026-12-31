"""Rules that several scripts share: line numbers, size notes, odd paths, devices and refusals. Offline."""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest import mock

import pytest

import bridge
import count
import folder_packet as fp
import holder
import index
import job_packet
import job_packet as job
import lane
import meaning_packet
import meaning_packet as mp
import packet
import prefetch
import questions
import questions as q
import reservation

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


def built(tmp_path, monkeypatch):
    """A project of two files, indexed with a stand-in for the model."""
    import numpy as np
    root, out = tmp_path / "project", tmp_path / "index"
    root.mkdir()
    for name in ("a.py", "b.py"):
        (root / name).write_text(f"def {name[0]}():\n    return 1\n", encoding="utf-8")

    class Gpu:
        def __init__(self, *_, **__):
            self.device, self.seconds, self.chunks, self.tokens = "cpu", {"tokenise": 0.0, "card": 0.0}, 0, 0

        def embed(self, texts):
            self.chunks += len(texts)
            return np.ones((len(texts), 4), dtype=np.float16)
    monkeypatch.setattr(index.gpu, "Gpu", Gpu)
    monkeypatch.setattr(sys, "argv", ["index.py", "build", str(root), str(out), "--model", "stand-in", "--meter", "0"])
    index.main()
    return root, out


def test_a_project_that_reads_as_empty_does_not_empty_its_index(tmp_path, monkeypatch, capsys):
    root, out = built(tmp_path, monkeypatch)
    before = (out / "files.jsonl").read_bytes()
    for name in ("a.py", "b.py"):
        (root / name).unlink()                                 # as a drive that is not plugged in looks
    try:
        code = index.main()
    except SystemExit as stopped:
        code = stopped.code
    assert code == index.UNSEEN_EXIT and (out / "files.jsonl").read_bytes() == before
    said = capsys.readouterr().err
    assert "no text files" in said and "Nothing was removed" in said


def test_deleting_some_files_still_updates_the_index(tmp_path, monkeypatch):
    root, out = built(tmp_path, monkeypatch)
    (root / "a.py").unlink()
    index.main()
    rows = [json.loads(line) for line in (out / "files.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {"p": "a.py", "deleted": True}.items() <= rows[-1].items()


def test_a_live_index_is_not_emptied_either(tmp_path):
    from test_holder import bare
    h = bare(str(tmp_path))
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    h.embed = lambda texts: __import__("numpy").ones((len(texts), 4), dtype="float32")
    h.refresh()
    assert "a.py" in h.files
    (tmp_path / "a.py").unlink()
    try:
        h.refresh()
    except OSError as exc:
        assert "no text files" in str(exc) and "a.py" in h.files
    else:
        raise AssertionError("the index was emptied")


# ---- the graphics card ---------------------------------------------------------------------------------------------

timed_and_asked = []                                           # the questions to the card, one list for each card()


def card(tmp_path, monkeypatch, busy=0, speeds=None, saved=None):
    """A machine with one card, a model folder and a card that is `busy` per cent busy. Returns what was timed."""
    timed = []
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(__version__="1"))
    monkeypatch.setattr(mp, "choice_files", lambda given: [tmp_path / mp.CHOICE_FILE])
    monkeypatch.setattr(mp, "devices", lambda: ["cpu", "cuda"])
    monkeypatch.setattr(mp, "time_device", lambda given, d, pool: timed.append(d) or (speeds or {"cpu": 10.0, "cuda": 90.0}).get(d))
    asked = []
    monkeypatch.setattr(mp, "card_load", lambda: asked.append(1) or busy)
    monkeypatch.setattr(mp, "load_seen", None)
    monkeypatch.delenv("PREFETCH_DEVICE", raising=False)
    timed_and_asked.append(asked)
    if saved:
        (tmp_path / mp.CHOICE_FILE).write_text(json.dumps({"runtime": "1", "devices": ["cpu", "cuda"], **saved}), encoding="utf-8")
    return timed


def test_a_busy_card_is_left_alone_and_the_run_says_so(tmp_path, monkeypatch, capsys):
    timed = card(tmp_path, monkeypatch, busy=85, saved={"fastest": "cuda"})
    assert mp.fastest("m", "cls")[0] == "cpu" and not timed
    said = capsys.readouterr().err
    assert "85% busy" in said and "PREFETCH_DEVICE=cuda" in said
    assert json.loads((tmp_path / mp.CHOICE_FILE).read_text(encoding="utf-8"))["fastest"] == "cuda"   # for this run only


def test_the_users_own_setting_wins_both_ways(tmp_path, monkeypatch, capsys):
    card(tmp_path, monkeypatch, busy=85, saved={"fastest": "cuda"})
    monkeypatch.setenv("PREFETCH_DEVICE", "cuda")
    assert mp.fastest("m", "cls")[0] == "cuda"
    card(tmp_path, monkeypatch, busy=0, saved={"fastest": "cuda"})
    monkeypatch.setenv("PREFETCH_DEVICE", "cpu")
    assert mp.fastest("m", "cls")[0] == "cpu" and not timed_and_asked[-1]
    assert capsys.readouterr().err == ""


def test_a_quiet_card_is_used(tmp_path, monkeypatch, capsys):
    for busy in (0, None):                                     # None: this machine cannot say
        card(tmp_path, monkeypatch, busy=busy, saved={"fastest": "cuda"})
        assert mp.fastest("m", "cls")[0] == "cuda"
    assert capsys.readouterr().err == ""


def test_a_busy_card_is_not_timed_and_remembered_as_slow(tmp_path, monkeypatch):
    timed = card(tmp_path, monkeypatch, busy=85)
    assert mp.fastest("m", "cls")[0] == "cpu"
    assert not timed and not (tmp_path / mp.CHOICE_FILE).exists()


def test_the_row_of_a_packet_says_the_card_was_busy(tmp_path, monkeypatch, capsys):
    card(tmp_path, monkeypatch, busy=85, saved={"fastest": "cuda"})
    monkeypatch.setattr(mp, "missing_parts", lambda given: [])
    monkeypatch.setattr(mp, "Embedder", lambda given, device, batch, pool: types.SimpleNamespace(device=device, fell_back=False))
    embedders, note = mp.load_models([("m", "cls"), ("m2", "cls")])
    assert [e.device for e in embedders] == ["cpu", "cpu"] and note.count("85% busy") == 1
    assert len(timed_and_asked[-1]) == 1                       # two models, one question to the card
    embedders, note = mp.load_models([("m", "cls")], "cuda")  # named: that device is used as given
    assert embedders[0].device == "cuda" and note == ""


def test_one_reading_is_not_enough_to_call_a_card_busy(monkeypatch):
    readings = iter(["70\n", "3\n", "70\n"])
    monkeypatch.setattr(mp.time, "sleep", lambda s: None)
    monkeypatch.setattr(mp.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=next(readings)))
    assert mp.card_load() == 3
    monkeypatch.setattr(mp.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert mp.card_load() is None


def test_a_card_that_failed_once_is_tried_again_the_next_day(tmp_path, monkeypatch):
    timed = card(tmp_path, monkeypatch, saved={"fastest": "cpu", "chunks_per_second": {"cpu": 10.0}})
    assert mp.fastest("m", "cls")[0] == "cpu" and not timed    # not on every run
    old = time.time() - 90_000
    os.utime(tmp_path / mp.CHOICE_FILE, (old, old))
    assert mp.fastest("m", "cls")[0] == "cuda" and "cuda" in timed


def test_a_processor_that_really_is_faster_is_not_timed_again(tmp_path, monkeypatch):
    timed = card(tmp_path, monkeypatch, saved={"fastest": "cpu", "chunks_per_second": {"cpu": 90.0, "cuda": 10.0}})
    old = time.time() - 90_000
    os.utime(tmp_path / mp.CHOICE_FILE, (old, old))
    assert mp.fastest("m", "cls")[0] == "cpu" and not timed


def test_a_holder_chooses_again_each_time_it_loads_the_model(monkeypatch):
    import threading
    import holder
    asked = []
    h = holder.Held.__new__(holder.Held)
    h.gpu_lock, h.gpu, h.device, h.model, h.max_tokens, h.gpu_load_seconds = threading.Lock(), None, "cpu", "m", 256, []
    monkeypatch.setattr(holder.gpu, "Gpu", lambda model, device, **k: asked.append(device) or types.SimpleNamespace(device="dml:0", embed=lambda t: t))
    h.embed(["x"])
    assert asked == ["auto"] and h.device == "dml:0"           # it started on the processor while a game was on


def test_old_wide_packet_is_noted(tmp_path, monkeypatch):
    root, out, index = tmp_path / "proj", tmp_path / "packets", tmp_path / "index"
    for folder in (root, index):
        folder.mkdir()
    code = "def average(rows):\n    return sum(rows) / len(rows)"
    (root / "report.py").write_text(code + "\n", encoding="utf-8")
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("The average of the rows is wrong.\n", encoding="utf-8")
    b.write_text("The average of rows again.\n", encoding="utf-8")

    first = mp.build_all(root, [a], out, 24000, 60000)[0]
    assert first["ok"] and "note" not in first
    wide, notes = out / "wide" / "a.md", out / "wide" / "b.md"
    before = wide.read_bytes()
    notes.write_text("my own notes\n", encoding="utf-8")
    a.write_text("The average divides by zero when rows is empty.\n", encoding="utf-8")

    def check(rows, earlier=""):
        assert [r["ok"] for r in rows] == [True, True]
        assert str(wide) in rows[0].get("note", ""), "the row does not say that an old wide packet was left"
        assert rows[0]["note"].startswith(earlier)
        assert rows[1].get("note", "") == earlier          # a hand-written file is not a wide packet
        assert "divides by zero" in (out / "a.md").read_text(encoding="utf-8")
        assert wide.read_bytes() == before
        assert notes.read_text(encoding="utf-8") == "my own notes\n"

    check(mp.build_all(root, [a, b], out, 24000, 0, note="no model"), "no model")

    # The live path gives the same note.
    (index / "LIVE.json").write_text(json.dumps({"root": str(root), "card": "cpu"}), encoding="utf-8")
    monkeypatch.setattr(count, "bind_root", lambda folder, live, create=False: Path(folder))
    monkeypatch.setattr(mp, "ask_holder", lambda live, path, payload: {"changed_files": 0} if path == "/refresh"
                        else {"chunks": [["report.py", 1, 2, code]], "searched": 1})
    check(mp.build_live(root, index, [a, b], out, 24000, 0))

    # A wide packet that cannot be read never fails the row.
    real = mp.code_packet.is_packet

    def locked(path, *rest):
        if Path(path).parent.name == "wide":
            raise PermissionError("held by another program")
        return real(path, *rest)
    monkeypatch.setattr(mp.code_packet, "is_packet", locked)
    assert all(r["ok"] for r in mp.build_all(root, [a, b], out, 24000, 0))
    assert wide.read_bytes() == before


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

    def test_a_broken_notice_is_not_live(self):
        for text in ("", '{"port": 1', "{}", '{"port": 5}', "[]", '{"port": "x", "token": "tok-7f3a9"}', '{"port": 99999999, "token": "tok-7f3a9"}'):
            with self.subTest(text=text):
                self.live(text)
                self.assert_not_live("status")

    def test_a_broken_answer_is_not_live(self):
        for answer, extra in ((b"<html>", 0), (b'{"live": true}', 50)):
            with self.subTest(answer=answer):
                Holder.answer, Holder.extra = answer, extra
                self.assert_not_live("status")

    def test_a_proxy_never_sees_the_request(self):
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

    def test_a_flag_name_can_be_the_text(self):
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

    def test_a_quote_split_by_the_shell_is_refused(self):
        Holder.answer = b'{"confirmed": true, "note": "n", "places_in_all": 0, "shown": [], "packet": "p"}'
        for args in (("confirm", "a.py", "10", "return ", "ok if x"), ("lines", "a.py", "1", "2", "3"),
                     ("find", "two", "words"), ("ask", "two", "words"), ("copies", "a.py", "b.py"), ("status", "x"),
                     ("confirm", "a.py", "10"), ("find",)):
            with self.subTest(args=args):
                code, out, _ = self.run_bridge(*args)
                self.assertEqual(code, 2, out)
                self.assertIn("bridge.py INDEX status", out)
        self.assertEqual(Holder.seen, [])

    def test_the_client_starts_without_an_http_library(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import bridge; bridge.call(sys.argv[2], '/status', {});"
                "print(sorted({'urllib.request', 'http.client', 'ssl', 'email'} & set(sys.modules)))")
        r = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(SCRIPTS), str(self.dir)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "[]", r.stderr)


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

    def test_a_short_batch_on_the_processor_runs_only_its_rows(self):
        import numpy as np
        texts = ["x" * n for n in range(1, 71)]
        cpu, cpu_shapes = self.gpu("cpu", "CPUExecutionProvider")
        card, card_shapes = self.gpu("cuda", "CUDAExecutionProvider")
        self.assertTrue(np.array_equal(cpu.embed(texts), card.embed(texts)))
        self.assertEqual(cpu_shapes, [(64, 64), (6, 64)])
        self.assertEqual(card_shapes, [(64, 64), (64, 64)])                 # one fixed shape: compiled once

    def test_memory_of_the_first_of_two_cards(self):
        import embed
        for out, want in (("1024, 24576\n300, 8192\n", (1024, 24576)), ("5, 6\n", (5, 6)), ("", (None, None))):
            with unittest.mock.patch.object(embed.subprocess, "run", return_value=types.SimpleNamespace(stdout=out)):
                self.assertEqual(embed.card_memory(), want)


class Reserve(unittest.TestCase):
    def test_the_probe_creates_nothing_and_needs_a_file(self):
        d = temp(self)
        for path in (d / "vectors-00009.npy", d / "none" / "a", d):
            with self.subTest(path=path):
                self.assertFalse(reservation.blocked(path))
        self.assertEqual(list(d.iterdir()), [])

    @unittest.skipUnless(WINDOWS, "reservations exist on Windows only")
    def test_a_failed_reservation_leaves_a_note(self):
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

    def test_hash_marks_in_hash_comment_languages(self):
        self.check("a.py", "#!/usr/bin/env python\n#!important: keep order\n#[TODO] remove\nx = 1\n",
                   {1: True, 2: "non_code", 3: "non_code", 4: True})
        self.check("a.rs", "#[derive(Debug)]\n#![allow(x)]\n", {1: True, 2: True})

    def test_python_docstring_lines(self):
        text = ('"""Module.\nReturns the cached value.\n"""\nSQL = """\nSELECT 1\n"""\ndef f(): "doc"\n\n\nclass A:\n'
                '    \'\'\'One.\n\n    Two "quoted".\'\'\'\n    x = 1\n')
        self.check("a.py", text, {1: "non_code", 2: "non_code", 3: "non_code", 5: True, 7: True, 11: "non_code", 13: "non_code", 14: True})
        self.check("b.py", 'print "old python"\nx = 1\n', {1: True, 2: True})          # does not parse: judged by the line alone

    def test_block_comment_lines(self):
        text = ("/**\n * Validates the token\n   plain words\n */\nint a = b\n  * c;\nfoo(\"src/*.js\");\nbar();\n/* one */\nbaz();\n"
                "/* two\n   end */ qux();\n")
        self.check("a.js", text, {1: "non_code", 2: "non_code", 3: "non_code", 4: "non_code", 5: True, 6: True, 7: True, 8: True,
                                  9: "non_code", 10: True, 11: "non_code", 12: True})

    def test_other_line_comments(self):
        self.check("a.sql", "-- the limit\nSELECT 1;\n", {1: "non_code", 2: True})
        self.check("a.lua", "-- the limit\nx = 1\n", {1: "non_code", 2: True})
        self.check("a.c", "--x;\n", {1: True})

    def test_a_receipt_may_hold_a_unicode_line_separator(self):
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

    def test_where_the_project_is_kept_does_not_matter(self):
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

    def test_a_link_above_the_project_is_followed(self):
        self.project("real/app")
        link_folder(self, self.base / "real", self.base / "link")
        (self.base / "real" / "files.json").write_text('["one.py"]')
        got = self.build(self.base / "link" / "app", self.base / "link" / "job", self.base / "link" / "files.json")
        self.assertEqual(Path(got["out"]), self.base / "real" / "job")
        with self.assertRaisesRegex(ValueError, "outside"):                 # the link cannot hide an output inside the project
            self.build(self.base / "real", self.base / "link" / "job2")
        with self.assertRaisesRegex(ValueError, "link or junction"):        # a project folder that is itself a link
            self.build(self.base / "link", self.base / "job")

    def test_a_folder_swapped_for_a_link_after_the_check_is_refused(self):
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
    def test_an_output_inside_the_project_by_another_spelling_is_refused(self):
        root = self.project("app")
        with self.assertRaisesRegex(ValueError, "outside"):
            self.build(root, Path("\\\\?\\" + str(root / "job")))
        self.assertEqual([p.name for p in root.iterdir()], ["one.py"])

    def test_a_failed_run_leaves_no_new_folder(self):
        root = self.project("app")
        (self.base / "files.json").write_text('["one.py", "absent.py"]')
        (self.base / "kept").mkdir()
        for out in ("new/deep/job", "kept/new/job"):
            with self.assertRaises(OSError):
                self.build(root, self.base / out)
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ["app", "files.json", "kept"])
        self.assertEqual(list((self.base / "kept").iterdir()), [])

    @unittest.skipUnless(WINDOWS, "needs a file system that ignores case and reports the stored name")
    def test_a_name_in_another_case_is_refused(self):
        root = self.project("app", ("README.md",))
        (self.base / "files.json").write_text('["readme.md"]')
        with self.assertRaisesRegex(ValueError, "README.md"):
            self.build(root, self.base / "job")


def test_live_report_in_another_spelling_is_left_out(tmp_path, monkeypatch):
    root, index = tmp_path / "proj", tmp_path / "index"
    for folder in (root / "reports", root / "app", index):
        folder.mkdir(parents=True)
    (root / "reports" / "bug.md").write_text("the gate lets a write through\n", encoding="utf-8")
    (root / "app" / "gate.py").write_text("def allow(target): return True\n", encoding="utf-8")
    (index / "LIVE.json").write_text(json.dumps({"root": str(root)}), encoding="utf-8")
    # Where letter case matters, a link stands in for the second spelling and REPORTS is a different folder.
    for alias, real in ((tmp_path / "Proj", root), (root / "Reports", root / "reports")):
        if not alias.exists():
            alias.symlink_to(real, target_is_directory=True)
    other = root / "REPORTS" / "bug.md"
    distinct = not other.exists()
    if distinct:
        other.parent.mkdir()
        other.write_text("another file\n", encoding="utf-8")

    # As on macOS: resolve() keeps the typed case, and paths are compared with their case.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    monkeypatch.setattr(Path, "is_relative_to", lambda self, top: PurePosixPath(self.as_posix()).is_relative_to(
        PurePosixPath(Path(top).as_posix())))
    monkeypatch.setattr(count, "bind_root", lambda project, live_index, create=False: Path(project))
    asked = []

    def holder(live_index, path, payload):
        if path == "/refresh":
            return {"changed_files": 0}
        asked.append(payload["max_bytes"])
        return {"searched": 3, "chunks": [["reports/bug.md", 1, 1, "the gate lets a write through"],
                                          ["REPORTS/bug.md", 1, 1, "another file"],
                                          ["app/gate.py", 1, 1, "def allow(target): return True"]]}

    monkeypatch.setattr(mp, "ask_holder", holder)
    for typed_root, typed_reports in (("proj", "proj/Reports"), ("Proj", "proj/reports")):
        out = tmp_path / ("out-" + typed_reports.replace("/", "-") + "-" + str(len(asked)))
        assert mp.main(["--live-index", str(index), "--root", str(tmp_path / typed_root),
                        "--reports-dir", str(tmp_path / typed_reports), "--out-dir", str(out)]) == 0
        packet = (out / "bug.md").read_text(encoding="utf-8")
        assert "### app/gate.py lines" in packet
        assert "### reports/bug.md lines" not in packet
        assert ("### REPORTS/bug.md lines" in packet) == distinct
        assert asked[-1] > mp.DEFAULT_MAX_BYTES    # room was asked for in place of the report's own chunks


@pytest.mark.skipif(os.name != "nt", reason="online-only marks are read on Windows")
def test_a_file_marked_online_only_in_the_listing_alone_is_not_asked(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("one", encoding="utf-8")
    asked = []
    monkeypatch.setattr(count, "online_only", lambda st, path="": True)      # what the listing says of it
    real = os.stat
    monkeypatch.setattr(count.os, "stat", lambda p, *a, **k: asked.append(str(p)) or real(p, *a, **k))
    away = set()
    count.walk(str(tmp_path), away=away)
    assert away == {"a.txt"} and not [p for p in asked if p.endswith("a.txt")]


def test_a_report_that_cannot_be_looked_at_does_not_end_the_run(tmp_path, monkeypatch):
    (tmp_path / "one.md").write_text("q", encoding="utf-8")
    (tmp_path / "folder.md").mkdir()

    def is_file(self):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(Path, "is_file", is_file)
    reports = []
    assert meaning_packet.add_reports(reports, tmp_path) == "" and [p.name for p in reports] == ["one.md"]


@pytest.mark.parametrize("rel, line, is_comment", [
    ("a.lua", "--[[ returns the cached value ]]--", True),
    ("a.lua", "--[[ note ]] -- more", True),
    ("a.lua", "--[[ note ]] return 1", False),
    ("a.sql", "/* totals */ -- per day", True),
    ("a.sql", "/* totals */ SELECT 1", False),
    ("a.php", "/* totals */ # per day", True),
    ("a.php", "/* totals */ #[Pure]", False),
    ("a.rs", "/* outer /* inner */ still comment */", True),
    ("a.rs", "/* outer /* inner */ */ let x = 1;", False),
    ("a.c", "/* static */ int run()", False),
])
def test_a_comment_after_a_block_comment_is_no_code(rel, line, is_comment):
    assert questions.comment(rel, line, [line], 1) is is_comment


def test_the_body_of_a_haskell_pragma_is_code():
    lines = ["{-# RULES", '"map/map" forall f g xs. map f (map g xs) = map (f . g) xs', "  #-}"]
    assert questions.comment("a.hs", lines[1], lines, 2) is False


def made_lane(tmp_path):
    root, home = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    (home / "count-open").mkdir(parents=True)
    (home / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    (home / "LANE.json").write_text(json.dumps({"root": str(root), "state": "open", "held": False, "opened": "then"}), encoding="utf-8")
    return home


def test_close_with_a_page_that_has_no_file_name_says_so(tmp_path, capsys, monkeypatch):
    home = made_lane(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert lane.main(["close", str(home), "--page", "."]) == lane.EXIT_FAILED
    assert "is a folder" in json.loads(capsys.readouterr().out)["error"]


def test_close_leaves_a_file_named_like_an_old_draft_alone(tmp_path, capsys):
    home = made_lane(tmp_path)
    (home / "CLOSE.md.tmp").write_text("mine", encoding="utf-8")
    assert lane.main(["close", str(home)]) == lane.EXIT_OK
    assert (home / "CLOSE.md.tmp").read_text(encoding="utf-8") == "mine" and (home / "CLOSE.md").is_file()


def test_bridge_prints_nothing_of_a_confirm_answer_it_cannot_read(monkeypatch, capsys):
    monkeypatch.setattr(bridge, "call", lambda *a, **k: {"confirmed": True, "lines": None})
    assert bridge.main(["index", "confirm", "a.py", "1", "words"]) == 4
    out = capsys.readouterr().out
    assert "CONFIRMED" not in out and "unexpected answer" in out


def test_a_list_file_with_old_mac_line_ends_is_still_split():
    assert [p for p, _ in prefetch.list_entries("repos/a/b\rrepos/c/d\r\nrepos/e/f")] == ["repos/a/b", "repos/c/d", "repos/e/f"]


def test_a_secret_folder_in_look_alike_letters_is_not_walked(tmp_path):
    (tmp_path / "\uff53\uff45\uff43\uff52\uff45\uff54\uff53").mkdir()                # "secrets" in fullwidth letters
    (tmp_path / "\uff53\uff45\uff43\uff52\uff45\uff54\uff53" / "config.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "config.py").write_text("x = 1\n", encoding="utf-8")
    assert packet.walk(tmp_path) == ["config.py"]


def test_an_old_stop_file_with_a_precise_time_is_not_taken_for_this_build():
    source = (SCRIPTS / "index.py").read_text(encoding="utf-8")                       # structural: the rule sits inside build_index
    rule = next(line.strip() for line in source.split("\n") if "STOP_SLACK_NS if" in line)
    started = 10_000_000_000

    def meant(left):
        return eval(rule[len("if "):-1], {"left": left, "started": started, "STOP_SLACK_NS": 2_000_000_000})   # noqa: S307
    assert meant(started) and meant(8_000_000_000) and not meant(started - 1_000_000_001)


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
    """The grouped check and the live index number lines exactly as the packets do."""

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
        from test_holder import bare
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "m.py").write_bytes(self.SOURCE.encode())
            held = bare(d)
            out = held.confirm("m.py", 2, "target = 2")
            self.assertTrue(out["confirmed"])
            self.assertTrue(out["on_that_exact_line"], out)
            self.assertEqual(held.fresh_lines("m.py", 2, 2)["lines"], [[2, "target = 2"]])


class HashLines(unittest.TestCase):
    """'#' starts a comment only where the language says so."""

    def test_hash_is_code_outside_hash_comment_languages(self):
        import questions
        for rel, quote in (("src/lib.rs", '#[cfg(feature = "fast")]'), ("App.swift", "#if DEBUG"), ("run.sh", "#!/bin/sh"),
                           ("a.c", "#include <stdio.h>"), ("tool.py", "#!/usr/bin/env python3")):
            self.assertFalse(questions.comment(rel, quote), (rel, quote))
        for rel, quote in (("tool.py", "# a note"), ("run.sh", "# a note"), ("a.c", "// a note"), ("a.js", "/* a note */"),
                           ("tool.py", '"""Docstring."""')):
            self.assertTrue(questions.comment(rel, quote), (rel, quote))


class Decisions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "proj"

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def count(self, *args):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["count.py", *map(str, args)]), contextlib.redirect_stdout(out):
            count.main()
        return out.getvalue()

    def test_report_rows_are_folders_never_files(self):
        for name, text in (("README.md", "readme"), ("src/a.py", "same"), ("src/b.py", "same"), ("src/deep/er/c.py", "other text"),
                           ("lib/d.py", "twin!"), ("docs/e.md", "twin!")):
            self.write(name, text)
        index = self.base / "count"
        self.count("build", self.root, index)
        self.count("report", index)
        self.assertEqual(json.loads((index / "report.json").read_bytes()), {
            ".": [1, 6, 0, 0, 0, 0],
            "src": [2, 8, 0, 0, 2, 8],              # both copies sit in src, so neither has a copy outside
            "src/deep": [1, 10, 0, 0, 0, 0],
            "lib": [1, 5, 1, 5, 0, 0], "docs": [1, 5, 1, 5, 0, 0]})
        self.count("report", index, "--depth", "1")
        self.assertEqual(set(json.loads((index / "report.json").read_bytes())), {".", "src", "lib", "docs"})

    def test_changed_can_skip_the_refresh(self):
        self.write("a.py", "x = 1\n")
        asked = []
        info = {"root": str(self.root), "opened": "now"}
        with mock.patch.object(lane, "need_lane", return_value=info), mock.patch.object(lane, "load_snapshot", return_value={}), \
                mock.patch.object(lane, "ask_holder", side_effect=lambda *a: asked.append(a[1]) or {"changed_files": 1}):
            rows = []
            for flags in ([], ["--no-refresh"]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(lane.main(["changed", str(self.base / "lane"), *flags]), 0)
                rows.append(json.loads(out.getvalue()))
        self.assertEqual(asked, ["/refresh"])       # the default still refreshes, the flag does not
        self.assertEqual([r["added"] for r in rows], [["a.py"], ["a.py"]])
        self.assertEqual([r["holder_refresh"] for r in rows], [{"changed_files": 1}, None])

    def items(self, *extra):
        self.write("a.py", "x = 1\n")
        briefs = self.base / "briefs"
        briefs.mkdir(exist_ok=True)
        lines = []
        for name, more in zip(("one.md", "two.md"), extra):
            (briefs / name).write_text(f"{name}: see a.py:1\n", encoding="utf-8")
            lines.append(json.dumps({"root": str(self.root), "brief": str(briefs / name), **more}))
        listed = self.base / "list.txt"
        listed.write_text("\n".join(lines), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = packet.main(["--list-file", str(listed)])
            except SystemExit as exc:
                code = exc.code
        return code, err.getvalue(), sorted(p.name for p in briefs.iterdir())

    def test_two_briefs_never_share_an_output(self):
        code, said, left = self.items({}, {})
        self.assertEqual((code, left), (2, ["one.md", "two.md"]))       # refused before anything is written
        self.assertIn("one.md", said)
        self.assertIn("two.md", said)
        self.assertIn("PREFETCH.md", said)
        same = str(self.base / "briefs" / "X.md")
        self.assertEqual(self.items({"out": same}, {"out": str(self.base / "briefs" / ".." / "briefs" / "X.md")})[0], 2)
        code, said, left = self.items({}, {"out": str(self.base / "briefs" / "two.PREFETCH.md")})
        self.assertEqual((code, left), (0, ["PREFETCH.md", "one.md", "two.PREFETCH.md", "two.md"]), said)

    def test_online_only_files_are_counted_and_never_opened(self):
        """OneDrive, Dropbox and iCloud keep a placeholder with the full size. Opening it downloads the file."""
        for name in ("here/a.bin", "here/b.bin", "cloud/c.bin", "cloud/d.bin"):
            self.write(name, "the same bytes")
        opened, real = [], open

        def spy(path, *args, **kwargs):
            opened.append(str(path).replace("\\", "/"))
            return real(path, *args, **kwargs)
        # Only the fixture's own cloud folder: the temp folder may hold "cloud" in its path. walk gives relative paths.
        in_folder = lambda path, name: Path(self.root, path).is_relative_to(self.root / name)
        index = self.base / "count"
        with mock.patch.object(count, "online_only", side_effect=lambda info, path="": in_folder(path, "cloud")), \
                mock.patch.object(count, "open", spy, create=True):
            said = self.count("build", self.root, index)
            again = self.count("report", index)
        self.assertFalse([p for p in opened if in_folder(p, "cloud")], opened)
        # The spy is on the path count.py reads through: the files it had to hash were seen.
        self.assertEqual(sorted(Path(p).name for p in opened if in_folder(p, "here")), ["a.bin", "b.bin"], opened)
        self.assertIn("4 files", said)                          # counted with their size
        self.assertIn("online only, never opened: 2", said)
        self.assertIn("still to hash: 2", again)                # and the report says they are unchecked
        self.assertIn("extra copies: 1 files", again)

    def test_the_flags_that_mean_online_only(self):
        info = lambda **kw: SimpleNamespace(**kw)
        for flags in (0x400000, 0x40000, 0x1000):               # recall on data access, recall on open, offline
            self.assertTrue(count.online_only(info(st_file_attributes=flags | 0x20)))
        self.assertTrue(count.online_only(info(st_flags=0x40000000)))
        self.assertFalse(count.online_only(info(st_file_attributes=0x20)))
        self.assertFalse(count.online_only(info()))

    def test_linux_system_folders_are_not_walked(self):
        self.write("proc/kcore", "x" * 50)
        self.write("data/proc/real.txt", "kept")
        fake = os.path.realpath(self.root / "proc")
        with mock.patch.object(count, "SYSTEM_FOLDERS", frozenset((fake,))):
            skipped = Counter()
            self.assertEqual([f[0] for f in count.walk(self.root, skipped=skipped)], ["data/proc/real.txt"])
            self.assertEqual(skipped["system folders"], 1)
            self.assertEqual([f[0] for f in count.walk(self.root / "proc")], ["kcore"])     # asked for by name

    def test_part_of_a_comma_number_is_never_the_quote(self):
        for quote, text in (("12", "revenue was 12,500 units"), ("500", "revenue was 12,500 units"), ("1,000", "1,000,500"), ("000,500", "1,000,500"),
                            ("443", "ports 80,443"), ("80", "ports 80,443"), ("was 12", "revenue was 12,500"), ("500 units", "12,500 units")):
            with self.subTest(quote=quote, text=text):
                self.assertFalse(packet.has_quote(quote, text))
        for quote, text in (("12,500", "revenue was 12,500 units"), ("80,443", "ports 80,443"), ("1", "f(1,2)"), ("2", "f(1,2)"), ("12", "12, 500"),
                            ("500", "12, 500"), ("1,000", "costs 1,000, or so"), ("2026", "2026,12"), ("12", "a,12,b")):
            with self.subTest(quote=quote, text=text):
                self.assertTrue(packet.has_quote(quote, text))


class SelfConnected:
    def __init__(self, port):
        self.name = ("127.0.0.1", port)

    def getsockname(self):
        return self.name

    getpeername = getsockname

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class Reopened(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def test_a_probe_that_reached_itself_is_not_a_listener(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen(1)
            with self.assertRaises(OSError):
                holder.listen(taken.getsockname()[1])
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        with mock.patch.object(holder.socket, "create_connection", lambda addr, timeout=None: SelfConnected(addr[1])):
            server = holder.listen(port)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[1], port)

    def test_one_folder_typed_in_two_cases_is_one_root(self):
        """macOS: resolve() keeps the case that was typed. Simulated by a resolve() that does nothing."""
        (self.base / "Proj").mkdir()
        if not (self.base / "proj").is_dir():
            self.skipTest("this volume tells the two names apart")
        with mock.patch.object(Path, "resolve", lambda self, strict=False: self):
            count.bind_root(self.base / "Proj", self.base / "index")
            count.bind_root(self.base / "proj", self.base / "index")        # raised "belongs to another root"
            (self.base / "Other").mkdir()
            with self.assertRaises(ValueError):
                count.bind_root(self.base / "Other", self.base / "index")

    def test_a_runtime_that_is_found_but_broken_falls_back_to_keywords(self):
        root, out = self.base / "proj", self.base / "out"
        root.mkdir()
        (root / "a.py").write_text("def limit():\n    return 3\n", encoding="utf-8")
        report = self.base / "q.md"
        report.write_text("where is the limit", encoding="utf-8")
        said = io.StringIO()
        with mock.patch.object(mp, "missing_parts", return_value=[]), \
                mock.patch.object(mp, "fastest", side_effect=ImportError("DLL load failed")), contextlib.redirect_stdout(said):
            code = mp.main(["--root", str(root), "--report", str(report), "--out-dir", str(out), "--model-dir", "m", "--jsonl"])
        row = json.loads(said.getvalue().splitlines()[0])
        self.assertEqual((code, row["ok"], row["method"]), (0, True, "keywords"))
        self.assertIn("ImportError", json.dumps(row))

    def test_a_stop_file_left_from_the_last_count_does_not_stop_the_next(self):
        root, index = self.base / "proj", self.base / "index"
        root.mkdir()
        for name in ("a.txt", "b.txt"):
            (root / name).write_text("same", encoding="utf-8")
        index.mkdir()
        (index / "STOP").touch()
        with mock.patch.object(sys, "argv", ["count.py", "build", str(root), str(index)]), contextlib.redirect_stdout(io.StringIO()) as said:
            count.main()
        self.assertNotIn("stopped by the STOP file", said.getvalue())
        self.assertEqual(len(count.read_hashes(index / "hashes.tsv")), 2)

    def test_a_refused_build_leaves_the_stop_for_the_running_one(self):
        root, index = self.base / "proj", self.base / "index"
        root.mkdir()
        index.mkdir()
        (index / "STOP").touch()
        with mock.patch.object(count, "only_build", side_effect=ValueError("another build is using this index")), self.assertRaises(ValueError):
            count.build(argparse.Namespace(root=str(root), index=str(index)))
        self.assertTrue((index / "STOP").exists())

    def test_a_killed_cache_write_is_cleared_under_either_name(self):
        import numpy as np
        old = time.time() - 10 * mp.VectorCache.STALE
        for name in ("a" * 32 + ".12.tmp", "b" * 32 + ".12." + "c" * 16 + ".tmp", "notes.tmp"):
            (self.base / name).write_bytes(b"half")
            os.utime(self.base / name, (old, old))
        mp.VectorCache(self.base).save(self.base / ("d" * 32 + ".npz"), {b"k" * 16: np.zeros(3, np.float32)}, [b"k" * 16])
        self.assertEqual([p.name for p in self.base.glob("*.tmp")], ["notes.tmp"])

    def test_a_folder_that_cannot_be_listed_keeps_its_hashes(self):
        root, index = self.base / "proj", self.base / "index"
        for name in ("a/one.txt", "b/two.txt", "b/three.txt"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("same", encoding="utf-8")

        def build():
            with mock.patch.object(sys, "argv", ["count.py", "build", str(root), str(index)]), contextlib.redirect_stdout(io.StringIO()):
                count.main()
            return set(count.read_hashes(index / "hashes.tsv"))
        everything = build()
        self.assertEqual(len(everything), 3)
        real = os.scandir

        def away(path):
            if str(path).replace("\\", "/").rstrip("/").endswith("/b"):
                raise PermissionError("the drive is not there")
            return real(path)
        with mock.patch.object(count.os, "scandir", away):
            self.assertEqual(build(), everything)
        (root / "b" / "two.txt").unlink()
        self.assertEqual(build(), {"a/one.txt", "b/three.txt"})       # really gone: dropped

    def test_a_failed_close_never_puts_its_older_list_back(self):
        import numpy as np
        import save
        with mock.patch.object(save.atexit, "register", lambda f: f):
            first = save.Saver(self.base / "i", "m", 8)
            first.add(["h1"], [np.zeros(2, np.float32)], ["one"])
            with mock.patch.object(save.Saver, "_manifest", side_effect=OSError("disk full")), self.assertRaises(OSError):
                first.close()
            second = save.Saver(self.base / "i", "m", 8)
            second.add(["h2"], [np.zeros(2, np.float32)], ["two"])
            second.close()
            before = (self.base / "i" / "manifest.json").read_bytes()
            first.close()                                             # what atexit does at the end
        self.assertEqual((self.base / "i" / "manifest.json").read_bytes(), before)

    def test_markup_after_a_closed_comment_is_code(self):
        import questions
        page = ["<!-- save --> <button>Save</button>", "<!-- old", "save handler", "end --> <b>x</b>", "<!-- whole -->", "<p>y</p>"]
        self.assertEqual([questions.comment("a.vue", l, page, n) for n, l in enumerate(page, 1)], [False, True, True, False, True, False])


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write(base, files):
    for rel, body in files.items():
        p = Path(base, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8", newline="\n")


def big(n):
    """n bytes of plain text lines."""
    return ("x" * 99 + "\n") * (n // 100) + "y" * (n % 100)


def quiet(fn, *a, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = fn(*a, **kw)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue()


class TheNote(unittest.TestCase):
    def test_the_two_sizes_are_named_constants(self):
        self.assertEqual(packet.NOTE_BYTES, 60_000)
        self.assertEqual(packet.SEVERAL_AGENTS_BYTES, 300_000)

    def test_at_the_line_there_is_no_note(self):
        self.assertIsNone(packet.size_note(60_000, 5))
        self.assertIsNone(packet.size_note(0, 0))

    def test_one_byte_over_the_line_recommends_bare_agents(self):
        note = packet.size_note(60_001, 12)
        self.assertIn("60,001 bytes", note)
        self.assertIn("12 files", note)
        self.assertIn("every later call", note)
        self.assertIn("Bare Agents", note)
        self.assertIn("one brief for each agent", note)
        self.assertNotIn("several agents", note)

    def test_at_300000_it_is_still_one_agent(self):
        note = packet.size_note(300_000, 40)
        self.assertIn("300,000 bytes", note)
        self.assertNotIn("several agents", note)

    def test_over_300000_it_says_plan_several_agents(self):
        note = packet.size_note(300_001, 1_234)
        self.assertIn("300,001 bytes", note)
        self.assertIn("1,234 files", note)
        self.assertIn("more than one agent's packet", note)
        self.assertIn("several agents", note)

    def test_it_recommends_and_never_says_must(self):
        for n in (60_001, 300_001):
            note = packet.size_note(n, 2)
            self.assertNotIn("must", note.lower())
            self.assertIn("recommended", note)
            self.assertIsNone(re.search(r"\$\d", note))

    def test_one_file_is_said_as_one_file(self):
        self.assertIn("1 file.", packet.size_note(70_000, 1) + ".")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class FolderPacketNote(Base):
    def test_a_folder_over_the_line_gets_a_note_with_the_scan_sizes(self):
        write(self.base / "big", {"a.md": big(40_000), "b.md": big(30_000)})
        code, out = quiet(fp.main, ["--out-dir", str(self.base / "packets"), "--max-bytes", "20000", str(self.base / "big")])
        self.assertEqual(code, 0)
        row = json.loads(out)[0]
        self.assertTrue(row["ok"])
        self.assertLessEqual(row["bytes"], 20_000)          # the packet is capped; the note goes by the folder
        self.assertIn("70,000 bytes", row["note"])
        self.assertIn("2 files", row["note"])

    def test_a_folder_under_the_line_has_no_note_key(self):
        write(self.base / "small", {"a.md": big(1_000)})
        code, out = quiet(fp.main, ["--out-dir", str(self.base / "packets"), str(self.base / "small")])
        self.assertEqual(code, 0)
        self.assertNotIn("note", json.loads(out)[0])

    def test_jsonl_rows_carry_it_too_and_a_failed_row_keeps_its_exit_code(self):
        write(self.base / "big", {"a.md": big(61_000)})
        code, out = quiet(fp.main, ["--jsonl", "--out-dir", str(self.base / "packets"), str(self.base / "big"), str(self.base / "none")])
        self.assertEqual(code, 1)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertIn("note", rows[0])
        self.assertNotIn("note", rows[1])


class CountNote(Base):
    def run_count(self, *argv):
        old = sys.argv
        sys.argv = ["count.py", *map(str, argv)]
        try:
            return quiet(count.main)
        finally:
            sys.argv = old

    def test_report_ends_with_the_note_over_the_line(self):
        write(self.base / "tree", {"a/one.txt": big(50_000), "b/two.txt": big(20_000)})
        self.run_count("build", self.base / "tree", self.base / "index")
        code, out = self.run_count("report", self.base / "index")
        self.assertIsNone(code)
        last = out.rstrip("\n").splitlines()[-1]
        self.assertIn("70,000 bytes", last)
        self.assertIn("2 files", last)
        self.assertIn("Bare Agents", last)

    def test_report_under_the_line_prints_no_note(self):
        write(self.base / "tree", {"a/one.txt": big(500)})
        self.run_count("build", self.base / "tree", self.base / "index")
        code, out = self.run_count("report", self.base / "index")
        self.assertIsNone(code)
        self.assertNotIn("Bare Agents", out)


class PacketNote(Base):
    def make(self, files, text):
        root, job = self.base / "root", self.base / "job"
        write(root, files)
        write(job, {"BLOCK.md": text})
        return quiet(packet.main, ["--root", str(root), "--brief", str(job / "BLOCK.md")])

    def test_named_files_over_the_line_give_a_note(self):
        code, out = self.make({"a.py": big(40_000), "b.py": big(25_000)}, "Fix a.py:10 and b.py:20.\n")
        self.assertEqual(code, 0)
        row = json.loads(out)[0]
        self.assertTrue(row["ok"])
        self.assertIn("65,000 bytes", row["note"])
        self.assertIn("2 files", row["note"])

    def test_named_files_under_the_line_have_no_note_key(self):
        code, out = self.make({"a.py": big(4_000), "other.py": big(90_000)}, "Fix a.py:10.\n")
        self.assertEqual(code, 0)
        self.assertNotIn("note", json.loads(out)[0])

    def test_a_failed_row_has_no_note_and_keeps_its_exit_code(self):
        with mock.patch.object(packet, "write_packet", side_effect=OSError("disk full")):    # fails with the sizes known
            code, out = self.make({"a.py": big(90_000)}, "Fix a.py:10.\n")
        self.assertEqual(code, 1)
        row = json.loads(out)[0]
        self.assertEqual((row["ok"], row["error"]), (False, "disk full"))
        self.assertNotIn("note", row)


class LaneNote(Base):
    def open(self, files):
        root, no_model = self.base / "root", self.base / "no model"
        no_model.mkdir()
        write(root, files)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lane.main(["open", str(root), str(self.base / "lane"), "--model", str(no_model), "--note", "a run"])
        return code, json.loads(out.getvalue())

    def test_open_over_the_line_gives_a_size_note_and_keeps_the_run_note(self):
        code, out = self.open({"a.md": big(50_000), "src/b.py": big(20_000)})
        self.assertEqual(code, 0)
        self.assertEqual(out["note"], "a run")               # the run's own note is not touched
        self.assertIn("70,000 bytes", out["size_note"])
        self.assertIn("2 files", out["size_note"])

    def test_open_under_the_line_has_no_size_note_key(self):
        code, out = self.open({"a.md": big(500)})
        self.assertEqual(code, 0)
        self.assertNotIn("size_note", out)


BRIDGE = SCRIPTS / "bridge.py"
ASKED = []


class StandIn(BaseHTTPRequestHandler):
    def do_POST(self):
        ASKED.append((self.path, json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")))
        body = json.dumps({"confirmed": True, "on_that_exact_line": True, "note": "ok", "lines": [[2, 'y = "two words"']]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class BridgeSpaceTests(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), StandIn)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.index = Path(self.tmp.name, "an index folder")
        self.index.mkdir()
        (self.index / "LIVE.json").write_text(json.dumps({"port": self.server.server_port, "token": "t"}), encoding="utf-8")
        ASKED.clear()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_confirm_with_a_space_in_the_index_and_in_the_file(self):
        r = subprocess.run([sys.executable, "-I", "-B", str(BRIDGE), str(self.index), "confirm", "sub dir/my file.py", "2", "two words"],
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        out = r.stdout.decode("utf-8")
        self.assertEqual(r.returncode, 0, out + r.stderr.decode("utf-8", "replace"))
        self.assertTrue(out.startswith("CONFIRMED on that exact line"), out)
        self.assertEqual(ASKED, [("/confirm", {"path": "sub dir/my file.py", "line": 2, "quote": "two words"})])

    def test_the_index_named_by_the_variable_may_hold_a_space(self):
        env = {**__import__("os").environ, "PREFETCH_LIVE": str(self.index)}
        r = subprocess.run([sys.executable, "-B", str(BRIDGE), "confirm", "sub dir/my file.py", "2", "two words"],
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL, env=env)
        self.assertEqual(r.returncode, 0, r.stdout.decode("utf-8", "replace"))
        self.assertEqual(ASKED[0][1]["path"], "sub dir/my file.py")


class HolderSpaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name, "a root folder")
        (self.root / "sub dir").mkdir(parents=True)
        (self.root / "sub dir" / "my file.py").write_text('x = 1\ny = "two words"\n', encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_file_under_a_root_with_a_space_is_read(self):
        import numpy as np
        import threading
        held = holder.Held.__new__(holder.Held)             # no model: only the embedding call is a stand-in
        held.root, held.files, held.where, held.small, held.lock = self.root, {}, {}, {}, threading.RLock()
        held.row, held.hashes, held.texts = {}, [], []
        held.store = np.zeros((8, 4), dtype=np.float32)
        held.vec = held.store[:0]
        held.embed = lambda texts: np.ones((len(texts), 4), dtype=np.float32)
        held.saver = mock.Mock(rows=[])
        ok, note = held.current("sub dir/my file.py")
        self.assertTrue(ok, note)
        self.assertEqual(held.texts, ['sub dir/my file.py\nx = 1\ny = "two words"'])     # what was read from the disk
        self.assertEqual(held.files["sub dir/my file.py"]["s"], (self.root / "sub dir" / "my file.py").stat().st_size)
        self.assertEqual(held.saver.add_file.call_args[0][0]["p"], "sub dir/my file.py")

    def test_keep_hands_each_path_on_whole(self):
        index, model = str(Path(self.tmp.name, "an index")), str(Path(self.tmp.name, "a model"))
        Path(model).mkdir()
        holder.count.bind_root(self.root, index)
        (Path(index) / "manifest.json").write_text(
            json.dumps({"model": Path(model).name, "max_tokens": 256, "shards": []}), encoding="utf-8")
        seen = []

        def fake_run(cmd, *a, **k):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        argv = ["holder.py", "keep", str(self.root), index, "--model", model, "--every", "0"]
        with mock.patch.object(sys, "argv", argv), mock.patch("subprocess.run", fake_run), mock.patch("builtins.print"):
            holder.main()
        self.assertEqual(seen[0][seen[0].index("start"):], ["start", str(self.root), index, "--model", model, "--every", "0"])
