"""Tests for lane.py. Offline."""
import argparse
import ast
import builtins
import codecs
import contextlib
import ctypes
import errno
import io
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unicodedata
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest import mock
from unittest.mock import patch

import pytest

import lane
import packet

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


def test_open_refuses_mean_suffix(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    where = tmp_path / "lane"
    monkeypatch.setenv("PREFETCH_MODEL_DIR", str(tmp_path / "models" / "jina-code@mean"))
    code = lane.main(["open", str(root), str(where)])
    out = json.loads(capsys.readouterr().out)
    assert code == lane.EXIT_USAGE, out
    assert "@mean" in out["error"] and "cls" in out["error"]
    assert not (where / "LANE.json").exists()


def test_lane_inside_root_typed_another_way(tmp_path, monkeypatch):
    def fold(p):
        return unicodedata.normalize("NFC", os.fspath(p)).casefold()

    # Stand-in for a volume that ignores case (and accent form), as the default macOS one does: two spellings, one folder.
    monkeypatch.setattr(lane.os.path, "samefile", lambda a, b: fold(a) == fold(b))
    root = tmp_path / "caf\u00e9"
    (root / "lane").mkdir(parents=True)
    # pathlib on Windows folds case itself, so the second spelling is the one that shows the fault there.
    for typed in ("Caf\u00e9", "cafe\u0301"):
        prefix = lane.lane_prefix(root, tmp_path / typed / "lane")
        assert prefix == "lane", f"{typed!r}: a lane inside ROOT was taken as outside it"
        assert lane.in_lane("lane/LANE.json", prefix)


class Entry(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("parent", ctypes.c_uint32)]


def test_unopenable_older_process_not_blamed(monkeypatch):
    pid_at = 80 if ctypes.sizeof(ctypes.c_void_p) == 8 else 68      # UniqueProcessId; CreateTime is at 32

    def left(start_of_4, status=0):
        dead, rows, sizes = set(), [], []

        def next_row(snap, ref):
            if not rows:
                return 0
            ref._obj.pid, ref._obj.parent = rows.pop(0)
            return 1

        def first_row(snap, ref):
            rows[:] = [(100, 1), (4, 100)]      # process 4 names the holder, 100, as its parent
            return next_row(snap, ref)

        def query(kind, buf, size, needed):
            sizes.append(size)
            if status:
                return status
            if len(sizes) == 1:
                return 0xC0000004 - (1 << 32)      # too small: ask again with more room
            for at, following, pid, born in ((0, 256, 100, 1000), (256, 0, 4, start_of_4)):
                struct.pack_into("<I", buf, at, following)
                struct.pack_into("<q", buf, at + 32, born)
                struct.pack_into("<I", buf, at + pid_at, pid)
            return 0

        k = types.SimpleNamespace(
            CreateToolhelp32Snapshot=lambda flags, pid: 1, Process32FirstW=first_row, Process32NextW=next_row,
            OpenProcess=lambda access, inherit, pid: 0 if pid == 4 else pid,      # denied whatever access is asked for
            TerminateProcess=lambda handle, code: dead.add(handle) or 1,
            WaitForSingleObject=lambda handle, ms: 0 if handle in dead else 258, CloseHandle=lambda handle: 1)
        monkeypatch.setattr(lane, "windows_kernel", lambda: (k, Entry))
        monkeypatch.setattr(lane, "started_at", lambda kernel, handle: 1000)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
        monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: types.SimpleNamespace(NtQuerySystemInformation=query), raising=False)
        return lane.stop_tree_windows(types.SimpleNamespace(pid=100, kill=lambda: None))

    monkeypatch.setattr(lane, "KILL_WAIT", 0.3)
    assert left(500) == []      # older than its supposed parent: a reused id
    assert left(2000) == [4]      # may be the holder's child: still reported
    assert left(500, status=-1) == [4]      # no start time to be had: still reported


def test_disk_check_refuses_resolved_secret_pipe_and_endless_line(tmp_path, monkeypatch):
    seen = {}

    # A name only looks_secret refuses, reached through another spelling of it.
    (tmp_path / "held.txt").write_text("hidden\n", encoding="utf-8")
    monkeypatch.setattr(packet, "looks_secret", lambda name: name == "held.txt")
    if os.name == "nt":
        typed = "held.txt."  # Windows drops the last dot; a link may need extra rights
    else:
        typed = "notes.txt"
        os.symlink(tmp_path / "held.txt", tmp_path / typed)
    seen["secret"] = lane.disk_lines(str(tmp_path), typed, [1])

    # A line longer than the limit is refused when needed, and passed over when not.
    monkeypatch.setattr(lane, "LINE_MAX", 10, raising=False)
    (tmp_path / "long.txt").write_text("a" * 55 + "\n2\n3\n4\n5\nsix\n", encoding="utf-8")
    seen["long"] = lane.disk_lines(str(tmp_path), "long.txt", [1])
    seen["after long"] = lane.disk_lines(str(tmp_path), "long.txt", [6])

    # A pipe that takes the file's place after is_file has said yes.
    pipe = tmp_path / "build.log"
    real_is_file, real_open = Path.is_file, os.open
    monkeypatch.setattr(Path, "is_file", lambda self, **k: self.name == "build.log" or real_is_file(self, **k))
    if hasattr(os, "mkfifo"):
        os.mkfifo(pipe)
    else:  # no named pipe in a folder here: the open gives the handle of a real, unnamed one
        pipe.write_text("x\n", encoding="utf-8")
        r, w = os.pipe()
        os.close(w)
        monkeypatch.setattr(os, "open", lambda f, *a, **k: r if str(f).endswith("build.log") else real_open(f, *a, **k))
    seen["pipe"] = "still waiting"

    def read_pipe():
        seen["pipe"] = lane.disk_lines(str(tmp_path), "build.log", [1])

    thread = threading.Thread(target=read_pipe, daemon=True)
    thread.start()
    thread.join(10)

    assert seen == {
        "secret": (None, "refused: outside the root, or a secret"),
        "long": ({1: None, 2: "2", 3: "3", 4: "4"}, None),        # only findings whose window holds line 1 are refused
        "after long": ({3: "3", 4: "4", 5: "5", 6: "six"}, None),
        "pipe": (None, "the file is not on disk"),
    }


def test_nul_path_row_is_not_confirmed(tmp_path, capsys):
    root, lane_dir = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    lane_dir.mkdir()
    (root / "ok.py").write_text("hello world\n", encoding="utf-8")
    (lane_dir / "LANE.json").write_text(json.dumps({"root": str(root), "state": "open"}), encoding="utf-8")
    findings = tmp_path / "findings.tsv"
    findings.write_bytes(b"a\x00b.py\t3\twords\nok.py\t1\thello world\n")
    # No LIVE.json, so every row is checked from disk. Before the fix this call raised ValueError.
    code = lane.main(["check", str(lane_dir), str(findings), "--out", str(tmp_path / "out.tsv")])
    out = json.loads(capsys.readouterr().out)
    assert code == lane.EXIT_NOT_CONFIRMED
    assert out["findings"] == 2
    bad, good = out["results"]
    assert bad["verdict"] == "NOT CONFIRMED" and bad["note"]
    assert good["path"] == "ok.py" and good["verdict"] == "CONFIRMED"


def test_form_feed_keeps_one_row(tmp_path):
    findings = tmp_path / "findings.tsv"
    body = "# a comment\r\ngnu.c\t120\tfoo\x0cbar\r\n\r\nx.py\t3\tone\u2028two\n"
    findings.write_bytes(body.encode("utf-8"))
    rows = lane.read_findings(findings)
    assert rows == [("gnu.c", 120, "foo\x0cbar"), ("x.py", 3, "one\u2028two")]


def test_check_leaves_a_silent_or_foreign_holder(tmp_path, monkeypatch, capsys):
    root, other, folder = tmp_path / "root", tmp_path / "other", tmp_path / "lane"
    root.mkdir()
    other.mkdir()
    (folder / "index").mkdir(parents=True)
    for name in ("a.txt", "b.txt"):
        (root / name).write_text("alpha\n", encoding="utf-8")
    (folder / "LANE.json").write_text(json.dumps({"root": str(root), "state": "open", "held": True}), encoding="utf-8")
    findings = tmp_path / "findings.tsv"
    n = lane.ASK_AT_ONCE

    def check(rows, live_root, answer):
        calls = []

        def fake(lane_dir, path, payload):
            calls.append(path)                        # list.append is safe between threads
            return answer(path, payload)
        monkeypatch.setattr(lane, "ask_holder", fake)
        (folder / "index" / "LIVE.json").write_text(json.dumps({"root": str(live_root)}), encoding="utf-8")
        findings.write_text(rows, encoding="utf-8")
        lane.main(["check", str(folder), str(findings), "--out", str(tmp_path / "out.tsv")])
        return calls, json.loads(capsys.readouterr().out)["results"]

    yes = {"confirmed": True, "found": True, "on_that_exact_line": True}

    # Silent: one batch and one status call, then the disk. Before the fix all 40 findings were asked.
    calls, got = check("a.txt\t1\talpha\n" * 40, root, lambda path, payload: None)
    assert calls == ["/confirm"] * n + ["/status"]
    assert [(r["how"], r["verdict"]) for r in got] == [("disk", "CONFIRMED")] * 40

    # It fails a whole batch but still gives its status (refusals, or a short busy spell): it is asked again.
    def refuses_b(path, payload):
        return None if payload.get("path") == "b.txt" else yes
    calls, got = check("b.txt\t1\talpha\n" * n + "a.txt\t1\talpha\n" * 12, root, refuses_b)
    assert [r["how"] for r in got] == ["disk"] * n + ["holder"] * 12
    assert calls.count("/confirm") == n + 12 and calls.count("/status") == 1

    # A holder over another root would confirm words this root does not have: it is not asked.
    calls, got = check("a.txt\t1\tbeta\n", other, lambda path, payload: yes)
    assert calls == []
    assert [(r["how"], r["verdict"]) for r in got] == [("disk", "NOT CONFIRMED")]


def test_stale_live_note_named(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    box = tmp_path / "lane"
    (box / "index").mkdir(parents=True)
    (box / "count-open").mkdir()
    (box / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    # This test's own pid stands for a dead holder's pid that now belongs to another, living process.
    note = box / "index" / "LIVE.json"
    note.write_text(json.dumps({"pid": os.getpid(), "root": str(root)}), encoding="utf-8")
    info = {"root": str(root), "state": "open", "held": True, "holder_pid": os.getpid(), "opened": "x", "note": ""}
    (box / "LANE.json").write_text(json.dumps(info), encoding="utf-8")
    monkeypatch.setattr(lane, "ask_holder", lambda *a: None)     # nothing answers /stop
    monkeypatch.setattr(lane, "walk", lambda r: {})
    monkeypatch.setattr(lane, "STOP_WAIT", 0)
    code = lane.main(["close", str(box)])
    out = json.loads(capsys.readouterr().out)
    assert code == lane.EXIT_FAILED
    assert out["error"].startswith("holder has not stopped yet; lane remains open")
    assert str(note) in out["error"], "the user is never told that LIVE.json may be stale"
    assert json.loads((box / "LANE.json").read_text(encoding="utf-8"))["state"] == "open"


def test_close_after_lost_stop_reply(tmp_path, monkeypatch, capsys):
    root, lane_dir = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    (lane_dir / "index").mkdir(parents=True)
    (lane_dir / "count-open").mkdir()
    (lane_dir / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    note = lane_dir / "index" / "LIVE.json"
    note.write_text(json.dumps({"root": str(root), "pid": 4322}), encoding="utf-8")
    info = {"root": str(root), "lane": str(lane_dir), "opened": "2026-01-01 00:00:00", "note": "", "state": "open",
            "held": True, "holder_pid": 4321, "closed": None}
    (lane_dir / "LANE.json").write_text(json.dumps(info), encoding="utf-8")

    def stop_without_reply(lane_path, path, payload):
        # The holder takes /stop, removes LIVE.json and exits, but its reply never arrives.
        assert path == "/stop"
        note.unlink()
        return None

    monkeypatch.setattr(lane, "ask_holder", stop_without_reply)
    monkeypatch.setattr(lane, "has_ended", lambda pid, seen: True)
    monkeypatch.setattr(lane, "wait_for_keeper", lambda *args, **kw: True)
    monkeypatch.setattr(lane, "walk", lambda r: {})

    code = lane.main(["close", str(lane_dir)])
    out = json.loads(capsys.readouterr().out)

    assert "left LIVE.json behind" not in out.get("error", "")
    assert code == lane.EXIT_OK
    assert out["state"] == "closed" and out["holder_stopped"] is True
    assert json.loads((lane_dir / "LANE.json").read_text(encoding="utf-8"))["state"] == "closed"


def test_close_when_keeper_cannot_be_seen(tmp_path, monkeypatch, capsys):
    root, folder = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    (folder / "index").mkdir(parents=True)
    info = {"root": str(root), "lane": str(folder), "opened": "2026-01-01 00:00:00", "note": "", "state": "open",
            "held": True, "holder_pid": 4321, "closed": None}
    (folder / "LANE.json").write_text(json.dumps(info), encoding="utf-8")
    lane.live_note(folder).write_text(json.dumps({"root": str(root), "pid": 4321}), encoding="utf-8")

    def stop(lane_dir, path, payload):
        # the holder answers /stop and removes its LIVE.json on the way out
        assert path == "/stop"
        lane.live_note(lane_dir).unlink()
        return {"stopping": True}

    def no_changes(lane_dir, info, refresh=True):
        return {"counts": {"added": 0, "changed": 0, "deleted": 0}, "added": [], "changed": [], "deleted": []}

    monkeypatch.setattr(lane, "ask_holder", stop)
    monkeypatch.setattr(lane, "changes", no_changes)
    # Windows does not let this login look at the keeper: neither gone nor still there
    monkeypatch.setattr(lane, "wait_for_keeper", lambda pid, seen=None, wait=5000: None)

    code = lane.main(["close", str(folder)])
    out = json.loads(capsys.readouterr().out)

    assert code == lane.EXIT_OK, out
    assert out["state"] == "closed"
    assert out["holder_stopped"] is None
    saved = json.loads((folder / "LANE.json").read_text(encoding="utf-8"))
    assert saved["state"] == "closed"
    assert saved["holder_stopped"] is None


def test_close_reports_lane_json_write_failure(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    folder = tmp_path / "lane"
    (folder / "count-open").mkdir(parents=True)
    (folder / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    info = {"root": str(root), "lane": str(folder), "opened": "2026-01-01 00:00:00", "note": "", "state": "open",
            "held": False, "holder_pid": None}
    (folder / "LANE.json").write_text(json.dumps(info), encoding="utf-8")
    monkeypatch.setattr(lane, "walk", lambda r: {})

    def refuse(lane_dir, new_info):
        raise PermissionError(13, "in use by another process")      # no file name: the tool has to give it

    monkeypatch.setattr(lane, "write_lane", refuse)
    code = lane.main(["close", str(folder)])      # the current code lets the PermissionError out here
    out = json.loads(capsys.readouterr().out)
    assert code == lane.EXIT_FAILED
    assert "LANE.json" in out["error"]
    assert out["page"] == str(folder / "CLOSE.md")
    assert "holder_stopped" in out
    assert (folder / "CLOSE.md").is_file()
    assert json.loads((folder / "LANE.json").read_text(encoding="utf-8"))["state"] == "open"


WINDOWS = os.name == "nt"


def run(*argv):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = lane.main([str(a) for a in argv])
    return code, json.loads(out.getvalue())


def sleeper(seconds=60):
    return subprocess.Popen([sys.executable, "-I", "-c", f"import time; time.sleep({seconds})"], stdin=subprocess.DEVNULL)


ENDED = []                                            # kept to the end of the run: see ended_pid


def ended_pid():
    proc = sleeper(0)
    proc.wait()
    ENDED.append(proc)                                # Windows gives an id out again once the last handle on it closes
    return proc.pid


class Base(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.root, self.lane, self.no_model = self.base / "root", self.base / "lane", self.base / "no model"
        self.root.mkdir()
        self.no_model.mkdir()
        (self.root / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
        self.note, self.page = self.lane / "index" / "LIVE.json", self.lane / "CLOSE.md"

    def open(self):
        return run("open", self.root, self.lane, "--model", self.no_model)

    def held(self, keeper, note=None):
        """An open lane that says a holder with this process id holds it, with this text in LIVE.json."""
        self.assertEqual(self.open()[0], 0)
        self.note.parent.mkdir(exist_ok=True)
        if note is not None:
            self.note.write_text(note if isinstance(note, str) else json.dumps(note), encoding="utf-8")
        info = json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))
        lane.write_lane(self.lane, info | {"held": True, "holder_pid": keeper})

    def child(self):
        proc = sleeper()
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def state(self):
        return json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))["state"]

    def findings(self, *rows):
        p = self.base / "findings.tsv"
        p.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return p


class Close(Base):
    def test_a_page_that_cannot_be_written_is_reported(self):
        self.open()
        for page in (self.base / "no such folder" / "CLOSE.md", self.base):
            code, out = run("close", self.lane, "--page", page)
            self.assertEqual(code, lane.EXIT_FAILED)
            self.assertIn("closing page", out["error"])
            self.assertEqual(self.state(), "open")
        self.assertEqual(run("close", self.lane)[0], 0)

    def test_a_foreign_holder_is_refused_before_the_walk_and_the_page(self):
        self.held(ended_pid(), {"root": str(self.base)})
        mine = self.base / "mine.md"
        mine.write_text("mine", encoding="utf-8")
        with patch.object(lane, "walk", side_effect=lane.walk) as walk:
            code, _ = run("close", self.lane, "--page", mine)
        self.assertEqual(code, lane.EXIT_STATE)
        self.assertEqual(mine.read_text(encoding="utf-8"), "mine")
        self.assertEqual(walk.call_count, 0)

    def test_a_damaged_notice_is_reported(self):
        self.held(ended_pid())
        for text in ("", '{"root": ', "[]"):
            with self.subTest(text=text):
                self.note.write_text(text, encoding="utf-8")
                code, out = run("close", self.lane)
                self.assertEqual(code, lane.EXIT_FAILED)
                self.assertIn("LIVE.json", out["error"])
        self.note.write_text('{"root": 5}', encoding="utf-8")
        self.assertEqual(run("close", self.lane)[0], lane.EXIT_STATE)
        self.assertFalse(self.page.exists())

    def test_a_dead_holder_is_seen_at_once_and_its_notice_is_cleared(self):
        self.held(ended_pid(), {"root": str(self.root), "pid": ended_pid(), "port": 9, "token": "t"})
        with patch.object(lane, "ask_holder", return_value=None), patch.object(lane, "STOP_WAIT", 3):
            t = time.monotonic()
            code, out = run("close", self.lane)
        self.assertLess(time.monotonic() - t, 2)
        self.assertEqual((code, out["state"], out["holder_stopped"]), (0, "closed", True))
        self.assertFalse(self.note.exists())

    def test_a_dead_holders_notice_that_cannot_be_removed_is_named(self):
        self.held(ended_pid(), {"root": str(self.root), "pid": ended_pid(), "port": 9, "token": "t"})
        real = Path.unlink

        def unlink(path, *args, **kwargs):
            if path.name == "LIVE.json":
                raise PermissionError(13, "in use")
            return real(path, *args, **kwargs)

        with patch.object(lane, "ask_holder", return_value=None), patch.object(Path, "unlink", unlink):
            code, out = run("close", self.lane)
        self.assertEqual(code, lane.EXIT_FAILED)
        self.assertIn("already ended", out["error"])
        self.assertIn("LIVE.json", out["error"])
        self.assertEqual(self.state(), "open")

    def test_a_notice_written_by_a_new_holder_meanwhile_is_never_removed(self):
        self.held(ended_pid(), {"root": str(self.root), "pid": ended_pid(), "port": 9, "token": "t"})
        fresh = self.child()

        def ask(*args):                               # another chat starts a holder while this close is running
            self.note.write_text(json.dumps({"root": str(self.root), "pid": fresh.pid}), encoding="utf-8")

        with patch.object(lane, "ask_holder", side_effect=ask), patch.object(lane, "STOP_WAIT", 0.2):
            code, _ = run("close", self.lane)
        self.assertEqual(code, lane.EXIT_FAILED)
        self.assertEqual(json.loads(self.note.read_text(encoding="utf-8"))["pid"], fresh.pid)

    def test_a_silent_holder_that_still_runs_is_not_called_ended(self):
        proc = self.child()
        for keeper, holder in ((proc.pid, ended_pid()), (ended_pid(), proc.pid)):
            with self.subTest(keeper=keeper):
                self.held(keeper, {"root": str(self.root), "pid": holder})
                with patch.object(lane, "ask_holder", return_value=None), patch.object(lane, "STOP_WAIT", 0.2):
                    code, out = run("close", self.lane)
                self.assertEqual(code, lane.EXIT_FAILED)
                self.assertIn("has not stopped yet", out["error"])
                self.note.unlink()
                (self.lane / "LANE.json").unlink()

    @unittest.skipUnless(WINDOWS, "only Windows can wait for another process")
    def test_a_second_close_still_looks_for_the_process(self):
        proc = self.child()
        self.held(proc.pid)
        self.assertEqual(run("close", self.lane)[0], lane.EXIT_FAILED)
        self.assertEqual(self.state(), "open")
        proc.kill()
        proc.wait()
        code, out = run("close", self.lane)
        self.assertEqual((code, out["holder_stopped"]), (0, True))

    @unittest.skipUnless(WINDOWS, "only Windows can wait for another process")
    def test_a_reused_process_id_does_not_keep_the_lane_open(self):
        proc = self.child()

        def answer(_lane, path, _payload):
            self.note.unlink()
            return {"stopping": True}
        self.held(proc.pid, {"root": str(self.root)})
        os.utime(self.lane / "LANE.json", (time.time() - 3600,) * 2)     # the holder ran an hour ago, the process is new
        with patch.object(lane, "ask_holder", answer):
            code, out = run("close", self.lane)
        self.assertEqual((code, out.get("holder_stopped")), (0, True))

    def test_the_page_stays_short_with_many_long_verdicts(self):
        self.open()
        for i in range(lane.PAGE_LIST + 5):
            p = self.root / f"job{i:03d}" / "VERIFY-REPORT.md"
            p.parent.mkdir()
            p.write_text("PASS " + "z" * 5000 + "\n", encoding="utf-8")
        code, out = run("close", self.lane)
        self.assertEqual(code, 0)
        self.assertEqual(len(out["verdicts"]), lane.PAGE_LIST + 5)       # the output keeps them all, whole
        self.assertEqual(len(out["verdicts"][0]["first_line"]), 5005)
        page = self.page.read_text(encoding="utf-8")
        self.assertEqual(sum(": PASS" in line for line in page.splitlines()), lane.PAGE_LIST)
        self.assertIn("and 5 more (the output of this close", page)
        self.assertLess(max(map(len, page.splitlines())), 400)


class Open(Base):
    def failed_write(self, exc):
        proc = self.child()

        def start(root, folder, *_):
            self.note.parent.mkdir(exist_ok=True)
            self.note.write_text(json.dumps({"pid": proc.pid}), encoding="utf-8")
            return proc, None
        done = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        real = subprocess.run
        with patch.object(lane, "missing", return_value=([], "model")), patch.object(lane, "start_holder", start), \
                patch.object(lane, "write_lane", side_effect=exc), \
                patch.object(lane.subprocess, "run", lambda cmd, **k: done if "index.py" in cmd[2] else real(cmd, **k)), \
                patch.object(lane, "stop_tree", side_effect=lambda p: (p.kill(), p.wait(), [])[2]):
            try:
                return proc, self.open()
            except BaseException as raised:
                return proc, raised

    def test_a_lane_that_cannot_be_recorded_leaves_no_holder(self):
        proc, result = self.failed_write(OSError("disk full"))
        self.assertIsNotNone(proc.poll(), "the holder still runs")
        self.assertFalse(self.note.exists())
        self.assertEqual(result[0], lane.EXIT_FAILED)
        self.assertIn("disk full", result[1]["error"])

    def test_an_interrupt_while_recording_leaves_no_holder(self):
        proc, result = self.failed_write(KeyboardInterrupt())
        self.assertIsNotNone(proc.poll(), "the holder still runs")
        self.assertIsInstance(result, KeyboardInterrupt)

    @unittest.skipUnless(WINDOWS, "elsewhere a reader does not block a replace")
    def test_a_reader_of_lane_json_delays_the_write_only(self):
        self.open()
        fh = open(self.lane / "LANE.json", encoding="utf-8")
        threading.Timer(0.3, fh.close).start()
        lane.write_lane(self.lane, {"root": str(self.root), "state": "closed"})
        self.assertEqual(self.state(), "closed")

    def test_a_second_open_during_the_first_is_refused(self):
        real, second = subprocess.run, []

        def during(cmd, **k):
            if not second:
                second.append(None)
                second[0] = self.open()
            return real(cmd, **k)
        with patch.object(lane.subprocess, "run", during):
            self.assertEqual(self.open()[0], 0)
        self.assertEqual(second[0][0], lane.EXIT_STATE)
        self.assertEqual(run("close", self.lane)[0], 0)
        self.assertEqual(self.open()[0], 0)           # the lock file left behind stops nothing

    def test_a_damaged_lane_json_is_reported(self):
        self.lane.mkdir()
        f = self.findings("a.py\t1\tx = 1")
        for body in (b"", b'{"root": ', b"[]", b"{}", b"\xff\xfe\x00"):
            (self.lane / "LANE.json").write_bytes(body)
            for argv in (["open", self.root, self.lane], ["changed", self.lane], ["check", self.lane, f],
                         ["status", self.lane], ["close", self.lane]):
                with self.subTest(body=body, command=argv[0]):
                    code, out = run(*argv)
                    self.assertEqual(code, lane.EXIT_NO_LANE)
                    self.assertIn("LANE.json", out["error"])
            self.assertEqual((self.lane / "LANE.json").read_bytes(), body)

    def test_a_lane_json_saved_by_notepad_is_read(self):
        self.open()
        p = self.lane / "LANE.json"
        p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
        self.assertEqual(run("changed", self.lane)[0], 0)


class Check(Base):
    def setUp(self):
        super().setUp()
        self.open()

    def test_a_file_named_with_a_hash_is_checked(self):
        (self.root / "#todo.md").write_text("some words\n", encoding="utf-8")
        f = self.findings("# path\tline\tquote", "# a.py\t1\tnot a row", "#note", "a.py\t1\tx = 1", "#todo.md\t1\tother words")
        code, out = run("check", self.lane, f)
        self.assertEqual((code, out["findings"], out["confirmed"]), (lane.EXIT_NOT_CONFIRMED, 2, 1))
        self.assertEqual(run("compare", f, self.findings_b("a.py\t1\tx = 1"))[0], lane.EXIT_DIFFER)
        self.assertEqual(run("compare", out["out"], out["out"])[1]["counts"]["agree"], 2)

    def findings_b(self, *rows):
        p = self.base / "b.tsv"
        p.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return p

    def test_a_link_to_a_secret_is_refused(self):
        (self.root / ".env").write_text("API_KEY=abc\n", encoding="utf-8")
        try:
            os.symlink(self.root / ".env", self.root / "notes.txt")
        except OSError:
            self.skipTest("this login may not make links")
        out = lane.confirm_on_disk(self.root, "notes.txt", 1, "API_KEY=abc")
        self.assertFalse(out["confirmed"])
        self.assertIn("secret", out["note"])

    @unittest.skipUnless(WINDOWS, "a junction is a Windows link")
    def test_a_junction_to_a_secret_folder_is_refused(self):
        import _winapi
        (self.root / ".ssh").mkdir()
        (self.root / ".ssh" / "config").write_text("KEY abc\n", encoding="utf-8")
        _winapi.CreateJunction(str(self.root / ".ssh"), str(self.root / "notes"))
        out = lane.confirm_on_disk(self.root, "notes/config", 1, "KEY abc")
        self.assertFalse(out["confirmed"])
        self.assertIn("secret", out["note"])

    @unittest.skipUnless(WINDOWS, "only Windows drops a trailing dot")
    def test_a_trailing_dot_does_not_hide_a_secret(self):
        (self.root / "server.pem").write_text("KEY abc\n", encoding="utf-8")
        (self.root / ".ssh").mkdir()
        (self.root / ".ssh" / "config").write_text("KEY abc\n", encoding="utf-8")
        for rel in ("server.pem.", "server.pem ", ".ssh./config"):
            out = lane.confirm_on_disk(self.root, rel, 1, "KEY abc")
            self.assertFalse(out["confirmed"], rel)

    def test_two_checks_in_one_second_keep_two_files(self):
        f = self.findings("a.py\t1\tx = 1")
        with patch.object(lane.time, "strftime", return_value="20260101-000000"):
            first, second = run("check", self.lane, f)[1]["out"], run("check", self.lane, f)[1]["out"]
        self.assertNotEqual(first, second)
        self.assertEqual(Path(first).name, "check-20260101-000000.tsv")
        self.assertEqual(Path(first).read_bytes(), Path(second).read_bytes())

    def test_an_output_file_that_cannot_be_written_keeps_the_results(self):
        code, out = run("check", self.lane, self.findings("a.py\t1\tx = 1"), "--out", self.base / "none" / "c.tsv")
        self.assertEqual(code, lane.EXIT_FAILED)
        self.assertEqual(out["results"][0]["verdict"], "CONFIRMED")

    def test_a_damaged_notice_falls_back_to_disk(self):
        self.note.parent.mkdir()
        for text in ("", "[]", "{}", '{"port": "x y", "token": "t"}'):
            with self.subTest(text=text):
                self.note.write_text(text, encoding="utf-8")
                code, out = run("check", self.lane, self.findings("a.py\t1\tx = 1"))
                self.assertEqual((code, out["results"][0]["how"]), (0, "disk"))
                self.assertEqual(run("status", self.lane)[1]["live"], False)

    def test_each_file_is_read_once(self):
        (self.root / "b.py").write_text("".join(f"line {n} here\n" for n in range(1, 301)), encoding="utf-8")
        f = self.findings(*(f"b.py\t{n}\tline {n} here" for n in range(300, 0, -3)), "b.py\t10\tline 20 here", "a.py\t2\ty = 2")
        opened, real = [], open

        def counted(p, *a, **k):
            opened.append(Path(p).name)
            return real(p, *a, **k)
        with patch.object(lane, "open", counted, create=True):
            code, out = run("check", self.lane, f)
        self.assertEqual(code, lane.EXIT_NOT_CONFIRMED)
        self.assertEqual([r["verdict"] for r in out["results"]], ["CONFIRMED"] * 100 + ["NOT CONFIRMED", "CONFIRMED"])
        self.assertEqual((opened.count("b.py"), opened.count("a.py")), (1, 1))

    def test_the_holder_is_asked_several_at_once_and_the_order_stays(self):
        self.note.parent.mkdir()
        self.note.write_text("{}", encoding="utf-8")
        turn, first_in, second_in, first_out = threading.Lock(), threading.Event(), threading.Event(), threading.Event()
        calls, waits = [], []

        def answer(_lane, _path, body):
            with turn:
                calls.append(body["line"])
                mine = len(calls)
            # The first two calls swap stdout as the bridge's own redirects do, and leave in the order they came.
            # That order leaves stdout on the first one's buffer: only the tool's outer redirect puts it back.
            if mine == 1:
                with contextlib.redirect_stdout(io.StringIO()):
                    first_in.set()
                    waits.append(second_in.wait(10))  # passes only when two calls overlap
                first_out.set()
            elif mine == 2:
                waits.append(first_in.wait(10))
                with contextlib.redirect_stdout(io.StringIO()):
                    second_in.set()
                    waits.append(first_out.wait(10))
            return {"confirmed": body["line"] % 2 == 0, "found": True, "on_that_exact_line": False, "note": str(body["line"])}
        with patch.object(lane, "ask_holder", answer), contextlib.redirect_stdout(io.StringIO()) as mine:
            lane.main(["check", str(self.lane), str(self.findings(*(f"a.py\t{n}\tq" for n in range(1, 41))))])
            left = sys.stdout                         # read here: leaving this redirect would put stdout back whatever the tool did
        self.assertEqual(waits, [True, True, True])
        self.assertIs(left, mine)
        self.assertEqual([r["note"] for r in json.loads(mine.getvalue())["results"]], [str(n) for n in range(1, 41)])


class FakeKernel:
    """keep (10) has a child (20) that ends before it can be opened. Later Windows gives 20 to a stranger, whose child
    is 30. Process 40 is a true child of 20, started while 20 ran. A handle here is the process id."""
    def __init__(self, now):
        self.born = {10: now - 1000, 40: now - 500, 30: now + 600_000_000}
        self.rows, self.i, self.ended = [(20, 10), (30, 20), (40, 20)], 0, []

    def CreateToolhelp32Snapshot(self, *_):
        return 99

    def Process32FirstW(self, _, ref):
        self.i = 0
        return self.Process32NextW(_, ref)

    def Process32NextW(self, _, ref):
        if self.i == len(self.rows):
            return 0
        ref._obj.pid, ref._obj.parent = self.rows[self.i]
        self.i += 1
        return 1

    def OpenProcess(self, _access, _inherit, pid):
        if pid in self.born:
            return pid
        ctypes.set_last_error(87)
        return None

    def TerminateProcess(self, handle, _):
        self.ended.append(handle)

    def WaitForSingleObject(self, handle, _):
        return 0 if handle in self.ended else 258

    def CloseHandle(self, _):
        return 1


@unittest.skipUnless(WINDOWS, "the Windows way to end a process tree")
class StopTree(unittest.TestCase):
    def test_a_stranger_with_a_reused_parent_id_is_left_alone(self):
        class Record(ctypes.Structure):
            _fields_ = [("size", ctypes.c_ulong), ("pid", ctypes.c_ulong), ("parent", ctypes.c_ulong)]
        k = FakeKernel(time.time_ns() // 100 + 116_444_736_000_000_000)

        def times(handle, first, *_):
            first._obj.dwHighDateTime, first._obj.dwLowDateTime = k.born[handle] >> 32, k.born[handle] & 0xFFFFFFFF
            return 1
        k.GetProcessTimes = times
        with patch.object(lane, "windows_kernel", return_value=(k, Record)):
            left = lane.stop_tree_windows(types.SimpleNamespace(pid=10))
        self.assertEqual((sorted(set(k.ended)), left), ([10, 40], []))


class NotFaults(Base):                                # the walk leaves out every name with a line break
    def test_a_name_with_a_line_break_reaches_neither_list_nor_page(self):
        try:
            (self.root / "notes\u2028v2.txt").write_text("x", encoding="utf-8")
        except OSError:
            self.skipTest("this drive does not take the name")
        self.open()
        self.assertEqual(run("changed", self.lane)[1]["counts"], {"added": 0, "changed": 0, "deleted": 0})
        self.assertEqual(list(lane.walk(self.root)), ["a.py"])


def test_help_has_posix_example(capsys):
    with pytest.raises(SystemExit) as exc:
        lane.main(["--help"])
    assert exc.value.code == 0
    text = capsys.readouterr().out
    posix = [s.strip() for s in text.splitlines() if s.strip().startswith("python3 lane.py ")]
    assert posix, "the help has no example a Linux or macOS user can run as written"
    assert any(s.startswith("python3 lane.py open ") for s in posix)
    assert all("C:/" not in s for s in posix), "a POSIX example must not use a drive-letter path"
    assert 'python lane.py open "C:/work/project"' in text, "the Windows examples stay"


def test_lane_owned_by_another_login(tmp_path, monkeypatch, capsys):
    root, mine, fresh = tmp_path / "root", tmp_path / "lane", tmp_path / "theirs" / "new"
    root.mkdir()
    (root / "a.txt").write_text("hello\n", encoding="utf-8")
    (mine / "count-open").mkdir(parents=True)
    (mine / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    notes = mine / "LANE.json"
    notes.write_text(json.dumps({"root": str(root), "state": "open", "held": False}), encoding="utf-8")
    before = notes.read_bytes()
    real_write, real_mkdir = Path.write_text, Path.mkdir

    # What POSIX does when the lane (755) and its files (644) belong to the first login.
    def denied(path):
        raise PermissionError(13, "Permission denied", str(path))

    def fake_open(file, *args, **kw):
        return denied(file) if Path(file).name == "open.lock" else builtins.open(file, *args, **kw)

    def fake_write(self, *args, **kw):
        return denied(self) if self.name.startswith("LANE.json.") and self.name.endswith(".tmp") else real_write(self, *args, **kw)

    def fake_mkdir(self, *args, **kw):
        return denied(self) if self == fresh else real_mkdir(self, *args, **kw)

    monkeypatch.setattr(lane, "open", fake_open, raising=False)
    monkeypatch.setattr(Path, "write_text", fake_write)
    monkeypatch.setattr(Path, "mkdir", fake_mkdir)

    def run(*argv):
        code = lane.main([str(a) for a in argv])
        return code, json.loads(capsys.readouterr().out)

    # close, with a page this login can write
    code, out = run("close", mine, "--page", tmp_path / "page.md")
    assert code == lane.EXIT_FAILED
    assert "LANE.json" in out["error"]
    assert notes.read_bytes() == before

    # open: the lock file is refused, then the lane folder itself
    for folder, name in ((mine, "open.lock"), (fresh, "new")):
        code, out = run("open", root, folder, "--model", tmp_path / "no-model")
        assert code == lane.EXIT_FAILED
        assert "Permission denied" in out["error"] and name in out["error"]
        assert out["lane"] == str(folder)
    assert notes.read_bytes() == before
    assert not fresh.exists()


class Keep:
    """Stands in for `holder.py keep`, already killed and collected."""
    pid = 4242

    def poll(self):
        return -9


def test_zombie_group_counts_as_stopped(tmp_path, monkeypatch):
    # A fake Linux /proc: the group 4242 holds only zombies that nothing collects; process 1 is alive in its own group.
    proc_dir = tmp_path / "proc"
    stats = {1: "1 (sleep) S 0 1 1 0 -1 4194560", 4243: "4243 (python3) Z 1 4242 4242 0 -1 4228300",
             4244: "4244 (a b) c) Z 1 4242 4242 0 -1 4228300"}
    for pid, stat in stats.items():
        (proc_dir / str(pid)).mkdir(parents=True)
        (proc_dir / str(pid) / "stat").write_text(stat + "\n", encoding="utf-8")
    (proc_dir / "self").mkdir()
    note = tmp_path / "LIVE.json"
    note.write_text(json.dumps({"pid": 4243}), encoding="utf-8")
    live_stat = os.path.join(str(proc_dir), "4245")
    kills = []
    with monkeypatch.context() as m:
        m.setattr(lane, "PROC", str(proc_dir), raising=False)
        m.setattr(lane, "KILL_WAIT", 0.3)
        m.setattr(lane, "live_note", lambda _lane: note)
        m.setattr(signal, "SIGKILL", 9, raising=False)
        # As Linux does while a group still holds a zombie: the signal goes on succeeding.
        m.setattr(os, "killpg", lambda group, sig: kills.append(group), raising=False)
        m.setattr(os, "kill", lambda pid, sig: None)
        m.setattr(os, "name", "posix")
        left = lane.stop_tree(Keep())
        lane.drop_dead_note(str(tmp_path))
        # One member still running: the group is not stopped, as before.
        os.mkdir(live_stat)
        with open(os.path.join(live_stat, "stat"), "w", encoding="utf-8") as fh:
            fh.write("4245 (python3) R 1 4242 4242 0 -1 4194304\n")
        still = lane.stop_tree(Keep())
    assert kills and set(kills) == {4242}
    assert left == [], "a group of zombies only was reported as not confirmed stopped"
    assert not note.exists(), "LIVE.json naming a zombie holder was left to refuse the next open"
    assert still == [4242]


class Reached(Exception):
    """open_lane got past the root check."""


def test_reopen_same_root_other_case(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    other = tmp_path / "PROJ"                      # the same folder on a volume that ignores case
    if not other.is_dir():
        pytest.skip("this volume tells letter case apart, so PROJ is another folder")
    lane_dir = tmp_path / "lane"
    lane_dir.mkdir()
    (lane_dir / "LANE.json").write_text(json.dumps({"root": str(root), "state": "closed"}), encoding="utf-8")

    def resolve(self, strict=False):
        # macOS: resolve() keeps the case as typed, and paths compare case-sensitively
        return PurePosixPath(Path(os.path.abspath(self)).as_posix())

    def stop(*args):
        raise Reached

    with monkeypatch.context() as m:
        m.setattr(Path, "resolve", resolve)
        m.setattr(lane, "lane_prefix", stop)       # the first step after the root check
        try:
            code = lane.open_lane(None, other, lane_dir)
        except Reached:
            code = None
    out = capsys.readouterr().out
    assert code is None, f"reopen of the same folder was refused with exit {code}: {out}"


def test_named_pipe_is_not_opened(tmp_path, monkeypatch):
    """A named pipe inside ROOT must be refused before open(), which would block for ever waiting for a writer.
    Windows has no FIFOs, so one is simulated: a path that exists but is not a regular file (is_file() is False,
    as it is for a FIFO on Linux and macOS), and every open of it is counted instead of being left to hang."""
    root = tmp_path / "root"
    (root / "run").mkdir(parents=True)
    (root / "run" / "ctl").write_text("x\n", encoding="utf-8")
    (root / "run" / "real.txt").write_text("x\n", encoding="utf-8")

    real_is_file = Path.is_file

    def fake_is_file(self, *args, **kwargs):
        if self.name == "ctl":
            return False
        return real_is_file(self, *args, **kwargs)

    opened = []

    def fake_open(file, *args, **kwargs):
        if Path(file).name == "ctl":
            opened.append(str(file))
        return builtins.open(file, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    monkeypatch.setattr(lane, "open", fake_open, raising=False)

    got, why = lane.disk_lines(str(root), "run/ctl", [1])
    assert opened == [], "disk_lines opened a path that is not a regular file; on a named pipe this blocks for ever"
    assert got is None
    assert why

    out = lane.confirm_on_disk(str(root), "run/ctl", 1, "x")
    assert out["confirmed"] is False
    assert opened == []

    got, why = lane.disk_lines(str(root), "run/real.txt", [1])
    assert why is None and got == {1: "x"}


class Stand:
    """A module as lane.py alone sees it: pathlib and pytest keep the real one."""
    def __init__(self, real, **own):
        self.__dict__.update(own, real=real)

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_posix_close_waits_for_keeper(tmp_path, monkeypatch, capsys):
    root, home, stat = tmp_path / "root", tmp_path / "lane", tmp_path / "proc" / "4242" / "stat"
    for folder in (root, home / "index", home / "count-open", stat.parent):
        folder.mkdir(parents=True)
    (home / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    note, now = home / "index" / "LIVE.json", {"clock": 0.0}

    def kill(pid, sig):
        assert (pid, sig) == (4242, 0)
        if now["error"]:
            raise now["error"]

    def waitpid(pid, flags):
        if not now["child"]:
            raise ChildProcessError()
        now.update(child=False, error=ProcessLookupError())
        return pid, 0

    def case(error=None, state="S", age="02:00:00", child=False):
        now.update(error=error, age=age, child=child)
        stat.write_text(f"4242 (python3) {state} 1 4242 4242", encoding="utf-8")
        info = {"root": str(root), "state": "open", "held": True, "holder_pid": 4242}
        (home / "LANE.json").write_text(json.dumps(info), encoding="utf-8")
        os.utime(home / "LANE.json", (time.time() - 3600,) * 2)
        note.write_text(json.dumps({"root": str(root), "pid": 4243}), encoding="utf-8")

    def close():
        code = lane.main(["close", str(home)])
        return code, json.loads(capsys.readouterr().out).get("holder_stopped")

    with monkeypatch.context() as m:
        m.setattr(lane, "PROC", str(tmp_path / "proc"))
        m.setattr(lane, "ask_holder", lambda *a: note.unlink() or {})
        m.setattr(lane, "os", Stand(os, name="posix", kill=kill, waitpid=waitpid, WNOHANG=1))
        m.setattr(lane, "time", Stand(time, monotonic=lambda: now["clock"], sleep=lambda s: now.update(clock=now["clock"] + s)))
        m.setattr(lane, "subprocess", Stand(subprocess, run=lambda *a, **k: SimpleNamespace(stdout=now["age"])))
        case()
        assert close() == (7, None), "a holder that still runs was reported as stopped"
        assert not note.exists() and close() == (7, None), "a second close skipped the wait"
        now["error"] = ProcessLookupError()
        assert close() == (0, True)
        case(error=PermissionError())
        assert close() == (7, None)
        for ended in ({"state": "Z"}, {"child": True}, {"age": "00:05"}, {"age": "00:05", "error": PermissionError()}):
            case(**ended)
            assert close() == (0, True), ended
    if os.name != "nt":                               # a real process, where there is a real POSIX system
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as real:
            lingering = lane.wait_for_keeper(real.pid, None, 100)
            real.kill()
            assert (lingering, lane.wait_for_keeper(real.pid)) == (False, True)


def test_reused_pid_counts_as_ended(tmp_path, monkeypatch):
    seen = tmp_path / "LIVE.json"
    seen.write_text("{}", encoding="utf-8")
    hour_ago = time.time() - 3600
    os.utime(seen, (hour_ago, hour_ago))          # the holder wrote its notice an hour ago, then died
    age = {"etime": "00:05"}
    calls = []

    def fake_kill(pid, sig):
        raise PermissionError(1, "Operation not permitted")      # the id now belongs to another user's daemon

    def fake_run(cmd, *args, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(stdout=f"   {age['etime']}\n", stderr="", returncode=0)

    with monkeypatch.context() as m:              # act as Linux or macOS only for these calls
        m.setattr(lane.os, "name", "posix")
        m.setattr(lane.os, "kill", fake_kill, raising=False)
        m.setattr(lane.subprocess, "run", fake_run)
        young = lane.has_ended(4242, seen)        # started 5 s ago: after the notice, so only a reused id
        age["etime"] = "2-03:04:05"
        old = lane.has_ended(4242, seen)          # started two days ago: before the notice, may be the holder
        age["etime"] = ""
        unknown = lane.has_ended(4242, seen)      # ps names no such process: not known, so not ended

    assert young is True, "a process younger than LIVE.json only has the holder's old id"
    assert old is False
    assert unknown is False
    assert calls and calls[0][0] == "ps" and "4242" in calls[0]


def old_write_text(self, data, encoding=None, errors=None):
    """Path.write_text as it was before Python 3.10: no newline keyword."""
    with self.open("w", encoding=encoding, errors=errors) as fh:
        return fh.write(data)


def test_close_without_newline_keyword(tmp_path, monkeypatch, capsys):
    root, folder = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    (folder / "count-open").mkdir(parents=True)
    with open(folder / "count-open" / "files.tsv", "w", encoding="utf-8") as fh:
        fh.write("")
    info = {"root": str(root), "state": "open", "held": False, "opened": "2026-01-01 00:00:00", "note": "a run"}
    with open(folder / "LANE.json", "w", encoding="utf-8") as fh:
        fh.write(json.dumps(info))
    monkeypatch.setattr(lane, "walk", lambda r: {"a.txt": (1, 1)})
    monkeypatch.setattr(Path, "write_text", old_write_text)      # the Python 3.8 and 3.9 signature

    code = lane.main(["close", str(folder)])

    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["state"] == "closed"
    body = (folder / "CLOSE.md").read_bytes()
    assert b"- a.txt" in body
    assert b"\r" not in body
    with open(folder / "LANE.json", encoding="utf-8") as fh:
        assert json.load(fh)["state"] == "closed"


def run_lane(*argv):
    """Run lane.py in this process: (exit code, the one JSON object it printed)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lane.main([str(a) for a in argv])
    text = out.getvalue()
    try:
        return code, json.loads(text)
    except ValueError:
        return code, text


def write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8", newline="\n")


OWN = {"bridge", "count", "meaning_packet", "packet"}      # lane.py's neighbours that need the standard library only


def outside_imports(source):
    """The modules this source imports that are neither the standard library nor in OWN, in order. Read from the
    syntax, so `from x import y`, `import a, x` and import_module("x") are seen and a comment is not."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.append(node.module or ".")                # a relative import is not the standard library either
        elif (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__")
              and node.args):
            found.append(node.args[0].value if isinstance(node.args[0], ast.Constant) else "a computed name")
    tops = [str(name).split(".")[0] for name in found]
    return [top for top in tops if top not in sys.stdlib_module_names and top not in OWN]


def touch_later(path):
    """Move a file's modified time on by a minute, so a change of time alone is seen whatever the clock grain."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 60_000_000_000))


class LaneBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root, self.lane, self.no_model = base / "the root", base / "the lane", base / "no model"
        self.no_model.mkdir()
        write(self.root / "src" / "app.py", "def go():\n    return 'here'\n\n# the end\n")
        write(self.root / "data" / "settings.json", '{"a": 1}\n')
        write(self.root / "notes.md", "first\nsecond\n")
        (self.root / "bin").mkdir()
        (self.root / "bin" / "blob.bin").write_bytes(b"\x00\x01\x02")

    def tearDown(self):
        self.tmp.cleanup()

    def open(self, lane_dir=None, *more):
        return run_lane("open", self.root, lane_dir or self.lane, "--model", self.no_model, "--note", "a test run", *more)


class OpenTests(LaneBase):
    def test_open_writes_the_snapshot_and_lane_json(self):
        code, out = self.open()
        self.assertEqual(code, 0, out)
        self.assertTrue((self.lane / "count-open" / "files.tsv").is_file())
        listed = (self.lane / "count-open" / "files.tsv").read_text(encoding="utf-8")
        for rel in ("src/app.py", "data/settings.json", "bin/blob.bin"):
            self.assertIn(rel, listed)
        info = json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))
        self.assertEqual(info["state"], "open")
        self.assertFalse(info["held"])
        self.assertEqual(info["note"], "a test run")
        self.assertEqual(Path(info["root"]), self.root.resolve())
        self.assertTrue(info["opened"])
        self.assertTrue(info["why_not_held"])                 # it says what is missing
        self.assertEqual(out["state"], "open")
        self.assertFalse(out["held"])

    def test_a_second_open_is_refused(self):
        self.assertEqual(self.open()[0], 0)
        code, out = self.open()
        self.assertEqual(code, lane.EXIT_STATE)
        self.assertNotEqual(code, 0)
        self.assertIn("open", out["error"])

    def test_a_root_that_is_not_a_folder_is_bad_usage(self):
        code, out = run_lane("open", self.root / "nothing here", self.lane, "--model", self.no_model)
        self.assertEqual(code, lane.EXIT_USAGE)
        self.assertFalse((self.lane / "LANE.json").exists())

    def test_help_has_examples(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit) as stop:
                lane.main(["--help"])
        self.assertEqual(stop.exception.code, 0)
        self.assertIn("lane.py open", out.getvalue())
        self.assertIn("lane.py close", out.getvalue())


class ChangedTests(LaneBase):
    def test_changed_sees_added_changed_and_deleted_of_any_kind(self):
        self.open()
        write(self.root / "src" / "new.py", "x = 1\n")
        write(self.root / "data" / "added.json", "[]\n")
        write(self.root / "data" / "settings.json", '{"a": 2, "b": 3}\n')     # a new size
        touch_later(self.root / "notes.md")                                  # the same size, a new time
        (self.root / "bin" / "blob.bin").unlink()
        code, out = run_lane("changed", self.lane)
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(out["added"]), ["data/added.json", "src/new.py"])
        self.assertEqual(sorted(out["changed"]), ["data/settings.json", "notes.md"])
        self.assertEqual(out["deleted"], ["bin/blob.bin"])
        self.assertEqual(out["counts"], {"added": 2, "changed": 2, "deleted": 1})

    def test_nothing_changed_gives_empty_lists(self):
        self.open()
        code, out = run_lane("changed", self.lane)
        self.assertEqual(code, 0)
        self.assertEqual(out["counts"], {"added": 0, "changed": 0, "deleted": 0})

    def test_changed_leaves_the_lane_folder_out(self):
        inside = self.root / "lane here"
        self.assertEqual(self.open(inside)[0], 0)
        listed = (inside / "count-open" / "files.tsv").read_text(encoding="utf-8")
        self.assertNotIn("lane here/", listed)
        write(inside / "extra.json", "{}\n")                                 # the lane writes its own files
        write(self.root / "real.txt", "a real change\n")
        code, out = run_lane("changed", inside)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["added"], ["real.txt"])
        self.assertEqual(out["changed"], [])
        self.assertEqual(out["deleted"], [])

    def test_a_folder_that_is_not_a_lane(self):
        code, out = run_lane("changed", self.root)
        self.assertEqual(code, lane.EXIT_NO_LANE)


class CheckTests(LaneBase):
    def test_plain_substring_is_not_enough_for_a_number(self):
        write(self.root/"n.py", "LIVE_WAIT = 300\nv = 30.5\n")
        for quote in ("LIVE_WAIT = 30","v = 30","", "WAIT"):
            self.assertFalse(lane.confirm_on_disk(self.root,"n.py",1,quote)["confirmed"])
        self.assertTrue(lane.confirm_on_disk(self.root,"n.py",1,"LIVE_WAIT = 300")["on_that_exact_line"])

    def findings(self, rows, name="findings.tsv"):
        p = Path(self.tmp.name) / name
        p.write_text("".join("\t".join(map(str, r)) + "\n" for r in rows), encoding="utf-8")
        return p

    def test_check_confirms_a_true_finding_and_rejects_a_false_one_from_disk(self):
        self.open()
        f = self.findings([("src/app.py", 2, '"return \'here\'"'), ("src/app.py", 2, "return 'there'"),
                           ("data/settings.json", 1, '"a": 1'), ("src/app.py", 1, "the end"), ("../outside.txt", 1, "x")])
        write(Path(self.tmp.name) / "outside.txt", "x\n")     # it is there and has the words: only the refusal says no
        out_file = Path(self.tmp.name) / "checked.tsv"
        code, out = run_lane("check", self.lane, f, "--out", out_file)
        self.assertEqual(code, lane.EXIT_NOT_CONFIRMED, out)
        verdicts = [(r["path"], r["verdict"], r["on_that_exact_line"]) for r in out["results"]]
        self.assertEqual(verdicts, [("src/app.py", "CONFIRMED", True), ("src/app.py", "NOT CONFIRMED", False),
                                    ("data/settings.json", "CONFIRMED", True), ("src/app.py", "CONFIRMED", False),
                                    ("../outside.txt", "NOT CONFIRMED", False)])
        self.assertTrue(all(r["how"] == "disk" for r in out["results"][:4]))
        self.assertIn("refused", out["results"][4]["note"])
        rows = [line.split("\t") for line in out_file.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0][:4], ["src/app.py", "2", "CONFIRMED", "yes"])
        self.assertEqual(rows[1][:4], ["src/app.py", "2", "NOT CONFIRMED", "no"])

    def test_all_confirmed_exits_0(self):
        self.open()
        code, out = run_lane("check", self.lane, self.findings([("notes.md", 2, "second")]), "--out", Path(self.tmp.name) / "c.tsv")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["confirmed"], 1)

    def test_check_goes_through_the_holder_when_it_is_live(self):
        self.open()
        asked, tokens = [], []

        class StandIn(BaseHTTPRequestHandler):
            def do_POST(self):
                asked.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                tokens.append(self.headers["X-Token"])
                body = json.dumps({"confirmed": True, "on_that_exact_line": True, "found": True, "note": "held"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        server = HTTPServer(("127.0.0.1", 0), StandIn)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            (self.lane / "index").mkdir(exist_ok=True)
            (self.lane / "index" / "LIVE.json").write_text(json.dumps({"port": server.server_port, "token": "t"}), encoding="utf-8")
            code, out = run_lane("check", self.lane, self.findings([("src/app.py", 9, "only the stand-in says so")]),
                            "--out", Path(self.tmp.name) / "c.tsv")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(code, 0, out)
        self.assertEqual(asked, [("/confirm", {"path": "src/app.py", "line": 9, "quote": "only the stand-in says so"})])
        self.assertEqual(tokens, ["t"])                       # the real holder refuses a request without LIVE.json's token
        self.assertEqual(out["results"][0]["how"], "holder")


class CompareTests(LaneBase):
    def rows(self, name, rows):
        p = Path(self.tmp.name) / name
        p.write_text("# lane check\n" + "".join("\t".join(r) + "\n" for r in rows), encoding="utf-8")
        return p

    def test_two_that_agree(self):
        a = self.rows("a.tsv", [("x.py", "3", "CONFIRMED", "yes", "q", "disk")])
        b = self.rows("b.tsv", [("x.py", "3", "CONFIRMED", "yes", "q", "holder")])
        code, out = run_lane("compare", a, b)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["counts"], {"agree": 1, "differ": 0, "only_a": 0, "only_b": 0})

    def test_two_that_differ(self):
        a = self.rows("a.tsv", [("x.py", "3", "CONFIRMED", "yes", "q", "disk"), ("y.py", "1", "CONFIRMED", "yes", "q", "disk")])
        b = self.rows("b.tsv", [("x.py", "3", "NOT CONFIRMED", "no", "q", "disk"), ("z.py", "2", "CONFIRMED", "no", "q", "disk")])
        code, out = run_lane("compare", a, b)
        self.assertEqual(code, lane.EXIT_DIFFER)
        self.assertNotEqual(code, 0)
        self.assertEqual(out["counts"], {"agree": 0, "differ": 1, "only_a": 1, "only_b": 1})
        self.assertEqual(out["differ"][0]["path"], "x.py")

    def test_two_findings_files(self):
        a = self.rows("a.tsv", [("x.py", "3", "some words")])
        b = self.rows("b.tsv", [("x.py", "3", '"some   words"')])
        code, out = run_lane("compare", a, b)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["counts"], {"agree": 1, "differ": 0, "only_a": 0, "only_b": 0})   # matched, not passed over


class CloseTests(LaneBase):
    def test_close_writes_the_page_and_sets_the_state(self):
        self.open()
        write(self.root / "VERIFY-REPORT.md", "PASS: 7 of 7 findings confirmed\n\nmore detail\n")
        write(self.root / "data" / "settings.json", '{"a": 22}\n')
        (self.root / "bin" / "blob.bin").unlink()
        before = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*"))
        code, out = run_lane("close", self.lane)
        self.assertEqual(code, 0, out)
        page = (self.lane / "CLOSE.md").read_text(encoding="utf-8")
        self.assertIn("a test run", page)
        self.assertIn("Added (1)", page)
        self.assertIn("Changed (1)", page)
        self.assertIn("Deleted (1)", page)
        self.assertIn("VERIFY-REPORT.md", page)
        self.assertIn("PASS: 7 of 7 findings confirmed", page)
        self.assertIn("bin/blob.bin", page)
        info = json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))
        self.assertEqual(info["state"], "closed")
        self.assertTrue(info["closed"])
        self.assertEqual(before, sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*")))   # nothing moved
        self.assertEqual(run_lane("close", self.lane)[0], lane.EXIT_STATE)                                          # closed once only
        self.assertEqual(run_lane("status", self.lane)[1]["state"], "closed")

    def test_long_lists_are_cut_at_200(self):
        self.open()
        for i in range(205):
            write(self.root / "many" / f"f{i:03d}.txt", "x\n")
        page_file = Path(self.tmp.name) / "page.md"
        code, out = run_lane("close", self.lane, "--page", page_file)
        self.assertEqual(code, 0, out)
        page = page_file.read_text(encoding="utf-8")
        self.assertIn("Added (205)", page)
        self.assertIn("and 5 more", page)
        self.assertNotIn("many/f204.txt", page)

    def test_a_closed_lane_can_be_opened_again(self):
        self.open()
        run_lane("close", self.lane)
        self.assertEqual(self.open()[0], 0)


class StatusTests(LaneBase):
    def test_status_of_an_open_lane(self):
        self.open()
        code, out = run_lane("status", self.lane)
        self.assertEqual(code, 0)
        self.assertEqual(out["state"], "open")
        self.assertFalse(out["held"])
        self.assertFalse(out["live"])
        self.assertTrue(out["since"])


class NoNamesTests(unittest.TestCase):
    def test_lane_py_names_no_person_or_home(self):
        text = (SCRIPTS / "lane.py").read_text(encoding="utf-8")
        for bad in ("Outlook Claude", "C:/Users", "C:\\Users", "/home/"):
            self.assertNotIn(bad, text)

    def test_lane_py_uses_the_standard_library_only(self):
        self.assertEqual(outside_imports((SCRIPTS / "lane.py").read_text(encoding="utf-8")), [])


def run_close(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lane.main([str(a) for a in argv])
    return code, json.loads(out.getvalue())


class CloseRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root, self.lane, no_model = base / "root", base / "lane", base / "no model"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        no_model.mkdir()
        code, _ = run_close("open", self.root, self.lane, "--model", no_model)
        self.assertEqual(code, 0)
        self.asked = []
        self.patch = mock.patch.object(lane, "ask_holder", lambda ln, path, payload: self.asked.append(path))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_close_does_not_ask_for_a_refresh(self):
        code, out = run_close("close", self.lane)
        self.assertEqual(code, 0, out)
        self.assertNotIn("/refresh", self.asked)

    def test_changed_still_asks_for_a_refresh(self):
        code, out = run_close("changed", self.lane)
        self.assertEqual(code, 0, out)
        self.assertIn("/refresh", self.asked)
        self.assertIn("holder_refresh", out)


HOLDER = '''
import json, os, subprocess, sys, time
from pathlib import Path
here, index = Path(__file__).parent, Path(sys.argv[3])
mode = (here / "mode").read_text()
if sys.argv[1] == "keep":
    cmd = [sys.executable, "-u", __file__, "start", *sys.argv[2:]]
    if mode == "keeper dies":
        subprocess.Popen(cmd)
        while not (here / "beat").exists():
            time.sleep(0.05)
        sys.exit(9)
    sys.exit(subprocess.run(cmd).returncode)
(here / "pid").write_text(str(os.getpid()))         # before the first beat: where `beat` is, this is whole
end = time.monotonic() + 60
while time.monotonic() < end and not (here / "quit").exists():
    with open(here / "beat", "a") as f:
        f.write(".")
    time.sleep(0.1)
'''


def ended(pid, wait):
    """True when that process has gone, at once or within `wait` seconds. Asked of the system, not of lane.py."""
    if os.name == "nt":
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p               # a handle is a pointer: an int would cut it short
        k.WaitForSingleObject.argtypes, k.CloseHandle.argtypes = [ctypes.c_void_p, ctypes.c_uint32], [ctypes.c_void_p]
        handle = k.OpenProcess(0x00100000, False, pid)        # SYNCHRONIZE: enough to wait, not to end it
        if not handle:
            if ctypes.get_last_error() != 87:                 # ERROR_INVALID_PARAMETER: no process has this id
                raise ctypes.WinError(ctypes.get_last_error())
            return True
        try:
            return k.WaitForSingleObject(handle, int(wait * 1000)) == 0
        finally:
            k.CloseHandle(handle)
    end = time.monotonic() + wait
    while True:
        try:
            os.kill(pid, 0)                                   # signal 0 sends nothing, it only asks
        except ProcessLookupError:
            return True
        except OSError:
            pass
        if time.monotonic() >= end:
            return False
        time.sleep(0.02)


class FailedOpen(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        self.root, self.lane, self.here = base / "root", base / "lane", base / "scripts"
        self.root.mkdir()
        shutil.copytree(SCRIPTS, self.here, ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "a.py").write_text("x = 1\n", encoding="utf-8")
        (self.here / "index.py").write_text("", encoding="utf-8")
        (self.here / "holder.py").write_text(HOLDER, encoding="utf-8")
        self.beat, self.note = self.here / "beat", self.lane / "index" / "LIVE.json"
        self.addCleanup(self.end_stand_in)

    def end_stand_in(self):
        (self.here / "quit").touch()
        self.running(10)                                      # it looks for `quit` ten times a second

    def running(self, wait=0):
        """Whether the stand-in holder is still there after `wait` seconds; it returns as soon as it has gone."""
        if not self.beat.exists():
            return False
        return not ended(int((self.here / "pid").read_text()), wait)

    def last_moment(self):
        """The clock of a holder that goes live just as the wait runs out: its notice appears with the very reading
        that says the time is up, so no earlier look can have seen it. Never at the first reading, which sets the end."""
        self.readings += 1
        if self.readings == 1 or not self.beat.exists():
            return time.monotonic()
        self.note.parent.mkdir(exist_ok=True)
        self.note.write_text(json.dumps({"pid": int((self.here / "pid").read_text())}), encoding="utf-8")
        return time.monotonic() + 10_000

    def clock(self):
        """The wait runs out as soon as the holder is known to run, however slow the machine is."""
        return time.monotonic() + (10_000 if self.beat.exists() else 0)

    def open(self, mode="never live", sleep=time.sleep, clock=None):
        (self.here / "mode").write_text(mode)
        shim = types.SimpleNamespace(monotonic=clock or self.clock, sleep=sleep, strftime=time.strftime, perf_counter=time.perf_counter)
        with patch.object(lane, "HERE", self.here), patch.object(lane, "time", shim), \
                patch.object(lane, "missing", return_value=([], "model")):
            return self.run_lane("open", self.root, self.lane)

    def run_lane(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = lane.main([str(a) for a in argv])
        return code, json.loads(out.getvalue())

    def assert_stopped(self):
        self.assertTrue(self.beat.exists(), "the stand-in holder never ran")
        self.assertFalse(self.running(2), "the holder is still running after open returned")

    def test_a_timeout_stops_the_holder_and_the_status_is_true(self):
        code, out = self.open()
        self.assertEqual(code, 0)
        self.assert_stopped()
        self.assertFalse(out["held"])
        _, status = self.run_lane("status", self.lane)
        self.assertFalse(status["held"])
        self.assertFalse(status["live"])
        self.assertIn("the holder was stopped", status["why_not_held"])

    @unittest.skipUnless(os.name == "nt", "a Windows venv puts a launcher process above each Python")
    def test_a_timeout_stops_the_holder_under_a_venv_launcher(self):
        venv = self.here / "venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, stdin=subprocess.DEVNULL)
        with patch.object(lane.sys, "executable", str(venv / "Scripts" / "python.exe")):
            self.open()
        self.assert_stopped()

    def test_a_dead_keeper_leaves_no_holder(self):
        _, out = self.open("keeper dies", clock=time.monotonic)
        self.assertIn("ended with code 9", out["why_not_held"])
        self.assert_stopped()

    def test_an_interrupted_open_leaves_no_holder(self):
        def sleep(seconds):
            if self.beat.exists() and not interrupted:
                interrupted.append(1)
                raise KeyboardInterrupt
            time.sleep(seconds)
        interrupted = []
        with self.assertRaises(KeyboardInterrupt):
            self.open(sleep=sleep, clock=time.monotonic)
        self.assert_stopped()

    def test_a_holder_live_at_the_last_moment_is_kept(self):
        self.readings = 0
        _, out = self.open(clock=self.last_moment)
        self.assertGreater(self.readings, 1)
        self.assertTrue(out["held"], out["why_not_held"])
        self.assertTrue(self.running())

    def test_a_stopped_holder_leaves_no_notice(self):
        real = lane.stop_tree

        def late(proc):
            self.note.parent.mkdir(exist_ok=True)
            self.note.write_text(json.dumps({"pid": proc.pid}), encoding="utf-8")
            return real(proc)
        with patch.object(lane, "stop_tree", late):
            _, out = self.open()
        self.assertFalse(out["held"])
        self.assertFalse(self.note.exists())

    def test_a_notice_of_another_running_holder_stays(self):
        real = lane.stop_tree

        def other(proc):
            self.note.parent.mkdir(exist_ok=True)
            self.note.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
            return real(proc)
        with patch.object(lane, "stop_tree", other):
            self.open()
        self.assertTrue(self.note.exists())

    def test_an_unconfirmed_stop_is_not_called_stopped(self):
        with patch.object(lane, "stop_tree", return_value=[4242]):
            _, out = self.open()
        self.assertNotIn("was stopped", out["why_not_held"])
        self.assertIn("4242", out["why_not_held"])


class Handoff(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name)

    def compare(self, a, b):
        first, second = self.path / "a.tsv", self.path / "b.tsv"
        first.write_text(a, encoding="utf-8")
        second.write_text(b, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            return lane.main(["compare", str(first), str(second)])

    def test_compare_keeps_different_quotes_distinct(self):
        a = "app.py\t8\tCONFIRMED\tyes\treturn value\tdisk\n"
        b = "app.py\t8\tCONFIRMED\tyes\treturn other\tholder\n"
        self.assertEqual(self.compare(a, b), lane.EXIT_DIFFER)
        self.assertEqual(self.compare(a, a.replace("disk", "holder")), 0)

    def test_duplicate_locations_cannot_mask_a_disagreement(self):
        first = "app.py\t8\ttrue\napp.py\t8\tfalse\n"
        last = "app.py\t8\tfalse\n"
        self.assertNotEqual(self.compare(first, last), 0)
        self.assertEqual(self.compare(first, first), 0)

    def test_empty_and_invalid_finding_are_not_evidence(self):
        for body in ("", "# heading\n", "app.py\t0\tfoo", "app.py\t1\t   "):
            with self.subTest(body=body):
                target = self.path / "empty.tsv"
                target.write_text(body, encoding="utf-8")
                with self.assertRaises(ValueError):
                    lane.read_findings(target)

    @unittest.skipUnless(os.name == "nt", "Windows prevents removing open files")
    def test_successful_close_releases_the_log(self):
        project = self.path / "root"
        project.mkdir()
        folder = self.path / "lane"
        marker = folder / "index/LIVE.json"
        marker.parent.mkdir(parents=True)
        marker.write_text(json.dumps({"root": str(project)}), encoding="utf-8")
        release = self.path / "release"
        # The stand-in holds the log until it is released, then for 0.2 s more: a wait that returns at once is seen.
        script = "import os, sys, time\nwhile not os.path.exists(sys.argv[1]):\n    time.sleep(0.02)\ntime.sleep(0.2)"
        with (folder / "holder.log").open("a") as log:
            proc = subprocess.Popen([sys.executable, "-I", "-B", "-c", script, str(release)], stdout=log, stderr=log)
        real = lane.wait_for_keeper

        def waited(*args, **kw):                        # released only once close waits: it ends because close waited
            release.touch()
            return real(*args, **kw)
        try:
            lane.write_lane(folder, {"root": str(project), "state": "open", "opened": "now", "held": True,
                                     "holder_pid": proc.pid})
            def answer(_folder, endpoint, data):
                if endpoint == "/stop":
                    marker.unlink()
                    return {"stopping": True}
                return {}
            empty = {"added": [], "changed": [], "deleted": [],
                     "counts": {"added": 0, "changed": 0, "deleted": 0}}
            with patch.object(lane, "ask_holder", side_effect=answer), patch.object(lane, "changes", return_value=empty), \
                    patch.object(lane, "wait_for_keeper", waited):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(lane.main(["close", str(folder)]), 0)
            self.assertIsNotNone(proc.poll())
            (folder / "holder.log").unlink()
        finally:
            release.touch()
            proc.wait(timeout=10)


# Stands in for holder.py keep: never live, and ends by itself if a test fails.
KEEPER = ("import os, sys, time\n"
          "end = time.time() + 90\n"
          "while time.time() < end and not os.path.exists(sys.argv[1]):\n"
          "    time.sleep(0.1)\n")


OPENER = ("import importlib, sys\n"
          "sys.path.insert(0, sys.argv[1])\n"
          "import conftest\n"
          "t = importlib.import_module(sys.argv[2])\n"
          "t.fake(sys.argv[5])\n"
          "sys.exit(t.lane.main(['open', sys.argv[3], sys.argv[4]]))\n")


def fake(stop, put=setattr, started=None):
    """No model and no index build; the holder is KEEPER. started: gets each holder process."""
    def run(cmd, **kw):
        if any(str(c).endswith("index.py") for c in cmd):
            return subprocess.CompletedProcess(cmd, 0)
        return subprocess.run(cmd, **kw)

    def popen(cmd, **kw):
        proc = subprocess.Popen([sys.executable, "-c", KEEPER, str(stop)], **kw)
        if started is not None:
            started.append(proc)
        return proc
    put(lane, "missing", lambda model: ([], "model"))
    put(lane, "subprocess", SimpleNamespace(**{**vars(subprocess), "run": run, "Popen": popen}))


def state(folder):
    info = lane.read_lane(folder)
    return info and info.get("state")


def folders(tmp_path):
    root, folder = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    folder.mkdir()
    (root / "a.txt").write_text("some words\n", encoding="utf-8")
    return root, folder


def test_killed_open_can_be_seen_and_closed(tmp_path, capsys):
    root, folder = folders(tmp_path)
    stop = tmp_path / "stop"
    here = Path(__file__).resolve()
    opener = subprocess.Popen([sys.executable, "-c", OPENER, str(here.parent), here.stem, str(root), str(folder), str(stop)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 60
        while not (folder / "holder.log").exists() and opener.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        end = time.monotonic() + 10
        while state(folder) is None and time.monotonic() < end:
            time.sleep(0.05)
        assert state(folder) == "opening"
        pid = lane.read_lane(folder)["holder_pid"]

        capsys.readouterr()
        assert lane.main(["status", str(folder)]) == 0
        assert json.loads(capsys.readouterr().out)["state"] == "opening"
        assert lane.main(["close", str(folder)]) == 3
        assert "still running" in json.loads(capsys.readouterr().out)["error"]
        assert state(folder) == "opening"
        assert not lane.has_ended(pid, None)

        opener.kill()
        opener.wait()
        end = time.monotonic() + 10
        while time.monotonic() < end:
            with lane.opening(folder) as mine:
                if mine:
                    break
            time.sleep(0.05)
        assert not lane.has_ended(pid, None)

        assert lane.main(["open", str(root), str(folder)]) == 3
        assert "close it first" in json.loads(capsys.readouterr().out)["error"]
        assert lane.main(["close", str(folder)]) == 0
        assert json.loads(capsys.readouterr().out)["holder_stopped"] is True
        assert state(folder) == "closed"
        assert lane.wait_for_keeper(pid) is True
    finally:
        stop.write_text("", encoding="utf-8")
        if opener.poll() is None:
            opener.kill()
        opener.wait()


@pytest.mark.parametrize("before", [None, "closed"])
def test_interrupted_open_leaves_the_lane_as_it_was(tmp_path, monkeypatch, before):
    root, folder = folders(tmp_path)
    stop = tmp_path / "stop"
    if before:
        lane.write_lane(folder, {"root": str(root.resolve()), "state": before})
    holders = []
    fake(stop, monkeypatch.setattr, holders)
    seen, real_sleep = [], time.sleep

    def sleep(seconds):
        if not seen:
            seen.append(state(folder))
            raise KeyboardInterrupt
        real_sleep(seconds)
    monkeypatch.setattr(lane, "time", SimpleNamespace(**{**vars(time), "sleep": sleep}))
    try:
        with pytest.raises(KeyboardInterrupt):
            lane.main(["open", str(root), str(folder)])
        ended = [proc.poll() is not None for proc in holders]     # read before the stop file can end the holder
    finally:
        stop.write_text("", encoding="utf-8")
        for proc in holders:
            proc.wait(timeout=30)
    assert ended == [True]                    # no lane record names the holder, so open itself must have stopped it
    assert seen == ["opening"]
    assert state(folder) == before


def test_long_line_refuses_only_findings_near_it(tmp_path, monkeypatch, capsys):
    root, folder = folders(tmp_path)
    lines = [f"filler words {n}" for n in range(1, 21)]
    lines[9] = "x" * 200
    (root / "notes.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    lane.write_lane(folder, {"root": str(root.resolve()), "state": "open"})
    findings = tmp_path / "findings.tsv"
    findings.write_text("".join(f"notes.txt\t{n}\tfiller words {n}\n" for n in (1, 9, 20)), encoding="utf-8")
    monkeypatch.setattr(lane, "LINE_MAX", 50)
    assert lane.main(["check", str(folder), str(findings), "--out", str(tmp_path / "out.tsv")]) == 5
    results = json.loads(capsys.readouterr().out)["results"]
    assert [r["verdict"] for r in results] == ["CONFIRMED", "NOT CONFIRMED", "CONFIRMED"]
    assert results[1]["note"] == "refused: a line is too long to read"


BAD_NOTES = ['{"pid": 12', '[]', '{"pid": "x"}']


class FakeProc:
    pid = 4321
    returncode = 1

    def __init__(self, interrupt=False):
        self.interrupt = interrupt

    def poll(self):
        if self.interrupt:
            raise KeyboardInterrupt
        return self.returncode


def refuse_reads(monkeypatch, name, times):
    real, left = Path.read_text, [times]

    def read_text(self, *args, **kwargs):
        if self.name == name and left[0] > 0:
            left[0] -= 1
            raise PermissionError(13, 'in use')
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_text)
    monkeypatch.setattr(lane.time, 'sleep', lambda seconds: None)


def make_folders(tmp_path):
    root, folder = tmp_path / 'root', tmp_path / 'lane'
    root.mkdir()
    (folder / 'index').mkdir(parents=True)
    return root, folder


def test_read_lane_retries_a_short_refusal(tmp_path, monkeypatch):
    (tmp_path / 'LANE.json').write_text(json.dumps({'root': 'r'}), encoding='utf-8')
    refuse_reads(monkeypatch, 'LANE.json', 2)
    assert lane.read_lane(tmp_path) == {'root': 'r'}


def test_read_live_retries_a_short_refusal(tmp_path, monkeypatch):
    (tmp_path / 'index').mkdir()
    lane.live_note(tmp_path).write_text(json.dumps({'pid': 5}), encoding='utf-8')
    refuse_reads(monkeypatch, 'LIVE.json', 2)
    assert lane.read_live(tmp_path) == {'pid': 5}


def test_a_lasting_refusal_is_still_reported(tmp_path, monkeypatch):
    (tmp_path / 'LANE.json').write_text(json.dumps({'root': 'r'}), encoding='utf-8')
    refuse_reads(monkeypatch, 'LANE.json', 10 ** 6)
    with pytest.raises(ValueError, match='not a lane'):
        lane.read_lane(tmp_path)


@pytest.mark.parametrize('text', BAD_NOTES)
@pytest.mark.parametrize('left', [[], [4321]])
@pytest.mark.parametrize('interrupt', [False, True])
def test_bad_note_goes_only_when_the_tree_is_gone(tmp_path, monkeypatch, text, left, interrupt):
    root, folder = make_folders(tmp_path)
    note = lane.live_note(folder)

    def stop(proc):
        note.write_text(text, encoding='utf-8')
        return left

    monkeypatch.setattr(lane.subprocess, 'Popen', lambda *a, **k: FakeProc(interrupt))
    monkeypatch.setattr(lane, 'stop_tree', stop)
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            lane.start_holder(root, folder, 'model', 60)
    else:
        assert lane.start_holder(root, folder, 'model', 60)[0] is None
    assert note.exists() == bool(left)


def test_bad_note_goes_when_lane_json_cannot_be_written(tmp_path, monkeypatch, capsys):
    root, folder = make_folders(tmp_path)
    note = lane.live_note(folder)

    def run(cmd, **kwargs):
        (folder / 'count-open').mkdir(exist_ok=True)
        (folder / 'count-open' / 'files.tsv').write_text('', encoding='utf-8')
        return subprocess.CompletedProcess(cmd, 0, '', '')

    def start(*args):
        note.write_text('{"pid": 12', encoding='utf-8')
        return FakeProc(), None

    def fail(*args):
        raise OSError('disk full')

    monkeypatch.setattr(lane.subprocess, 'run', run)
    monkeypatch.setattr(lane, 'missing', lambda model: ([], 'model'))
    monkeypatch.setattr(lane, 'start_holder', start)
    monkeypatch.setattr(lane, 'stop_tree', lambda proc: [])
    monkeypatch.setattr(lane, 'write_lane', fail)
    args = argparse.Namespace(model=None, every=60, reserve=False, gpu_idle=30, note='')
    assert lane.open_lane(args, root, folder) == lane.EXIT_FAILED
    assert 'LANE.json could not be written' in json.loads(capsys.readouterr().out)['error']
    assert not note.exists()


@pytest.mark.parametrize('data', [
    codecs.BOM_UTF16_LE + 'PASS: all confirmed\r\nmore\r\n'.encode('utf-16-le'),
    codecs.BOM_UTF16_BE + 'PASS: all confirmed\r\nmore\r\n'.encode('utf-16-be'),
    codecs.BOM_UTF8 + b'PASS: all confirmed\r\nmore\r\n',
    b'\nPASS: all confirmed\nmore\n',
])
def test_verdict_is_read_in_the_encoding_it_was_written(tmp_path, data):
    (tmp_path / 'VERIFY-REPORT.md').write_bytes(data)
    assert lane.verdicts(tmp_path, ['VERIFY-REPORT.md']) == [('VERIFY-REPORT.md', 'PASS: all confirmed')]


def made_lane(tmp_path, root=None, rows=("3\t1\t0\ta.txt",)):
    """A lane written by hand, open and not held, so nothing is counted and no holder is asked."""
    root = root or tmp_path / "root"
    home = tmp_path / "lane"
    (home / "count-open").mkdir(parents=True)
    (home / "count-open" / "files.tsv").write_text("".join(r + "\n" for r in rows), encoding="utf-8")
    (home / "LANE.json").write_text(json.dumps({"root": str(root), "state": "open", "held": False, "opened": "then"}),
                                    encoding="utf-8")
    return root, home


def run_rewrite(capsys, *argv):
    code = lane.main([str(a) for a in argv])
    return code, json.loads(capsys.readouterr().out)


def test_another_writer_taking_the_old_shared_temp_name_does_not_break_this_write(tmp_path, monkeypatch):
    real = os.replace

    def replace(src, dst):
        # The other process's replace lands first: it moves away the temp file every writer used to share.
        (tmp_path / "LANE.json.tmp").unlink(missing_ok=True)
        return real(src, dst)
    monkeypatch.setattr(lane.os, "replace", replace)
    lane.write_lane(tmp_path, {"root": "r", "state": "open"})
    assert json.loads((tmp_path / "LANE.json").read_text(encoding="utf-8"))["state"] == "open"


def test_a_failed_write_leaves_no_temp_file(tmp_path, monkeypatch):
    def replace(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(lane.os, "replace", replace)
    with pytest.raises(OSError):
        lane.write_lane(tmp_path, {"root": "r"})
    assert [p.name for p in tmp_path.iterdir()] == []


def test_a_rewrite_cut_short_leaves_the_snapshot_whole(tmp_path, monkeypatch):
    rows = "1\t1\t0\tkeep.txt\n1\t1\t0\tlane/LANE.json\n"
    (tmp_path / "files.tsv").write_text(rows, encoding="utf-8", newline="\n")

    def cut(file, mode="r", *args, **kw):
        fh = open(file, mode, *args, **kw)
        if "w" in mode:                               # the disk fills just after the file was emptied
            fh.close()
            raise OSError(28, "No space left on device")
        return fh
    monkeypatch.setattr(lane, "open", cut, raising=False)
    with pytest.raises(OSError):
        lane.drop_lane_rows(tmp_path, "lane")
    assert (tmp_path / "files.tsv").read_bytes() == rows.encode()
    assert [p.name for p in tmp_path.iterdir()] == ["files.tsv"]


def test_the_lane_rows_still_go(tmp_path):
    (tmp_path / "files.tsv").write_text("1\t1\t0\tkeep.txt\n1\t1\t0\tlane/LANE.json\n", encoding="utf-8", newline="\n")
    lane.drop_lane_rows(tmp_path, "lane")
    assert (tmp_path / "files.tsv").read_bytes() == b"1\t1\t0\tkeep.txt\n"
    assert [p.name for p in tmp_path.iterdir()] == ["files.tsv"]


class RewriteKeep:
    """A started `holder.py keep`, in the shape start_holder uses."""
    pid = 4242

    def __init__(self, codes):
        self.codes, self.returncode = list(codes), None

    def poll(self):
        if len(self.codes) > 1:
            self.returncode = self.codes.pop(0)
        else:
            self.returncode = self.codes[0]
        return self.returncode


@pytest.fixture
def holder(tmp_path, monkeypatch):
    """start_holder with no process started: Popen gives a Keep, and stop_tree only records what it was given."""
    (tmp_path / "index").mkdir()
    seen = types.SimpleNamespace(stopped=[], keep=None, lane=tmp_path)

    def popen(cmd, **kw):
        return seen.keep
    monkeypatch.setattr(lane.subprocess, "Popen", popen)
    monkeypatch.setattr(lane, "stop_tree", lambda proc: seen.stopped.append(proc) or [])
    return seen


def test_ctrl_c_just_after_the_holder_starts_still_stops_it(holder, monkeypatch):
    holder.keep = RewriteKeep([None])

    def interrupted():
        raise KeyboardInterrupt
    monkeypatch.setattr(lane, "time", types.SimpleNamespace(monotonic=interrupted, sleep=lambda s: None))
    with pytest.raises(KeyboardInterrupt):
        lane.start_holder("root", holder.lane, "model", 60)
    assert holder.stopped == [holder.keep], "the detached holder was left running, named nowhere"


def test_ctrl_c_while_the_holder_is_being_started_still_stops_it(holder, monkeypatch):
    holder.keep = RewriteKeep([None])

    def popen(cmd, **kw):
        signal.raise_signal(signal.SIGINT)            # the process is made, and its handle not yet given back
        for _ in range(100):                          # the interpreter has every chance to raise it here
            pass
        return holder.keep
    monkeypatch.setattr(lane.subprocess, "Popen", popen)
    with pytest.raises(KeyboardInterrupt):
        lane.start_holder("root", holder.lane, "model", 60)
    assert holder.stopped == [holder.keep], "the detached holder was left running, named nowhere"
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_a_note_left_by_a_holder_that_has_ended_is_not_success(holder):
    holder.keep = RewriteKeep([3])                           # keep failed at its start, and wrote the note on its way out
    lane.live_note(holder.lane).write_text(json.dumps({"pid": 1}), encoding="utf-8")
    proc, why = lane.start_holder("root", holder.lane, "model", 60)
    assert proc is None and "code 3" in why
    assert holder.stopped == [holder.keep]


def test_a_note_cut_short_is_not_success(holder, monkeypatch):
    holder.keep = RewriteKeep([None, None, 3])
    lane.live_note(holder.lane).write_text('{"pid": 1, "po', encoding="utf-8")
    monkeypatch.setattr(lane, "time", types.SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda s: None))
    proc, why = lane.start_holder("root", holder.lane, "model", 60)
    assert proc is None and "code 3" in why


def test_a_whole_note_from_a_running_holder_is_success(holder):
    holder.keep = RewriteKeep([None])
    lane.live_note(holder.lane).write_text(json.dumps({"pid": 1}), encoding="utf-8")
    assert lane.start_holder("root", holder.lane, "model", 60) == (holder.keep, None)
    assert holder.stopped == []


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    return root


def test_a_count_log_that_cannot_be_written_is_a_json_error(tree, monkeypatch, capsys):
    real = Path.write_text

    def write(self, *args, **kw):
        if self.name == "count.log":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kw)
    monkeypatch.setattr(Path, "write_text", write)
    code, out = run_rewrite(capsys, "open", tree, tree / "lane")
    assert code == lane.EXIT_FAILED and "count.log" in out["error"]
    assert not (tree / "lane" / "LANE.json").exists()


def test_an_index_log_that_cannot_be_opened_is_a_json_error(tree, tmp_path, monkeypatch, capsys):
    def held(file, *args, **kw):
        if Path(file).name == "index.log":
            raise PermissionError(13, "Permission denied", str(file))
        return open(file, *args, **kw)
    monkeypatch.setattr(lane, "open", held, raising=False)
    monkeypatch.setattr(lane, "missing", lambda model: ([], "model"))
    monkeypatch.setattr(lane, "mean_suffix", lambda model: None)
    code, out = run_rewrite(capsys, "open", tree, tmp_path / "lane")
    assert code == lane.EXIT_FAILED and "index.log" in out["error"]
    assert not (tmp_path / "lane" / "LANE.json").exists()


def test_nothing_is_read_again_between_committing_the_lane_and_reporting_it(tree, monkeypatch, capsys):
    real, calls = lane.load_snapshot, []

    def once(folder):
        calls.append(folder)
        if len(calls) > 1:                            # count-open locked or touched since the first read
            raise PermissionError(13, "Permission denied", str(folder))
        return real(folder)
    monkeypatch.setattr(lane, "load_snapshot", once)
    code, out = run_rewrite(capsys, "open", tree, tree / "lane")
    assert (code, out["state"], out["files_at_open"]) == (lane.EXIT_OK, "open", 1)
    assert len(calls) == 1


def test_changed_refuses_a_root_that_is_gone(tmp_path, capsys):
    root, home = made_lane(tmp_path)                  # the root was never made: unplugged, renamed or offline
    code, out = run_rewrite(capsys, "changed", home, "--no-refresh")
    assert code == lane.EXIT_FAILED and str(root) in out["error"]
    assert "deleted" not in out and "counts" not in out


def test_close_of_a_root_that_is_gone_still_closes_and_lists_nothing_as_deleted(tmp_path, capsys):
    root, home = made_lane(tmp_path)                  # close is what stops the holder, so it is not refused
    code, out = run_rewrite(capsys, "close", home)
    assert code == lane.EXIT_FAILED and str(root) in out["error"]
    assert (out["state"], out["counts"]) == ("closed", None)
    page = (home / "CLOSE.md").read_text(encoding="utf-8")
    assert "Not compared" in page and "a.txt" not in page and "## Deleted" not in page
    assert json.loads((home / "LANE.json").read_text(encoding="utf-8"))["state"] == "closed"


def unlistable(monkeypatch, name):
    """Every folder of this name refuses to be listed, as one another login owns or a share that went offline does."""
    real = os.scandir

    def scandir(path="."):
        if os.path.basename(os.path.normpath(path)) == name:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)
    monkeypatch.setattr(lane.count.os, "scandir", scandir)


def test_changed_refuses_when_a_folder_of_the_snapshot_cannot_be_listed(tmp_path, monkeypatch, capsys):
    root, home = made_lane(tmp_path, rows=("3\t1\t0\ta.txt", "3\t1\t0\tsub/b.txt"))
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "b.txt").write_text("two", encoding="utf-8")
    (root / "a.txt").write_text("one", encoding="utf-8")
    unlistable(monkeypatch, "sub")
    code, out = run_rewrite(capsys, "changed", home, "--no-refresh")
    assert code == lane.EXIT_FAILED and "cannot be read" in out["error"]
    assert "deleted" not in out and "counts" not in out
    code, out = run_rewrite(capsys, "close", home)
    assert code == lane.EXIT_FAILED and out["counts"] is None
    assert "b.txt" not in (home / "CLOSE.md").read_text(encoding="utf-8")


def test_changed_refuses_a_root_that_is_there_but_cannot_be_listed(tmp_path, monkeypatch, capsys):
    root, home = made_lane(tmp_path)                  # an unplugged drive can leave its mount folder behind
    root.mkdir()
    unlistable(monkeypatch, "root")
    code, out = run_rewrite(capsys, "changed", home, "--no-refresh")
    assert code == lane.EXIT_FAILED and str(root) in out["error"]
    assert "deleted" not in out


def test_a_folder_that_hides_no_file_of_the_snapshot_does_not_stop_the_lists(tmp_path, monkeypatch, capsys):
    root, home = made_lane(tmp_path)                  # unreadable at open too: the snapshot has nothing of it
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("one!", encoding="utf-8")
    unlistable(monkeypatch, "sub")
    code, out = run_rewrite(capsys, "changed", home, "--no-refresh")
    assert (code, out["changed"], out["deleted"]) == (lane.EXIT_OK, ["a.txt"], [])


def test_a_deleted_file_is_listed_when_the_folder_that_cannot_be_read_is_another_one(tmp_path, monkeypatch, capsys):
    root, home = made_lane(tmp_path)                  # a.txt is gone, and sub never held a file of the snapshot
    (root / "sub").mkdir(parents=True)
    unlistable(monkeypatch, "sub")
    code, out = run_rewrite(capsys, "changed", home, "--no-refresh")
    assert (code, out.get("deleted")) == (lane.EXIT_OK, ["a.txt"])


def test_a_root_that_is_there_still_lists_what_was_deleted(tmp_path, capsys):
    root, home = made_lane(tmp_path)
    root.mkdir()
    code, out = run_rewrite(capsys, "changed", home, "--no-refresh")
    assert (code, out["deleted"]) == (lane.EXIT_OK, ["a.txt"])


def test_a_findings_row_whose_quote_holds_a_lone_cr_is_one_row(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_bytes(b"a.txt\t1\tone\rtwo\r\nb.txt\t2\tq\r\n")
    assert [(r[0], r[1]) for r in lane.read_findings(f)] == [("a.txt", 1), ("b.txt", 2)]


def test_a_count_file_held_open_for_a_moment_does_not_end_the_open(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("only Windows refuses to replace a file another program holds")
    (tmp_path / "files.tsv").write_text("3\t1\t0\ta.txt\n3\t1\t0\tlane/x\n", encoding="utf-8")
    real, calls = os.replace, []

    def replace(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            raise PermissionError(13, "Access is denied")
        return real(src, dst)
    monkeypatch.setattr(lane.os, "replace", replace)
    lane.drop_lane_rows(tmp_path, "lane")
    assert "a.txt" in (tmp_path / "files.tsv").read_text(encoding="utf-8") and len(calls) == 2


def test_dot_and_empty_parts_of_a_path_are_dropped_and_dot_dot_is_kept(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_text("./src/a.py\t1\tq\nsrc//a.py\t1\tq\nsrc/a.py/\t1\tq\n.\\src\\a.py\t1\tq\n../a.py\t1\tq\n/src/a.py\t1\tq\n", encoding="utf-8")
    assert [r[0] for r in lane.read_findings(f)] == ["src/a.py"] * 4 + ["../a.py", "/src/a.py"]


def test_a_true_quote_under_a_dotted_path_is_confirmed(tmp_path, capsys):
    root, home = made_lane(tmp_path)
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "f.tsv").write_text("./src/a.py\t1\tx = 1\n../a.py\t1\tx = 1\n", encoding="utf-8")
    code, out = run_rewrite(capsys, "check", home, tmp_path / "f.tsv", "--out", tmp_path / "out.tsv")
    assert [(r["path"], r["verdict"]) for r in out["results"]] == [("src/a.py", "CONFIRMED"), ("../a.py", "NOT CONFIRMED")]
    assert out["results"][1]["note"].startswith("refused")


def test_compare_reads_the_path_the_same_way(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_text("./src/a.py\t1\tq\n", encoding="utf-8")
    assert list(lane.read_rows(f)) == [("src/a.py", 1)]


def test_a_lone_cr_does_not_end_a_line(tmp_path):
    (tmp_path / "log.txt").write_bytes(b"10%\r20%\r30%\r40%\r50%\r60%\rdone: 7 files\r\nnext\n")
    got, why = lane.disk_lines(tmp_path, "log.txt", [1])
    assert why is None and sorted(got) == [1, 2]
    assert got[1].endswith("done: 7 files") and got[2] == "next"
    out = lane.confirm_on_disk(tmp_path, "log.txt", 1, "done: 7 files")
    assert (out["confirmed"], out["on_that_exact_line"]) == (True, True)


def test_a_file_that_is_there_but_fails_to_read_is_not_called_missing(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    errors = [OSError(5, "Input/output error"), FileNotFoundError(2, "No such file or directory")]

    def failing(file, *args, **kw):
        raise errors.pop(0)
    monkeypatch.setattr(lane, "open", failing, raising=False)
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the file cannot be read: Input/output error")
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the file is not on disk")


def test_a_line_field_that_is_not_a_whole_number_names_its_row(tmp_path):
    f = tmp_path / "f.tsv"
    for field in ("12-14", "L12", "12.0"):
        f.write_text(f"a.py\t1\tq\na.py\t{field}\tq\n", encoding="utf-8")
        with pytest.raises(ValueError) as failure:
            lane.read_findings(f)
        assert "row 2" in str(failure.value) and repr(field) in str(failure.value)


def test_a_path_the_system_refuses_as_a_name_is_not_called_a_file_that_is_there(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    errors = [OSError(errno.ENAMETOOLONG, "File name too long"), OSError(errno.EINVAL, "Invalid argument"),
              IsADirectoryError(errno.EISDIR, "Is a directory")]

    def failing(file, *args, **kw):
        raise errors.pop(0)
    monkeypatch.setattr(lane, "open", failing, raising=False)
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the path cannot be read")
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the path cannot be read")
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the file is not on disk")


def test_compare_names_the_row_too(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_text("a.py\t1\tq\n\na.py\t12-14\tq\n", encoding="utf-8")
    with pytest.raises(ValueError) as failure:
        lane.read_rows(f)
    assert "row 3" in str(failure.value) and "'12-14'" in str(failure.value)


class ReusedId:
    """keep (10) started a child (20) that ends before it can be opened. Before that child, id 20 was a stranger's, and
    the stranger left its own child (30). Process 40 is a true child of 20. A handle here is the process id."""

    def __init__(self, now):
        second = 10_000_000
        self.born = {10: now - 9 * second, 30: now - 6 * second, 40: now - 2 * second}
        self.child_20_born = now - 3 * second
        self.rows, self.i, self.ended = [(20, 10), (30, 20), (40, 20)], 0, []

    def CreateToolhelp32Snapshot(self, *_):
        return 99

    def Process32FirstW(self, _, ref):
        self.i = 0
        return self.Process32NextW(_, ref)

    def Process32NextW(self, _, ref):
        if self.i == len(self.rows):
            return 0
        ref._obj.pid, ref._obj.parent = self.rows[self.i]
        self.i += 1
        return 1

    def OpenProcess(self, _access, _inherit, pid):
        if pid in self.born:
            return pid
        ctypes.set_last_error(87)
        return None

    def TerminateProcess(self, handle, _):
        self.ended.append(handle)

    def WaitForSingleObject(self, handle, _):
        return 0 if handle in self.ended else 258

    def CloseHandle(self, _):
        return 1


@pytest.mark.skipif(os.name != "nt", reason="the Windows way to end a process tree")
def test_a_strangers_child_older_than_the_ended_process_that_took_its_parents_id_is_not_ended(monkeypatch):
    class Record(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("pid", ctypes.c_ulong), ("parent", ctypes.c_ulong)]
    k = ReusedId(lane.file_time(time.time_ns()))
    monkeypatch.setattr(lane, "windows_kernel", lambda: (k, Record))
    monkeypatch.setattr(lane, "started_at", lambda kernel, handle: k.born[handle])
    monkeypatch.setattr(lane, "start_times", lambda: {10: k.born[10], 20: k.child_20_born, 30: k.born[30], 40: k.born[40]})
    left = lane.stop_tree_windows(types.SimpleNamespace(pid=10))
    assert 30 not in k.ended, "an unrelated process was ended"
    assert (sorted(set(k.ended)), left) == ([10, 40], [])


@pytest.mark.skipif(os.name != "nt", reason="the Windows way to end a process tree")
def test_without_the_start_time_the_true_children_of_an_ended_process_are_still_ended(monkeypatch):
    class Record(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("pid", ctypes.c_ulong), ("parent", ctypes.c_ulong)]
    k = ReusedId(lane.file_time(time.time_ns()))
    monkeypatch.setattr(lane, "windows_kernel", lambda: (k, Record))
    monkeypatch.setattr(lane, "started_at", lambda kernel, handle: k.born[handle])
    monkeypatch.setattr(lane, "start_times", lambda: {})
    assert lane.stop_tree_windows(types.SimpleNamespace(pid=10)) == [] and 40 in k.ended


class RowsBase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.root, self.lane, self.no_model = self.base / "root", self.base / "lane", self.base / "no model"
        self.root.mkdir()
        self.no_model.mkdir()
        (self.root / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
        self.note, self.page = self.lane / "index" / "LIVE.json", self.lane / "CLOSE.md"

    def open(self):
        code, out = run("open", self.root, self.lane, "--model", self.no_model)
        self.assertEqual(code, 0, out)

    def held(self, keeper, note):
        """An open lane that says a holder with this process id holds it, with this object in LIVE.json."""
        self.open()
        self.note.parent.mkdir(exist_ok=True)
        self.note.write_text(json.dumps(note), encoding="utf-8")
        info = json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))
        lane.write_lane(self.lane, info | {"held": True, "holder_pid": keeper})

    def state(self):
        return json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))["state"]

    def rows(self, name, data):
        p = self.base / name
        p.write_bytes(data)
        return p


class Compare(RowsBase):
    def test_a_lone_cr_in_a_quote_does_not_cut_the_row_in_two(self):
        a = self.rows("a.tsv", b"src/a.py\t3\tfirst half\rsecond half\n")
        b = self.rows("b.tsv", b"src/a.py\t3\tfirst half second half\n")
        code, out = run("compare", a, b)
        self.assertEqual(code, lane.EXIT_OK, out)
        self.assertTrue(out["agree_all"])

    def test_crlf_rows_still_read_as_before(self):
        a = self.rows("a.tsv", b"src/a.py\t3\twords here\r\nsrc/b.py\t4\tmore\r\n")
        b = self.rows("b.tsv", b"src/a.py\t3\twords here\nsrc/b.py\t4\tmore\n")
        code, out = run("compare", a, b)
        self.assertEqual(code, lane.EXIT_OK, out)
        self.assertEqual(out["counts"]["agree"], 2)

    def test_a_bad_row_is_named_with_its_file(self):
        good = self.rows("good.tsv", b"src/a.py\t3\tsome words\n")
        for row in ("src/a.py\t0\tsome words", "\t3\tsome words", "src/a.py\t3\t\"\"", "src/a.py\tthree\tsome words"):
            with self.subTest(row=row):
                bad = self.rows("bad.tsv", b"src/a.py\t3\tsome words\n" + row.encode() + b"\n")
                code, out = run("compare", good, bad)
                self.assertEqual(code, lane.EXIT_USAGE)
                self.assertIn(str(bad), out["error"])
                self.assertIn(repr(row), out["error"])
                self.assertNotIn(str(good), out["error"])


class Verdicts(RowsBase):
    def test_a_long_first_line_is_not_read_whole(self):
        self.open()
        (self.root / "VERIFY-REPORT.md").write_bytes(b"\n  \nPASS " + b"x" * 1_000_000)
        with patch.object(lane, "LINE_MAX", 4096):    # the real limit is too large to write a file for
            code, out = run("close", self.lane)
        self.assertEqual(code, 0, out)
        first = out["verdicts"][0]["first_line"]
        self.assertLessEqual(len(first), 4096)        # not the million characters of the line
        self.assertTrue(first.startswith("PASS xxx"))

    def test_the_first_line_with_words_is_still_the_verdict(self):
        (self.root / "VERIFY-REPORT.md").write_bytes(b"\xef\xbb\xbf\r\n \r\n  FAIL: two not confirmed  \r\nmore\r\n")
        (self.root / "sub").mkdir()
        (self.root / "sub" / "VERIFY-REPORT.md").write_text("PASS\nmore\n", encoding="utf-16")
        (self.root / "empty").mkdir()
        (self.root / "empty" / "VERIFY-REPORT.md").write_bytes(b"\n\n   \n")
        got = lane.verdicts(self.root, ["VERIFY-REPORT.md", "sub/VERIFY-REPORT.md", "empty/VERIFY-REPORT.md", "a.py"])
        self.assertEqual(got, [("VERIFY-REPORT.md", "FAIL: two not confirmed"), ("sub/VERIFY-REPORT.md", "PASS"),
                               ("empty/VERIFY-REPORT.md", "(empty)")])


class RowsClose(RowsBase):
    def test_the_lanes_own_holder_under_another_spelling_is_not_foreign(self):
        alias = str(self.base / "mapped drive" / "root")      # not there: resolve() cannot make it the root
        self.held(None, {"root": alias})
        self.note.unlink()                            # the holder has gone; only the test of whose it was is left
        real = lane.same_folder
        one = {os.path.normcase(alias), os.path.normcase(str(self.root.resolve()))}

        def same(a, b):
            return {os.path.normcase(str(a)), os.path.normcase(str(b))} == one or real(a, b)

        with patch.object(lane, "read_live", return_value={"root": alias}), patch.object(lane, "same_folder", same):
            code, out = run("close", self.lane)
        self.assertEqual(code, lane.EXIT_OK, out)
        self.assertEqual(self.state(), "closed")

    def test_a_holder_of_another_folder_is_still_foreign(self):
        self.held(None, {"root": str(self.base)})
        code, out = run("close", self.lane)
        self.assertEqual(code, lane.EXIT_STATE)
        self.assertIn("foreign holder", out["error"])
        self.assertEqual(self.state(), "open")

    def test_no_closing_page_while_the_holder_still_runs(self):
        proc = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.held(proc.pid, {"root": str(self.root), "pid": proc.pid})
        for page, before in ((self.page, None), (self.base / "mine.md", "the page of an earlier close\n")):
            with self.subTest(page=page.name):
                if before is not None:
                    page.write_text(before, encoding="utf-8")
                with patch.object(lane, "ask_holder", return_value=None), patch.object(lane, "STOP_WAIT", 0.2), \
                        patch.object(lane, "wait_for_keeper", return_value=False):
                    code, out = run("close", self.lane, "--page", page)
                self.assertEqual(code, lane.EXIT_FAILED)
                self.assertIn("lane remains open", out["error"])
                self.assertEqual(self.state(), "open")
                self.assertEqual(page.read_text(encoding="utf-8") if page.exists() else None, before)
                self.assertEqual([p.name for p in page.parent.iterdir() if p.name.startswith(page.name + ".")], [])

    def test_the_page_is_there_once_the_lane_is_closed(self):
        self.open()
        code, out = run("close", self.lane)
        self.assertEqual(code, 0, out)
        self.assertTrue(self.page.read_text(encoding="utf-8").startswith("# Lane closed"))
        self.assertEqual([p.name for p in self.lane.iterdir() if p.name.startswith("CLOSE.md.")], [])

    def test_a_page_that_is_a_folder_is_refused_before_the_holder_is_asked(self):
        self.held(None, {"root": str(self.root)})
        with patch.object(lane, "ask_holder", return_value=None) as ask:
            code, out = run("close", self.lane, "--page", self.base)
        self.assertEqual(code, lane.EXIT_FAILED)
        self.assertIn("closing page", out["error"])
        self.assertEqual(ask.call_count, 0)

    def test_a_name_utf8_cannot_hold_does_not_stop_the_close(self):
        self.open()
        name = "bad\udc80name.txt"                    # NTFS keeps an unpaired surrogate; Linux gives one for a stray byte
        try:
            (self.root / name).write_bytes(b"x")
        except (OSError, ValueError) as exc:
            self.skipTest(f"this disk does not take such a name: {exc}")
        code, out = run("close", self.lane)           # before the fix: UnicodeEncodeError, and an empty page
        self.assertEqual(code, 0, out)
        self.assertEqual(self.state(), "closed")
        self.assertIn("- bad\\udc80name.txt", self.page.read_text(encoding="utf-8"))
