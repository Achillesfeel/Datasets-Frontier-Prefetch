"""Tests for holder.py. Offline."""
import argparse
import atexit
import contextlib
import fnmatch
import http.client
import importlib.util
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import time as real_time
import tracemalloc
import types
import unittest
import urllib.request
from collections import Counter
from http.server import ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

import count
import holder

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


def load_holder(monkeypatch):
    # Stand-ins for the holder's sibling modules, so no model, card or index is needed. Removed again after the test.
    for name in ("count", "embed", "index", "meaning_packet", "reservation", "save"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    spec = importlib.util.spec_from_file_location("holder_h085", SCRIPTS / "holder.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_model_load_is_seen_by_watchdog(monkeypatch):
    holder = load_holder(monkeypatch)
    held = object.__new__(holder.Held)
    held.model, held.max_tokens = "model-dir", 128
    held.gpu_lock, held.gpu, held.device = threading.Lock(), None, None
    held.gpu_load_seconds, held.gpu_used, held.embedding = [], 0.0, None
    during_load, during_embed = [], []
    # A clock that moves on at every reading: the real one can give two equal readings, which would hide a start not renewed.
    ticks = iter(range(1, 10**6))
    monkeypatch.setattr(holder, "time", types.SimpleNamespace(monotonic=lambda: float(next(ticks)), perf_counter=time.perf_counter))

    class FakeGpu:
        device = "cpu"

        def __init__(self, model, **kw):
            # What the watchdog would read while the load is running (a negative base: already past the allowance).
            during_load.append((held.embedding, held.stalled(-1000.0, 0.0)))

        def embed(self, texts):
            during_embed.append(held.embedding)
            return [[0.0] for _ in texts]

    monkeypatch.setattr(holder.gpu, "Gpu", FakeGpu, raising=False)
    out = held.embed(["a", "b"])

    assert len(out) == 2 and held.gpu_load_seconds
    marker, (over, n) = during_load[0]
    assert marker is not None, "the load ran with self.embedding unset, so a stuck load is invisible to stalled()"
    assert over > 0 and n == 2
    assert during_embed[0] is not None and during_embed[0][1] == 2
    assert during_embed[0][0] > marker[0]           # the clock is started again for the embedding itself
    assert held.embedding is None                   # cleared when done
    assert held.stalled(-1000.0, 0.0) == (0, 0)


class FakeSaver:
    rows = []

    def __init__(self):
        self.removed = []

    def remove_files(self, rels):
        self.removed.extend(rels)

    def add_file(self, r):
        pass


def test_file_indexed_during_walk_is_not_dropped(tmp_path, monkeypatch):
    held = object.__new__(holder.Held)
    held.root, held.dir = tmp_path, tmp_path
    held.lock, held.refresh_lock = threading.RLock(), threading.Lock()
    held.files, held.where, held.small = {}, {}, {}
    held.refreshing, held.last_refresh, held.refreshed_at = False, None, None
    held.saver = FakeSaver()
    held._set_file({"p": "kept.py", "s": 1, "m": 1, "c": []})
    held._set_file({"p": "dead.py", "s": 1, "m": 1, "c": []})      # indexed before the walk, no longer on disk

    def walk(root, prune=None, skipped=None):
        # The walk has passed the folder; a /lines question now indexes a new file there (current -> _reindex).
        held._set_file({"p": "late.py", "s": 3, "m": 5, "c": []})
        return iter([("kept.py", 1, 1, False)])

    monkeypatch.setattr(holder.count, "walk", walk)
    out = held.refresh()

    assert "late.py" in held.files, "a file indexed during the walk was dropped as deleted"
    assert held.saver.removed == ["dead.py"]
    assert "dead.py" not in held.files
    assert out["deleted_files"] == 1


class UnreadFakeSaver:
    rows = []

    def remove_files(self, gone):
        pass

    def add_file(self, r):
        pass


def test_refresh_reports_unreadable_changed_file(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x = 2\n", encoding="utf-8")
    old = {"p": "a.py", "s": 1, "m": 1, "c": []}

    held = holder.Held.__new__(holder.Held)
    held.root = tmp_path
    held.lock = threading.RLock()
    held.refresh_lock = threading.Lock()
    held.refreshing = False
    held.last_refresh = held.refreshed_at = None
    held.files, held.where, held.small = {"a.py": old}, {}, {}
    held.saver = UnreadFakeSaver()

    def walk(root, **kw):
        yield "a.py", 6, 2, False

    def locked(self):
        raise PermissionError(13, "held open by another program")

    monkeypatch.setattr(holder.count, "walk", walk)
    monkeypatch.setattr(holder.mp, "CODE", {".py"})
    monkeypatch.setattr(holder.mp, "MAX_FILE_BYTES", 1_000_000)
    monkeypatch.setattr(Path, "read_bytes", locked)

    out = held.refresh()

    assert out["changed_files"] == 1
    assert out["new_chunks"] == 0
    assert held.files["a.py"] is old          # the index still holds the old record
    assert out.get("unreadable_files") == 1   # and the answer must say so


def test_wrong_case_skip_folder_is_respelled(tmp_path, monkeypatch):
    """An indexed Venv/tool.py asked for as venv/tool.py must be respelled, as any other wrong-case path is."""
    assert "venv" in holder.mp.folder_packet.packet.SKIP_FOLDERS
    (tmp_path / "Venv").mkdir()
    (tmp_path / "Venv" / "tool.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "Venv" / "other.py").write_text("y = 2\n", encoding="utf-8")
    # Stand in for a disk that ignores case (Windows), so the test means the same on every system.
    monkeypatch.setattr(holder.os.path, "samefile", lambda a, b: str(a).lower() == str(b).lower())
    held = holder.Held.__new__(holder.Held)
    held.root, held.lock = tmp_path, threading.RLock()
    held.files = {"Venv/tool.py": {"p": "Venv/tool.py", "s": 6, "m": 0, "c": []}}
    assert held.readable("Venv/tool.py")
    assert held.spelled("venv/tool.py") == "Venv/tool.py"
    assert held.spelled("VENV\\TOOL.PY") == "Venv/tool.py"
    # A file in the same folder that was never indexed stays refused and is not respelled.
    assert held.spelled("venv/other.py") == "venv/other.py"
    assert not held.readable("venv/other.py")


def test_nul_in_path_is_refused(tmp_path):
    root = tmp_path.resolve()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    held = holder.Held.__new__(holder.Held)            # no index, model or card: only the path checks are used
    held.root, held.files = root, {}
    bad = "a\x00.py"

    assert held.readable("a.py") is True               # an ordinary file is still read
    assert held.readable(bad) is False                 # raised ValueError before the fix
    assert held.spelled(bad) == bad
    out = held.confirm(bad, 1, "x = 1")
    assert out["confirmed"] is False and out["found"] is False
    assert held.may_remain(bad) is False               # no disk holds such a name, so a refresh may drop it


def test_wrong_case_gets_disk_spelling(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    try:
        os.link(tmp_path / "main.py", tmp_path / "Main.py")
    except OSError:
        pass                                  # a case-insensitive volume: the name already opens the file
    if not (tmp_path / "Main.py").exists():   # the link was refused for another reason: nothing here imitates the volume
        raise unittest.SkipTest("volume is case-sensitive and has no hard links")
    real = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p=".": [n for n in real(p) if n != "Main.py"])
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    held = holder.Held.__new__(holder.Held)
    held.root = tmp_path
    held.files = {"main.py": {"p": "main.py", "s": 6, "m": 0, "c": []}}
    assert held.spelled("Main.py") == "main.py"


class CountedList(list):
    walks = 0

    def __iter__(self):
        self.walks += 1
        return super().__iter__()


def test_rows_cached_when_not_kept(monkeypatch):
    # Few chunks (at most CANDIDATES) whose text is over CACHE_CHARS: the full result is not kept.
    monkeypatch.setattr(holder, "CACHE_CHARS", 10)
    h = object.__new__(holder.Held)
    h.lock = threading.RLock()
    h.small = {}
    h.terms = holder.mp.TermCounts(holder.TERM_CHARS)
    h.device = "cpu"
    h.files = {"a.py": {"p": "a.py", "s": 1, "m": 1, "c": [[1, 2, "h1"], [3, 4, "h2"]]}}
    h.hashes = CountedList(["h1", "h2"])
    h.texts = ["a.py\ndef alpha():\n    return 1", "a.py\ndef beta():\n    return 2"]
    h.row = {"h1": 0, "h2": 1}
    h.where = {"h1": [("a.py", 1, 2)], "h2": [("a.py", 3, 4)]}
    h.vec = np.array([[1.0, 0.0], [0.5, 0.5]], dtype=np.float32)
    h.embed = lambda texts: np.array([[1.0, 0.0]], dtype=np.float32)

    first = h.ranked("alpha return", 10000)
    assert first["searched"] == 2
    assert h.small.get(False) is None          # too large to keep, as the finding describes
    assert h.hashes.walks == 1

    second = h.ranked("alpha return", 10000)
    assert second == first
    # The list of permitted chunks is cached, so the second call does not walk every hash again.
    assert h.hashes.walks == 1

    h._set_file({"p": "a.py", "deleted": True})   # a change still drops the cache
    assert h.ranked("alpha return", 10000) == {"chunks": [], "searched": 0, "ran_on": "cpu"}


def fake_held(*args):
    return types.SimpleNamespace(
        lock=threading.RLock(), saver=types.SimpleNamespace(close=lambda: None), load_seconds=0.0, files={}, hashes=[],
        device="cpu", asked=0, status=lambda: {"live": True}, ram_mb=lambda: 0.0, stalled=lambda base, per: (0, 0),
        refresh=lambda wait=True: {})


def post(n, path):
    """Read to the end of the connection: the holder closes it only after its note() has returned."""
    with socket.create_connection(("127.0.0.1", n["port"]), timeout=10) as s:
        s.sendall(f"POST {path} HTTP/1.0\r\nX-Token: {n['token']}\r\nContent-Length: 0\r\n\r\n".encode())
        while s.recv(65536):
            pass


def test_two_holders_do_not_fight_over_the_notice(tmp_path, monkeypatch):
    monkeypatch.setattr(holder, "Held", fake_held)
    monkeypatch.setattr(holder.reservation, "Reservation", lambda i: types.SimpleNamespace(notes=[], release=lambda: None))
    racing, errors, real, live = [], [], holder.replace_file, tmp_path / "LIVE.json"

    def replace(tmp, dest):
        if racing:                                     # the second holder has written its tmp: the first one writes now
            post(racing.pop(), "/refresh")
        real(tmp, dest)
    monkeypatch.setattr(holder, "replace_file", replace)
    a = types.SimpleNamespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, every=0, ram_mb=3000,
                              port=0, gpu_idle=0, card_timeout=60, reserve=False)

    def run():
        try:
            holder.start(a)
        except Exception as exc:
            errors.append(repr(exc))

    def launch(old=None):
        t = threading.Thread(target=run, daemon=True)
        t.start()
        end = time.monotonic() + 20
        while time.monotonic() < end and not errors:
            try:
                n = json.loads(live.read_text(encoding="utf-8"))
                if n["token"] != old:
                    return t, n
            except (OSError, ValueError):
                pass
            time.sleep(0.01)
        raise AssertionError(f"the holder's notice was not published: {errors}")
    token = lambda: json.loads(live.read_text(encoding="utf-8"))["token"]
    left = tmp_path / "LIVE.json.deadbeef.tmp"         # left by a holder killed long ago
    left.write_text("{}")
    os.utime(left, (1, 1))
    t1, one = launch()
    try:
        racing.append(one)
        t2, two = launch(one["token"])
        post(one, "/refresh")
        assert token() == two["token"], "the older holder took the notice back from a live one"
        post(two, "/stop")
        t2.join(10)
        live.write_text(json.dumps(two), encoding="utf-8")    # as if the second had been killed
        post(one, "/refresh")
        assert token() == one["token"]
        assert not list(tmp_path.glob("*.tmp"))
    finally:
        post(one, "/stop")
        t1.join(10)


def test_the_notice_carries_the_lanes_word_and_is_written_only_under_the_shared_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(holder, "Held", fake_held)
    monkeypatch.setattr(holder.reservation, "Reservation", lambda i: types.SimpleNamespace(notes=[], release=lambda: None))
    live, errors = tmp_path / "LIVE.json", []
    a = types.SimpleNamespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, every=0, ram_mb=3000,
                              port=0, gpu_idle=0, card_timeout=60, reserve=False, opening="0123456789abcdef")

    def run():
        try:
            holder.start(a)
        except Exception as exc:
            errors.append(repr(exc))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    n, end = None, time.monotonic() + 20
    while n is None and time.monotonic() < end and not errors:
        try:
            n = json.loads(live.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.01)
    assert n, f"the holder's notice was not published: {errors}"
    try:
        assert n["opening"] == "0123456789abcdef"          # the word lane.py open gave it: close knows its own lane's holder by it
        with holder.bridge.live_lock(tmp_path) as mine:    # a close is looking at the notice just now
            assert mine is True
            live.write_bytes(b"what the close is looking at")
            post(n, "/refresh")                            # the holder would write its notice: it waits for the lock, then leaves it out
            assert live.read_bytes() == b"what the close is looking at"
        post(n, "/refresh")                                # the lock is free: the next write puts the notice back
        assert json.loads(live.read_text(encoding="utf-8"))["token"] == n["token"]
        with holder.bridge.live_lock(tmp_path) as mine:    # and its own removal waits the same way: a locked notice is left
            assert mine is True
            post(n, "/stop")
            t.join(20)
            assert live.exists(), "the holder removed its notice while another process held the lock on it"
    finally:
        if t.is_alive():
            post(n, "/stop")
            t.join(10)
    assert not errors, errors


def test_a_holder_that_cannot_lock_its_first_notice_does_not_start_and_one_it_cannot_read_is_left(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(holder, "Held", fake_held)
    monkeypatch.setattr(holder.reservation, "Reservation", lambda i: types.SimpleNamespace(notes=[], release=lambda: None))
    live, errors, real = tmp_path / "LIVE.json", [], holder.bridge.live_lock
    a = types.SimpleNamespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, every=0, ram_mb=3000,
                              port=0, gpu_idle=0, card_timeout=60, reserve=False, opening="0123456789abcdef")

    def run():
        try:
            holder.start(a)
        except BaseException as exc:
            errors.append(repr(exc))

    for name, answer in (("another process keeps the lock", False), ("the folder cannot hold a lock", None)):
        errors.clear()
        with real(tmp_path) as mine:                       # held here for the first case; the second is told there is none to take
            assert mine is True
            monkeypatch.setattr(holder.bridge, "live_lock", lambda index, wait=2.0: real(index, 0.2) if answer is False
                                else contextlib.nullcontext(None))
            t = threading.Thread(target=run, daemon=True)
            t.start()
            t.join(20)
        assert not t.is_alive(), f"{name}: the holder went on running with no notice anyone could find"
        assert errors == [repr(SystemExit(holder.CANNOT_START))], (name, errors)     # keep does not start it again: it would end the same
        assert "could not be locked" in capsys.readouterr().out, name
        assert not live.exists(), name
    monkeypatch.setattr(holder.bridge, "live_lock", real)
    errors.clear()
    t = threading.Thread(target=run, daemon=True)          # the lock is free: the same holder starts
    t.start()
    n, end = None, time.monotonic() + 20
    while n is None and time.monotonic() < end and not errors:
        try:
            n = json.loads(live.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.01)
    assert n, f"the holder's notice was not published: {errors}"
    live.write_bytes(b"not a notice this holder can read as its own")
    with socket.create_connection(("127.0.0.1", n["port"]), timeout=10) as s:     # stop it by its own port and token
        s.sendall(f"POST /stop HTTP/1.0\r\nX-Token: {n['token']}\r\nContent-Length: 0\r\n\r\n".encode())
        while s.recv(65536):
            pass
    t.join(20)
    assert not t.is_alive() and not errors, errors
    assert live.read_bytes() == b"not a notice this holder can read as its own"      # left: never removed on a token it has not seen


def test_keep_hands_the_lanes_word_to_every_start(tmp_path, monkeypatch):
    started = []

    def run(cmd, **kw):
        started.append(cmd)
        return types.SimpleNamespace(returncode=0 if len(started) > 1 else 1)     # the first worker dies; the second is stopped on purpose

    import subprocess as real_subprocess
    monkeypatch.setattr(real_subprocess, "run", run)
    monkeypatch.setattr(holder, "check_start", lambda child: None)
    monkeypatch.setattr(holder.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["holder.py", "keep", str(tmp_path), str(tmp_path / "index"), "--model", "m", "--opening", "0123456789abcdef"])
    holder.main()
    assert len(started) == 2, started
    for cmd in started:
        assert cmd[cmd.index("--opening") + 1] == "0123456789abcdef" and "start" in cmd


class FakeHeld:
    def __init__(self, *args):
        self.lock = threading.RLock()
        self.saver = types.SimpleNamespace(close=lambda: None)
        self.files, self.hashes, self.device = {}, [], "cpu"
        self.load_seconds, self.asked = 0.0, 0

    def ram_mb(self):
        return 0.0

    def status(self):
        return {"live": True}

    def stalled(self, base, per_text):
        return 0, 0

    def release_gpu(self, idle):
        return False


def post_batch(info, path, body):
    conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=30)
    try:
        conn.request("POST", path, body=body, headers={"X-Token": info["token"]})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def test_too_large_batch_gets_400(tmp_path, monkeypatch):
    monkeypatch.setattr(holder, "Held", FakeHeld)
    res = types.SimpleNamespace(notes=[], release=lambda: None)
    monkeypatch.setattr(holder, "reservation", types.SimpleNamespace(Reservation=lambda index: res))
    monkeypatch.setattr(holder.mp, "BATCH_BYTES", 1000)
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, every=0, ram_mb=3000,
                           port=0, gpu_idle=0, card_timeout=60, reserve=False)
    errors = []

    def run():
        try:
            holder.start(a)
        except BaseException as exc:          # shown below: without it the failure reads as a missing file
            errors.append(repr(exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    live = tmp_path / "LIVE.json"
    for _ in range(200):
        if live.exists() or errors:
            break
        time.sleep(0.05)
    assert live.exists(), f"the holder's notice was not published: {errors}"
    info = json.loads(live.read_text(encoding="utf-8"))
    try:
        try:
            status, reply = post_batch(info, "/chunks-many", b" " * 16_000_000)
        except OSError as exc:
            pytest.fail(f"the connection was reset before the 400 could be read: {exc!r}")
        assert status == 400
        assert "the batch is too large" in reply["error"]
    finally:
        post_batch(info, "/stop", b"")
        thread.join(10)


class Sock:
    """A stand-in for the accepted socket: it hands over one request and records every send."""

    def __init__(self, request):
        self.request, self.sends = request, []

    def makefile(self, *args, **kwargs):
        return io.BytesIO(self.request)

    def sendall(self, data):
        self.sends.append(bytes(data))

    def send(self, data):
        self.sendall(data)
        return len(data)

    def setsockopt(self, *args):
        pass


def test_reply_leaves_in_one_send(tmp_path, monkeypatch):
    server = SimpleNamespace(RequestHandlerClass=None, server_address=("127.0.0.1", 1),
                             serve_forever=lambda: None, server_close=lambda: None, shutdown=lambda: None)
    held = SimpleNamespace(load_seconds=0.0, files={}, hashes=[], device="cpu", asked=0, lock=threading.RLock(),
                           saver=SimpleNamespace(close=lambda: None), status=lambda: {"live": True},
                           ram_mb=lambda: 0.0, stalled=lambda base, per_text: (0, 0),
                           release_gpu=lambda idle: False)
    monkeypatch.setattr(holder, "listen", lambda port: server)
    monkeypatch.setattr(holder, "Held", lambda *args: held)
    monkeypatch.setattr(holder.reservation, "Reservation",
                        lambda index: SimpleNamespace(notes=[], release=lambda: None))
    holder.start(argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0,
                                    reserve=False, every=0, ram_mb=3000, gpu_idle=0, card_timeout=60))
    sock = Sock(b"POST /status HTTP/1.0\r\nContent-Length: 0\r\n\r\n")
    server.RequestHandlerClass(sock, ("127.0.0.1", 2), server)   # no token: answered 403 through _send
    reply = b"".join(sock.sends)
    assert reply.startswith(b"HTTP/1.0 403")
    assert reply.endswith(b'{"error": "wrong or missing token"}')
    assert len(sock.sends) == 1, f"headers and body left in {len(sock.sends)} sends"


class BusyLock:
    """A lock that a writer still holds at the first try, and has released by the second."""
    def __init__(self):
        self.calls, self.held = 0, False

    def acquire(self, blocking=True, timeout=-1):
        self.calls += 1
        self.held = self.calls > 1
        return self.held

    def release(self):
        self.held = False


def test_stop_waits_for_the_lock(tmp_path, monkeypatch):
    lock, closed_with = BusyLock(), []

    class Saver:
        def close(self):
            closed_with.append(lock.held)

    class FakeHeld:
        def __init__(self, *args):
            self.lock, self.saver = lock, Saver()
            self.files, self.hashes, self.load_seconds, self.device = {}, [], 0.0, "cpu"
        ram_mb = lambda self: 0.0
        status = lambda self: {}
        stalled = lambda self, base, per_text: (0, 0)
        release_gpu = lambda self, idle: False

    class FakeServer:
        server_address = ("127.0.0.1", 1)
        RequestHandlerClass = None
        serve_forever = lambda self: None
        server_close = lambda self: None

    class FakeReservation:
        def __init__(self, index):
            self.notes = []
        release = lambda self: None

    monkeypatch.setattr(holder, "listen", lambda port: FakeServer())
    monkeypatch.setattr(holder, "Held", FakeHeld)
    monkeypatch.setattr(holder.reservation, "Reservation", FakeReservation)
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0, reserve=False,
                           every=0, ram_mb=3000, gpu_idle=0, card_timeout=60)
    holder.start(a)
    assert closed_with == [True], "the saver was closed while a writer still held the lock"
    assert not (tmp_path / "LIVE.json").exists()


class Server:
    server_address = ("127.0.0.1", 1)
    RequestHandlerClass = None

    def serve_forever(self):
        return None                       # as after /stop: the server has shut down

    def server_close(self):
        pass


def load_holder_stop(monkeypatch):
    # Stand-ins for the sibling scripts, so no model, card or index is needed. Nothing is left in sys.modules.
    for name in ("count", "embed", "index", "meaning_packet", "reservation", "save"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["reservation"].Reservation = lambda index: types.SimpleNamespace(notes=[], release=lambda: None)
    spec = importlib.util.spec_from_file_location("holder_h102", SCRIPTS / "holder.py")
    h = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    return h


def test_stop_exits_cleanly_when_notice_is_locked(tmp_path, monkeypatch, capsys):
    h = load_holder_stop(monkeypatch)
    held = types.SimpleNamespace(
        files={}, hashes=[], load_seconds=0.0, device="cpu", lock=threading.RLock(),
        saver=types.SimpleNamespace(close=lambda: None), ram_mb=lambda: 0.0, status=lambda: {},
        stalled=lambda base, per_text: (0, 0), release_gpu=lambda idle: False)
    monkeypatch.setattr(h, "Held", lambda *args: held)
    monkeypatch.setattr(h, "listen", lambda port: Server())
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):   # Windows: another process has LIVE.json open without delete sharing
        if self.name == "LIVE.json":
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real_unlink(self, missing_ok=missing_ok)
    monkeypatch.setattr(Path, "unlink", unlink)
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0, reserve=False,
                           every=0, ram_mb=3000, gpu_idle=0, card_timeout=60)

    h.start(a)                            # must return normally (exit code 0), or keep starts the holder again

    out = capsys.readouterr().out
    assert (tmp_path / "LIVE.json").exists()
    assert "stopped: LIVE.json removed" not in out
    assert "LIVE.json could not be removed" in out


def load_holder_check(monkeypatch):
    # check_start needs none of the holder's helper modules before the model check, so stand-ins keep the test off the card.
    for name in ("count", "embed", "index", "meaning_packet", "reservation", "save"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("holder_h103", SCRIPTS / "holder.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_check_start_exits_with_cannot_start(tmp_path, monkeypatch, capsys):
    holder = load_holder_check(monkeypatch)
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model=str(tmp_path / "missing_dir"), count=None, port=0)
    with pytest.raises(SystemExit) as caught:
        holder.check_start(a)
    assert holder.CANNOT_START == 2
    assert caught.value.code == holder.CANNOT_START
    err = capsys.readouterr().err
    assert "keep: the holder cannot start:" in err
    assert "the model folder does not exist" in err


def test_no_retry_off_windows(tmp_path, monkeypatch):
    tmp, dest = str(tmp_path / "LIVE.json.tmp"), str(tmp_path / "LIVE.json")
    calls, sleeps = [], []

    def refuse(a, b):
        calls.append((a, b))
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(holder, "time", types.SimpleNamespace(sleep=sleeps.append))

    monkeypatch.setattr(holder, "os", types.SimpleNamespace(name="posix", replace=refuse))
    with pytest.raises(PermissionError):
        holder.replace_file(tmp, dest)
    assert len(calls) == 1, f"os.replace was tried {len(calls)} times on POSIX"
    assert sleeps == [], f"slept {len(sleeps)} times on POSIX before the error was raised"

    del calls[:], sleeps[:]
    monkeypatch.setattr(holder, "os", types.SimpleNamespace(name="nt", replace=refuse))
    with pytest.raises(PermissionError):
        holder.replace_file(tmp, dest)
    assert len(calls) == 20                                # Windows keeps its retries
    assert len(sleeps) == 19


def test_ask_answers_with_a_non_utf8_file_name(tmp_path):
    bad = b"caf\xe9.py".decode("utf-8", "surrogateescape")    # what os.fsdecode gives on Linux
    records = [{"p": bad, "s": 24, "m": 1, "c": [[1, 2, "h1"]]},
               {"p": "ok.py", "s": 23, "m": 1, "c": [[1, 2, "h2"]]}]
    (tmp_path / "files.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    held = holder.Held.__new__(holder.Held)                    # no model and no card
    held.dir, held.lock = tmp_path, threading.RLock()
    held.files, held.where, held.small = {}, {}, {}
    held.terms = holder.mp.TermCounts(holder.TERM_CHARS)
    held.hashes = ["h1", "h2"]
    held.texts = [f"{bad}\ndef bad():\n    return 1", "ok.py\ndef ok():\n    return 2"]
    held.vec = np.eye(2, 4, dtype=np.float32)
    held.embed = lambda texts: np.ones((len(texts), 4), dtype=np.float32)
    held._load_files()

    out = held.ask("what does bad return", 24000)              # raised UnicodeEncodeError

    assert out["chunks_shown"] == 2
    assert "### caf\\udce9.py lines 1-2\n" in out["packet"]
    assert "def bad():" in out["packet"]
    assert "### ok.py lines 1-2\n" in out["packet"]
    out["packet"].encode("utf-8")
    assert set(held.files) == {bad, "ok.py"}                   # the file stays indexed under its real name


class PosixRoot(PurePosixPath):
    disk = None

    def real(self):
        return self.disk / str(self.relative_to("/project")).replace(":", "%3A").replace("\\", "%5C")

    def resolve(self):
        return self

    def stat(self):
        return self.real().stat()

    def read_bytes(self):
        return self.real().read_bytes()


def test_indexed_posix_names_are_readable(tmp_path, monkeypatch):
    windows = os.name == "nt"
    monkeypatch.setattr(PosixRoot, "disk", tmp_path)
    held = object.__new__(holder.Held)
    held.root = PosixRoot("/project") if windows else tmp_path
    held.files, held.texts, held.row = {}, [], {}
    colon, back, slash, unindexed = "src/run-12:22.py", "src/a\\b.py", "src/a/b.py", "src/new:stream.py"
    line = {rel: f"value = 'content number {n}'" for n, rel in enumerate((colon, back, slash, unindexed))}
    for rel, text in line.items():
        p = held.root / rel
        real = p.real() if windows else p
        real.parent.mkdir(parents=True, exist_ok=True)
        real.write_bytes(("import os\n" + text + "\n").encode())
        if rel != unindexed:
            chunks = holder.indexer.file_chunks(holder.mp.code_packet.decode(p.read_bytes())[0])
            for _, _, body, h in chunks:
                held.row[h] = len(held.texts)
                held.texts.append(f"{rel}\n{body}")
            st = p.stat()
            held.files[rel] = {"p": rel, "s": st.st_size, "m": st.st_mtime_ns, "c": [[c[0], c[1], c[3]] for c in chunks]}
    if not windows:
        skip = holder.mp.folder_packet.packet.SKIP_FOLDERS
        assert set(line) <= {row[0] for row in holder.count.walk(str(tmp_path), prune=skip, skipped=Counter())}
    fake_os = types.ModuleType("os")                 # only holder sees it: pathlib keeps the real one
    fake_os.__dict__.update(os.__dict__)
    fake_os.name = "posix"
    monkeypatch.setattr(holder, "os", fake_os)
    for asked, rel in ((colon, colon), (back, back), (slash, slash), ("src\\a/b.py", slash)):
        for out in (held.lines(asked, 2, 2), held.fresh_lines(asked, 2, 2)):
            assert out == {"found": True, "path": rel, "note": "unchanged since it was indexed", "lines": [[2, line[rel]]]}
        assert held.confirm(asked, 2, line[rel])["on_that_exact_line"]
        assert held.may_remain(rel)
    assert not held.readable(unindexed)
    fake_os.name = "nt"
    assert not held.readable(colon) and not held.readable(back)


def test_symlink_loop_is_refused(tmp_path, monkeypatch):
    held = holder.Held.__new__(holder.Held)                # no index, no model: only what readable() uses
    held.root, held.files = tmp_path, {}
    real = Path.resolve

    def resolve(self, strict=False):
        if self.name == "loop.py":
            raise RuntimeError(f"Symlink loop from {str(self)!r}")
        return real(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    assert held.readable("loop.py") is False
    assert held.may_remain("loop.py") is False             # not on disk here, so known to be missing
    assert held.current("loop.py") == (False, "not an indexed text file, and not one the holder may read")
    out = held.confirm("loop.py", 1, "x")
    assert out["confirmed"] is False and out["found"] is False


def test_spelled_takes_case_from_listing(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    if not (tmp_path / "SRC" / "Main.py").exists():
        pytest.skip("needs a case-insensitive volume, as macOS and Windows have")
    # macOS: resolve() follows symlinks only and keeps the case that was typed.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    held = holder.Held.__new__(holder.Held)
    held.root = tmp_path
    held.files = {"src/main.py": {"p": "src/main.py", "s": 6, "m": 0, "c": []}}
    assert held.readable("SRC/Main.py")
    # Before the fix this is 'SRC/Main.py', which misses the index and gets a second record.
    assert held.spelled("SRC/Main.py") == "src/main.py"
    assert held.spelled("SRC/Main.py") in held.files
    assert held.spelled("src/main.py") == "src/main.py"


def test_backslash_name_copies(tmp_path):
    # A POSIX count index keys a file named notes\old.txt by that exact name. On Windows the same string
    # opens notes/old.txt, so the stat succeeds here too and only the lookup key is under test.
    name = "notes\\old.txt"
    f = tmp_path / name
    f.parent.mkdir(exist_ok=True)
    f.write_text("same", encoding="utf-8")
    (tmp_path / "b.txt").write_text("same", encoding="utf-8")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "c.txt").write_text("same", encoding="utf-8")
    held = holder.Held.__new__(holder.Held)
    held.root = tmp_path
    held.copy_stamps = {}
    for rel in (name, "b.txt", "d/c.txt"):
        st = (tmp_path / rel).stat()
        held.copy_stamps[rel] = (st.st_size, st.st_mtime_ns)
    group = [name, "b.txt", "d/c.txt"]
    held.copies = {rel: group for rel in group}

    out = held.copies_of(name)
    assert out["path"] == name
    assert out["identical_files"] == 2
    assert sorted(out["shown"]) == ["b.txt", "d/c.txt"]

    # a path typed with Windows separators is still translated when it is not a name in the count
    out = held.copies_of("d\\c.txt")
    assert out["path"] == "d/c.txt"
    assert out["identical_files"] == 2


def test_refresh_age_counts_time_asleep(tmp_path, monkeypatch):
    # Simulates macOS/Linux sleep: the monotonic clock stands still while the wall clock moves on.
    clock = {"mono": 1000.0, "wall": 1_700_000_000.0}
    fake = types.SimpleNamespace(monotonic=lambda: clock["mono"], time=lambda: clock["wall"],
                                 perf_counter=real_time.perf_counter, strftime=real_time.strftime,
                                 sleep=lambda s: None)
    monkeypatch.setattr(holder, "time", fake)
    monkeypatch.setattr(holder.count, "walk", lambda *a, **k: iter(()))

    h = holder.Held.__new__(holder.Held)
    h.root = tmp_path
    h.lock, h.refresh_lock = threading.RLock(), threading.Lock()
    h.saver = types.SimpleNamespace(remove_files=lambda gone: None)
    h.files, h.where, h.small = {}, {}, {}
    h.hashes, h.texts = [], []
    h.vec = np.empty((0, 4), dtype=np.float32)
    h.asked, h.refreshing, h.last_refresh, h.refreshed_at = 0, False, None, None
    h.device, h.gpu = "cpu", None
    h.gpu_load_seconds, h.gpu_releases, h.gpu_used = [], 0, clock["mono"]
    h.keeper_error = h.card_keeper_error = None

    out = h.refresh()
    assert out["changed_files"] == 0

    # One minute awake, then eight hours asleep: only the wall clock sees the eight hours.
    clock["mono"] += 60
    clock["wall"] += 60 + 8 * 3600
    assert h.status()["last_refresh_age_seconds"] == 60 + 8 * 3600


class Saver:
    closed = False
    def close(self):
        Saver.closed = True


class Held:
    def __init__(self, *a):
        self.saver, self.lock = Saver(), threading.RLock()
        self.files, self.hashes, self.device, self.load_seconds = {}, [], "cpu", 0.0
    def ram_mb(self): return 1.0
    def status(self): return {"live": True}
    def stalled(self, base, per_text): return 0, 0
    def release_gpu(self, idle): return False


class Res:
    released = False
    def __init__(self, index): self.notes = []
    def release(self): Res.released = True


def test_sigterm_runs_clean_up(tmp_path, monkeypatch):
    handlers, kills, seen = {}, [], []

    class Server(ThreadingHTTPServer):
        def service_actions(self):                # the moment a POSIX `kill <pid>` arrives while the holder serves
            if seen:
                return
            seen.append((tmp_path / "LIVE.json").exists())
            h = handlers.get(signal.SIGTERM)
            assert callable(h), "no SIGTERM handler: the holder would die without closing the saver or removing LIVE.json"
            h(signal.SIGTERM, None)

    monkeypatch.setattr(signal, "signal", lambda s, h: handlers.__setitem__(s, h))
    monkeypatch.setattr(signal, "getsignal", lambda s: signal.SIG_DFL)
    monkeypatch.setattr(os, "kill", lambda pid, s: kills.append((pid, s)))
    monkeypatch.setattr(holder, "listen", lambda port: Server(("127.0.0.1", 0), None))
    monkeypatch.setattr(holder, "Held", Held)
    monkeypatch.setattr(holder.reservation, "Reservation", Res)
    holder.start(argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0, reserve=False,
                                    every=0, ram_mb=3000, gpu_idle=0, card_timeout=60))
    assert seen == [True]
    assert not (tmp_path / "LIVE.json").exists()
    assert Saver.closed and Res.released
    assert handlers[signal.SIGTERM] == signal.SIG_DFL and kills == [(os.getpid(), signal.SIGTERM)]


class ReadableTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "root"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (self.root / ".env").write_text("TOKEN=x\n", encoding="utf-8")
        (self.root / "credentials").mkdir()
        (self.root / "credentials" / "notes.md").write_text("x\n", encoding="utf-8")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "lib.js").write_text("x\n", encoding="utf-8")
        (base / "outside.py").write_text("secret = 1\n", encoding="utf-8")
        self.held = holder.Held.__new__(holder.Held)
        self.held.root, self.held.files = self.root, {}
        self.reads = []
        self.held._reindex = lambda rels, *unread: self.reads.extend(rels) or 0

    def tearDown(self):
        self.tmp.cleanup()

    def test_refuses_paths_outside_the_root_and_secrets_without_reading(self):
        for rel in ("../outside.py", "src/../../outside.py", str(Path(self.tmp.name) / "outside.py").replace("\\", "/"),
                    "C:/Windows/win.ini", ".env", "credentials/notes.md", "node_modules/lib.js", "", "src//app.py",
                    r"credentials\notes.md", r"node_modules\lib.js", "Credentials/notes.md", "Node_Modules/lib.js",
                    r"\\host\share\x.py", "//host/share/x.py"):
            ok, note = self.held.current(rel)
            self.assertFalse(ok, rel)
            self.assertIn("may read", note, rel)
        self.assertEqual(self.reads, [])

    def test_a_new_code_file_inside_the_root_is_read(self):
        ok, _ = self.held.current("src/app.py")
        self.assertTrue(ok)
        self.assertEqual(self.reads, ["src/app.py"])

    def test_quote_is_nonempty_and_matches_the_whole_number(self):
        (self.root / "src/app.py").write_text("LIMIT = 300\n", encoding="utf-8")
        for q in ["LIMIT = 30", "", "   "]:
            self.assertFalse(self.held.confirm("src/app.py",1,q)["confirmed"])
        self.assertTrue(self.held.confirm("src/app.py",1,"LIMIT = 300")["on_that_exact_line"])


class CardTests(unittest.TestCase):
    def test_a_stalled_embedding_is_seen_and_a_normal_one_is_not(self):
        import time
        h = holder.Held.__new__(holder.Held)
        h.embedding = None
        self.assertEqual(h.stalled(60, 0.05), (0, 0))
        h.embedding = (time.monotonic() - 5, 100)          # 5 s for 100 texts: inside 60 + 5 s
        self.assertEqual(h.stalled(60, 0.05), (0, 0))
        h.embedding = (time.monotonic() - 100, 100)        # 100 s: 35 s past the allowance
        over, n = h.stalled(60, 0.05)
        self.assertGreater(over, 30)
        self.assertEqual(n, 100)

    def test_release_never_waits_behind_a_running_embedding(self):
        import threading
        h = holder.Held.__new__(holder.Held)
        h.gpu_lock, h.gpu, h.gpu_used, h.gpu_releases = threading.Lock(), object(), 0, 0
        got = []
        # On its own thread: a release that waits for the lock then fails here instead of hanging the run.
        worker = threading.Thread(target=lambda: got.append(h.release_gpu(1)), daemon=True)
        h.gpu_lock.acquire()                                # a stuck embedding holds the card
        try:
            worker.start()
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive(), "release_gpu waited for the lock an embedding holds")
        finally:
            h.gpu_lock.release()
            worker.join(timeout=2)
        self.assertEqual(got, [False])
        self.assertTrue(h.release_gpu(1))                   # idle and free: released
        self.assertIsNone(h.gpu)


class RefreshFakeSaver:
    def __init__(self):
        self.rows, self.added, self.records = [], [], []

    def add(self, hashes, vec, texts):
        self.added.extend(hashes)
        self.rows.extend(hashes)

    def add_file(self, r):
        self.records.append(r)

    def _write(self, n):
        self.rows = []

    def remove_files(self, gone):
        pass

    def close(self):
        pass


def bare(root):
    h = holder.Held.__new__(holder.Held)
    h.root = Path(root)
    h.files, h.where, h.small = {}, {}, {}
    h.lock = threading.RLock()
    h.refreshing, h.last_refresh, h.refreshed_at = False, None, None
    h.refresh_lock = threading.Lock()
    h.keeper_error = h.card_keeper_error = None
    h.saver = RefreshFakeSaver()
    h.hashes, h.texts, h.row = [], [], {}
    h.vec = np.empty((0, 4), dtype=np.float32)
    return h


def write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


class Tree(unittest.TestCase):
    """A root with one source file, and folders a refresh drops."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write(self.root / "src" / "app.py", "print('hi')\n")
        for i in range(5):
            write(self.root / "node_modules" / f"pkg{i}" / "lib.js", "x = 1\n")
        write(self.root / ".git" / "objects" / "ab" / "cd.py", "x\n")

    def tearDown(self):
        self.tmp.cleanup()


class PruneTests(Tree):
    """A refresh does not descend into folders it would drop anyway."""

    def test_refresh_never_scans_skipped_folders(self):
        h = bare(self.root)
        reads = []
        h._reindex = lambda rels, *unread: reads.extend(rels) or 0
        scanned, real = [], os.scandir

        def spy(path):
            scanned.append(str(path).replace("\\", "/"))
            return real(path)
        with mock.patch("os.scandir", spy):
            out = h.refresh()
        self.assertEqual(reads, ["src/app.py"])
        self.assertEqual(out["changed_files"], 1)
        self.assertFalse([p for p in scanned if "node_modules" in p or ".git" in p], scanned)


class CountWalkTests(Tree):
    """count.walk needs neither numpy nor the holder, so this runs on every machine."""

    def test_count_walk_still_walks_everything_without_a_prune_set(self):
        full = {r for r, *_ in count.walk(str(self.root))}
        self.assertIn("node_modules/pkg0/lib.js", full)              # lane.walk's contract: any kind, every folder
        pruned = {r for r, *_ in count.walk(str(self.root), prune={"node_modules", ".git"})}
        self.assertEqual(pruned, {"src/app.py"})


class ConcurrentRefreshTests(unittest.TestCase):
    """A /refresh that meets a running refresh waits for it, then folds in what changed since."""

    def setUp(self):
        self.h = bare(tempfile.gettempdir())
        self.reads = []
        self.h._reindex = lambda rels, *unread: self.reads.extend(rels) or 0
        self.entered, self.go, self.calls = threading.Event(), threading.Event(), [0]

        def walk(root, **kw):
            self.calls[0] += 1
            if self.calls[0] == 1:                       # the keeper's refresh, started before the edit
                self.entered.set()
                self.go.wait(5)
                return [("a.py", 1, 1, False)]
            return [("a.py", 1, 1, False), ("b.py", 2, 2, False)]   # b.py was written while it ran
        self.patch = mock.patch.object(holder.count, "walk", walk)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.go.set()

    def test_a_caller_waits_for_the_running_refresh_then_runs_its_own(self):
        first = threading.Thread(target=self.h.refresh)
        first.start()
        self.assertTrue(self.entered.wait(5))
        got = {}
        second = threading.Thread(target=lambda: got.update(self.h.refresh()))
        second.start()
        time.sleep(0.3)
        self.go.set()
        first.join(5)
        second.join(5)
        self.assertNotIn("already_refreshing", got)
        self.assertIn("changed_files", got)
        self.assertIn("b.py", self.reads)
        self.assertEqual(self.calls[0], 2)

    def test_the_wait_is_bounded(self):
        first = threading.Thread(target=self.h.refresh)
        first.start()
        self.assertTrue(self.entered.wait(5))
        with mock.patch.object(holder, "REFRESH_WAIT", 0.2):
            t = time.monotonic()
            out = self.h.refresh()
        self.assertEqual(out, {"already_refreshing": True})
        self.assertLess(time.monotonic() - t, 3)
        self.go.set()
        first.join(5)

    def test_the_keeper_does_not_wait(self):
        first = threading.Thread(target=self.h.refresh)
        first.start()
        self.assertTrue(self.entered.wait(5))
        t = time.monotonic()
        self.assertEqual(self.h.refresh(wait=False), {"already_refreshing": True})
        self.assertLess(time.monotonic() - t, 1)
        self.go.set()
        first.join(5)


class ReindexRaceTests(unittest.TestCase):
    """Two re-indexes of one file at once add each new chunk once."""

    def test_a_reindex_that_finishes_during_another_ones_embed_adds_no_duplicate(self):
        with tempfile.TemporaryDirectory() as folder:
            write(Path(folder) / "a.py", "def a():\n    return 1\n")
            h = bare(folder)
            calls = [0]

            def embed(texts):
                calls[0] += 1
                if calls[0] == 1:                        # the other caller embeds and stores while this one waits
                    h._reindex(["a.py"])
                return np.ones((len(texts), 4), dtype=np.float32)
            h.embed = embed
            h._reindex(["a.py"])
            self.assertTrue(h.hashes)
            self.assertEqual(len(h.hashes), len(set(h.hashes)))
            self.assertEqual(len(h.saver.added), len(set(h.saver.added)))
            self.assertEqual(h.vec.shape[0], len(h.hashes))
            self.assertEqual([h.row[x] for x in h.hashes], list(range(len(h.hashes))))


class KeeperTests(unittest.TestCase):
    """A failing tick does not end the keeper or the card keeper, and status shows the last error and its age."""

    def test_keepers_survive_a_failing_tick(self):
        with tempfile.TemporaryDirectory() as folder:
            index = Path(folder) / "index"
            index.mkdir()
            h = bare(folder)
            h.asked, h.device, h.gpu, h.gpu_used, h.load_seconds = 0, "cpu", None, time.monotonic(), 0.0
            h.gpu_load_seconds, h.gpu_releases, h.embedding = [], 0, None
            refreshes, releases = [0], [0]

            def refresh(wait=True):
                refreshes[0] += 1
                if refreshes[0] == 1:
                    raise RuntimeError("the card was reset")
                h.last_refresh, h.refreshed_at, h.refreshed_wall = time.strftime("%Y-%m-%d %H:%M:%S"), time.monotonic(), time.time()
                return {"changed_files": 0, "deleted_files": 0, "new_chunks": 0, "seconds": 0}

            def release_gpu(idle):
                releases[0] += 1
                if releases[0] == 1:
                    raise OSError("the disk is full")
                return False
            h.refresh, h.release_gpu = refresh, release_gpu
            a = SimpleNamespace(root=folder, index=str(index), model=folder, count=None, every=0.2, ram_mb=3000, port=0,
                                gpu_idle=0.1, card_timeout=60, reserve=False)
            with mock.patch.object(holder, "Held", lambda *x, **k: h):
                server = threading.Thread(target=holder.start, args=(a,), daemon=True)
                server.start()
                end = time.monotonic() + 10
                while (refreshes[0] < 3 or releases[0] < 3) and time.monotonic() < end:
                    time.sleep(0.05)
                self.assertGreaterEqual(refreshes[0], 3, "the keeper died on its first error")
                self.assertGreaterEqual(releases[0], 3, "the card keeper died on its first error")
                status = h.status()
                self.assertIn("the card was reset", status["keeper_error"])
                self.assertIn("the disk is full", status["card_keeper_error"])
                self.assertIsNotNone(status["last_refresh_age_seconds"])
                live = json.loads((index / "LIVE.json").read_text(encoding="utf-8"))
                req = urllib.request.Request(f"http://127.0.0.1:{live['port']}/stop", data=b"{}", method="POST",
                                             headers={"X-Token": live["token"]})
                urllib.request.urlopen(req, timeout=5).read()
                server.join(10)
                self.assertFalse(server.is_alive())

    def test_status_shows_no_age_before_the_first_refresh(self):
        h = bare(tempfile.gettempdir())
        h.asked, h.device, h.gpu, h.gpu_used, h.gpu_load_seconds, h.gpu_releases = 0, None, None, time.monotonic(), [], 0
        s = h.status()
        self.assertIsNone(s["last_refresh_age_seconds"])
        self.assertIsNone(s["keeper_error"])


@unittest.skipIf(os.name != "nt", "a reader blocks a replace only on Windows")
class ReplaceTests(unittest.TestCase):
    def test_live_json_is_replaced_once_a_brief_reader_lets_go(self):
        with tempfile.TemporaryDirectory() as folder:
            dest, tmp = Path(folder) / "LIVE.json", Path(folder) / "LIVE.json.tmp"
            dest.write_text("old", encoding="utf-8")
            tmp.write_text("new", encoding="utf-8")
            fh = open(dest, encoding="utf-8")
            threading.Timer(0.2, fh.close).start()
            holder.replace_file(tmp, dest)
            self.assertEqual(dest.read_text(encoding="utf-8"), "new")


class LivePacketFillTests(unittest.TestCase):
    """ranked counted the lines overlapping chunks share, stopped early, and left render short of chunks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "proj"
        self.source = {f"m{f}.py": [f"average_{f}_{i} = rows[{i}]" + " + 1" * (i * f % 7) for i in range(1, 301)] for f in range(8)}
        for rel, lines in self.source.items():
            write(self.root / rel, "\n".join(lines) + "\n")
        write(self.base / "LIVE.json", json.dumps({"root": str(self.root), "card": "fake"}))
        write(self.base / "q.md", "average rows")
        self.h = bare(self.root)
        self.h.device, self.h.terms = "fake", holder.mp.TermCounts(holder.TERM_CHARS)
        self.h.embed = lambda texts: np.ones((len(texts), 4), dtype=np.float32)   # ties: neighbours rank together
        self.h.refresh()

    def packet(self, limit, wide=0):
        """The packets of --live-index: the real client and the real ranked, with only the HTTP call left out."""
        def ask(index, path, payload):
            out = {"/refresh": lambda: {"changed_files": 0},
                   "/chunks": lambda: self.h.ranked(payload["report"], payload["max_bytes"], payload["code_first"])}[path]()
            return json.loads(json.dumps(out))
        out = self.base / "out"
        with mock.patch.object(holder.mp, "ask_holder", ask), mock.patch.object(count, "bind_root", return_value=self.root):
            row = holder.mp.build_live(self.root, self.base, [self.base / "q.md"], out, limit, wide)[0]
        self.assertTrue(row["ok"], row)
        return [p.read_text(encoding="utf-8") for p in [out / "q.md"] + ([out / "wide" / "q.md"] if wide else [])]

    def check(self, text, limit):
        shown, rel = [], None
        for line in text.split("## Code chosen", 1)[1].split("\n")[1:]:
            if line.startswith("### "):
                rel = line[4:].split(" lines ")[0]
            elif line:
                shown.append((rel, int(line[:5])))
                self.assertEqual(line[7:], self.source[rel][shown[-1][1] - 1])
        self.assertEqual(len(shown), len(set(shown)), "a source line is shown twice")
        chunk = max(len(t.encode("utf-8")) + 8 * 40 + 40 for t in self.h.texts)      # the largest, numbered and headed
        size = len(text.encode("utf-8"))
        self.assertLessEqual(size, limit)
        self.assertGreater(size, limit - chunk, f"{size} of {limit} bytes used; the largest chunk is {chunk}")

    def test_a_live_packet_is_filled_to_within_one_chunk_of_the_limit(self):
        for candidates in (holder.CANDIDATES, 70):              # every chunk ranked, and the table of a larger corpus
            for limit in (8_000, 24_000, 60_000):
                with self.subTest(limit=limit, candidates=candidates), mock.patch.object(holder, "CANDIDATES", candidates):
                    self.h.small = {}
                    self.check(self.packet(limit)[0], limit)

    def test_narrow_and_wide_live_packets_are_both_filled(self):
        for text, limit in zip(self.packet(8_000, 24_000), (8_000, 24_000)):
            with self.subTest(limit=limit):
                self.check(text, limit)

    def test_ranked_still_sends_whole_chunks(self):
        """A chunk render passes over is not shown, so its neighbour must still carry the lines they share."""
        spans = {(rel, a, b) for rel, r in self.h.files.items() for a, b, _ in r["c"]}
        self.assertEqual({tuple(c[:3]) for c in self.h.ranked("average rows", 24_000)["chunks"]} - spans, set())


class MeasuredLock:
    """An RLock that notes the most memory newly allocated while it was held (numpy reports its arrays to tracemalloc)."""

    def __init__(self):
        self.lock, self.depth, self.most = threading.RLock(), 0, 0

    def __enter__(self):
        self.lock.acquire()
        self.depth += 1
        if self.depth == 1:
            tracemalloc.reset_peak()
            self.start = tracemalloc.get_traced_memory()[0]

    def __exit__(self, *exc):
        if self.depth == 1:
            self.most = max(self.most, tracemalloc.get_traced_memory()[1] - self.start)
        self.depth -= 1
        self.lock.release()


class SmallReindexCostTests(unittest.TestCase):
    """A re-index of one file copied every vector while it held the lock, and left one more shard."""
    DIM = 64

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.index = Path(self.tmp.name) / "proj", Path(self.tmp.name) / "index"
        write(self.root / "a.py", "start = 0\n")

    def embed(self, texts):
        out = np.stack([np.random.default_rng(list(t.encode("utf-8"))).random(self.DIM, dtype=np.float32) for t in texts])
        return (out / np.linalg.norm(out, axis=1, keepdims=True)).astype(np.float16)

    def held(self):
        """A real Held on a real index folder; only the embedder is faked."""
        with mock.patch.object(holder.Held, "embed", lambda _, texts: self.embed(texts)):
            h = holder.Held(self.root, self.index, "model")
        atexit.unregister(h.saver.close)
        h.embed, h.device = self.embed, "fake"
        return h

    def start(self, rows):
        s = holder.save.Saver(self.index, "model", 256)
        atexit.unregister(s.close)
        count.bind_root(self.root, self.index)
        vec = np.random.default_rng(1).random((rows, self.DIM), dtype=np.float32)
        s.add([f"old{i}" for i in range(rows)], vec, [f"old.py\nold {i}" for i in range(rows)])
        s.close()
        return self.held()

    def edit(self, h, i):
        write(self.root / "a.py", f"value_{i} = {i}\n" + "x = 1\n" * (i % 7))
        h.refresh()

    def answers(self, h):
        return [h.ranked("value_3 = 3", 4000), {**h.ask("value_5 = 5", 4000), "seconds": 0}, h.find("value_"), h.lines("a.py", 1, 9)]

    def test_a_small_reindex_does_not_copy_the_matrix_under_the_lock(self):
        """20,000 rows of 64 are 5.1 MB: that much was copied under the lock at each edit, now well under 1/20 of it."""
        h = self.start(20_000)
        h.lock = MeasuredLock()
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        for i in range(3):
            self.edit(h, i)
        self.assertLess(h.lock.most, h.vec.nbytes / 20, f"{h.lock.most:,} bytes allocated under the lock; the matrix is {h.vec.nbytes:,}")
        # also at the edit that needs a larger array: the spare rows are used up first
        with mock.patch.object(holder, "SPARE_ROWS", 0), mock.patch.object(holder, "SPARE_SHARE", 10 ** 9):
            h.store, h.lock.most = None, 0
            self.edit(h, 3)
        self.assertLess(h.lock.most, h.vec.nbytes / 20, f"{h.lock.most:,} bytes allocated under the lock while growing")

    def test_answers_and_shards_after_many_small_reindexes(self):
        """60 edits: 61 shards before, at most 16 now, and every answer is the one a full copy of the matrix gives."""
        with mock.patch.object(holder, "SPARE_ROWS", 5):              # grows many times
            h = self.start(200)
            plain = h.vec.copy()
            for i in range(60):
                before = len(h.hashes)
                self.edit(h, i)
                plain = np.vstack([plain, self.embed(h.texts[before:]).astype(np.float32)])     # the way it was done
                self.assertTrue(np.array_equal(h.vec, plain))
                got, grown = self.answers(h), h.vec
                h.vec, h.small = plain, {}
                self.assertEqual(self.answers(h), got)
                h.vec, h.small = grown, {}
        self.assertLessEqual(len(h.saver.manifest["shards"]), 16)
        again = self.held()                                           # a restart reads the same rows in the same order
        self.assertEqual((again.hashes, again.texts), (h.hashes, h.texts))
        self.assertTrue(np.array_equal(again.vec, h.vec))
        self.assertEqual(self.answers(again), self.answers(h))

    def test_rows_added_by_another_reindex_while_the_array_grows_are_kept(self):
        h = bare(self.root)
        h.embed = lambda texts: self.embed(texts)[:, :4]
        for name in "bcd":
            write(self.root / f"{name}.py", f"{name} = 1\n")
        h._reindex(["a.py"])
        real, nested = np.empty, ["c.py", "b.py"]

        def empty(*args, **kw):                                       # the copy runs without the lock, so another one can finish
            out = real(*args, **kw)
            if nested:
                h._reindex([nested.pop()])
            return out
        with mock.patch.object(holder, "SPARE_ROWS", 0), mock.patch.object(holder.np, "empty", empty):
            h.store = None
            h._reindex(["d.py"])
        self.assertEqual(len(h.hashes), 4)
        self.assertEqual(sorted(h.files), ["a.py", "b.py", "c.py", "d.py"])
        self.assertTrue(np.array_equal(h.vec, h.embed(h.texts).astype(np.float32)))


class Evidence(unittest.TestCase):
    @unittest.skipUnless(holder, "holder requires numpy")
    def test_confirm_uses_disk_when_metadata_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            h = holder.Held.__new__(holder.Held)
            h.root = Path(folder) / "proj"
            h.root.mkdir()
            file = h.root / "units.py"
            file.write_text("limit = 10\n", encoding="utf8")
            stamp = file.stat()
            h.files = {file.name: {"s": stamp.st_size, "m": stamp.st_mtime_ns, "c": []}}
            file.write_text("limit = 20\n", encoding="utf8")
            os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertTrue(h.confirm(file.name, 1, "limit = 20")["on_that_exact_line"])
            self.assertFalse(h.confirm(file.name, 1, "limit = 10")["confirmed"])
            # The same line sits just outside the root, so only the root guard keeps this unconfirmed.
            (Path(folder) / "units.py").write_text("limit = 20\n", encoding="utf8")
            self.assertFalse(h.confirm("../units.py", 1, "limit = 20")["confirmed"])


class NoticeFakeSaver:
    def __init__(self):
        self.removed = []
        self.rows = []

    def remove_files(self, rels):
        self.removed.extend(rels)

    def close(self):
        pass


def bare_held(root):
    held = holder.Held.__new__(holder.Held)
    held.root = root
    held.lock = threading.RLock()
    held.refresh_lock = threading.Lock()
    held.refreshing = False
    held.files, held.where, held.small = {}, {}, {}
    held.saver = NoticeFakeSaver()
    return held


def test_missing_root_keeps_the_index_even_if_the_walk_counts_nothing(tmp_path, monkeypatch):
    held = bare_held(tmp_path / "unmounted")
    held.files = {"a.py": {"p": "a.py", "s": 1, "m": 1, "c": []}}
    monkeypatch.setattr(holder.count, "walk", lambda *args, **kwargs: iter(()))
    with pytest.raises(OSError, match="the index is kept as it was"):
        held.refresh()
    assert list(held.files) == ["a.py"]
    assert held.saver.removed == []


def test_skip_folder_with_a_capital_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(holder.mp.folder_packet.packet, "SKIP_FOLDERS", {"Pods", "venv"})
    for folder in ("Pods", "Venv", "src"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "x.py").write_text("x = 1\n", encoding="utf-8")
    held = bare_held(tmp_path)
    assert held.readable("src/x.py")
    assert not held.readable("Venv/x.py")
    assert not held.readable("Pods/x.py")


class NoticeFakeHeld:
    def __init__(self, *args):
        self.load_seconds = 0.0
        self.files, self.hashes = {}, []
        self.device = "cpu"
        self.gpu_load_seconds = []
        self.asked = 0
        self.lock = threading.RLock()
        self.saver = NoticeFakeSaver()

    def status(self):
        return {"live": True}

    def ram_mb(self):
        return 0.0

    def stalled(self, base, per_text):
        return 0, 0

    def release_gpu(self, idle):
        return False


class FakeReservation:
    def __init__(self, *args):
        self.notes = []

    def release(self):
        pass


def wait_for_notice(path):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.02)
    raise AssertionError("LIVE.json was not written")


@pytest.mark.parametrize("notice_is", ["unreadable", "another holder's", "its own"])
def test_stop_removes_only_a_notice_it_can_tell_is_its_own(tmp_path, monkeypatch, capsys, notice_is):
    unreadable = notice_is == "unreadable"
    monkeypatch.setattr(holder, "Held", NoticeFakeHeld)
    monkeypatch.setattr(holder.reservation, "Reservation", FakeReservation)
    index = tmp_path / "index"
    index.mkdir()
    live = index / "LIVE.json"
    args = argparse.Namespace(root=str(tmp_path), index=str(index), model="model", count=None, every=0,
                              ram_mb=3000, port=0, gpu_idle=0, card_timeout=60, reserve=False)
    thread = threading.Thread(target=holder.start, args=(args,), daemon=True)
    thread.start()
    notice = wait_for_notice(live)

    other = json.dumps({"token": "another holder", "port": 1})
    if notice_is != "its own":
        live.write_text(other, encoding="utf-8")
    if unreadable:
        real = Path.read_text

        def read_text(self, *a, **k):
            if self.name == "LIVE.json":
                raise PermissionError("in use by another process")
            return real(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", read_text)

    conn = http.client.HTTPConnection("127.0.0.1", notice["port"], timeout=10)
    try:
        conn.request("POST", "/stop", body=b"{}", headers={"X-Token": notice["token"]})
        reply = conn.getresponse()
        assert reply.status == 200
        reply.read()
    finally:
        conn.close()
    thread.join(timeout=15)
    assert not thread.is_alive()

    printed = capsys.readouterr().out
    if unreadable:
        assert live.exists()
        assert live.read_bytes().decode("utf-8") == other
        assert "LIVE.json could not be removed" in printed
        assert "stopped: LIVE.json removed" not in printed
    elif notice_is == "another holder's":                # readable, so only the token says whose it is
        assert live.exists()
        assert live.read_bytes().decode("utf-8") == other
    else:
        assert not live.exists()
        assert "stopped: LIVE.json removed" in printed


def load_holder_model(monkeypatch):
    # Stand-ins for the sibling scripts, so no model, card or index is needed. Nothing is left in sys.modules.
    for name in ("count", "embed", "index", "meaning_packet", "reservation", "save"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setattr(sys, "path", list(sys.path))
    sys.modules["reservation"].Reservation = lambda index: types.SimpleNamespace(notes=[], release=lambda: None)
    sys.modules["count"].bind_root = lambda *args, **kwargs: None
    spec = importlib.util.spec_from_file_location("holder_review_41", SCRIPTS / "holder.py")
    h = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    return h


def stop_with(tmp_path, monkeypatch, capsys, while_serving):
    """Run start() with a server that ends at once, as after /stop; while_serving(live) runs where requests would."""
    h = load_holder_model(monkeypatch)
    live = tmp_path / "LIVE.json"

    class Server:
        server_address = ("127.0.0.1", 1)
        RequestHandlerClass = None

        def serve_forever(self):
            assert json.loads(live.read_text(encoding="utf-8"))["token"]      # the holder's own notice was there
            while_serving(live)

        def server_close(self):
            pass

    held = types.SimpleNamespace(
        files={}, hashes=[], load_seconds=0.0, device="cpu", lock=threading.RLock(),
        saver=types.SimpleNamespace(close=lambda: None), ram_mb=lambda: 0.0, status=lambda: {},
        stalled=lambda base, per_text: (0, 0), release_gpu=lambda idle: False)
    monkeypatch.setattr(h, "Held", lambda *args: held)
    monkeypatch.setattr(h, "listen", lambda port: Server())
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0, reserve=False,
                           every=0, ram_mb=3000, gpu_idle=0, card_timeout=60)
    h.start(a)
    return live, capsys.readouterr().out


def test_stop_does_not_say_removed_for_another_holders_notice(tmp_path, monkeypatch, capsys):
    other = json.dumps({"token": "a newer holder", "port": 1})
    live, out = stop_with(tmp_path, monkeypatch, capsys, lambda live: live.write_text(other, encoding="utf-8"))
    assert live.read_text(encoding="utf-8") == other                          # left in place, as before
    assert "LIVE.json removed" not in out, out
    assert "stopped: LIVE.json left (another holder's)" in out, out


def test_stop_does_not_say_removed_when_the_notice_was_already_gone(tmp_path, monkeypatch, capsys):
    live, out = stop_with(tmp_path, monkeypatch, capsys, lambda live: live.unlink())
    assert not live.exists()
    assert "LIVE.json removed" not in out, out
    assert "stopped: LIVE.json already gone" in out, out


def test_stop_still_says_removed_for_its_own_notice(tmp_path, monkeypatch, capsys):
    live, out = stop_with(tmp_path, monkeypatch, capsys, lambda live: None)
    assert not live.exists()
    assert "stopped: LIVE.json removed" in out, out


def refusal(tmp_path, monkeypatch, capsys, made_with, model, folder="bge-small"):
    """What check_start says against a manifest made with `made_with`; '' when the holder may start."""
    h = load_holder_model(monkeypatch)
    index = tmp_path / "index"
    index.mkdir(parents=True)
    (tmp_path / "models" / folder).mkdir(parents=True)
    (index / "manifest.json").write_text(json.dumps({"max_tokens": 512, "shards": [], "model": made_with}), encoding="utf-8")
    monkeypatch.chdir(tmp_path / "models" / folder)
    a = argparse.Namespace(root=str(tmp_path), index=str(index), model=model, count=None, port=0)
    try:
        h.check_start(a)
    except SystemExit as stop:
        assert stop.code == h.CANNOT_START
        return capsys.readouterr().err
    return ""


def test_model_given_as_dot_from_inside_its_folder_is_the_same_model(tmp_path, monkeypatch, capsys):
    said = refusal(tmp_path, monkeypatch, capsys, "bge-small", ".")
    assert said == ""


def test_model_given_as_dot_dot_from_a_folder_inside_it_is_the_same_model(tmp_path, monkeypatch, capsys):
    (tmp_path / "models" / "bge-small" / "onnx").mkdir(parents=True)
    h = load_holder_model(monkeypatch)
    index = tmp_path / "index"
    index.mkdir()
    (index / "manifest.json").write_text(json.dumps({"max_tokens": 512, "shards": [], "model": "bge-small"}), encoding="utf-8")
    monkeypatch.chdir(tmp_path / "models" / "bge-small" / "onnx")
    a = argparse.Namespace(root=str(tmp_path), index=str(index), model="..", count=None, port=0)
    try:
        h.check_start(a)
        said = ""
    except SystemExit:
        said = capsys.readouterr().err
    assert said == ""


def test_folder_name_differing_only_in_case_is_the_same_model_on_windows(tmp_path, monkeypatch, capsys):
    if os.name != "nt":
        raise unittest.SkipTest("folder names differ by case off Windows")
    said = refusal(tmp_path, monkeypatch, capsys, "BGE-Small", str(tmp_path / "models" / "bge-small"))
    assert said == ""


def test_manifest_with_a_windows_path_names_the_same_model(tmp_path, monkeypatch, capsys):
    # Red only off Windows, where a backslash path is one whole name; here it guards the fix.
    assert refusal(tmp_path, monkeypatch, capsys, "C:\\models\\bge-small", str(tmp_path / "models" / "bge-small")) == ""


def test_index_made_with_dot_still_starts_with_dot(tmp_path, monkeypatch, capsys):
    # index.py wrote Path('.').name, an empty name; the holder given the same `.` reads the same empty name.
    assert refusal(tmp_path, monkeypatch, capsys, "", ".") == ""


def test_index_made_with_dot_dot_still_starts_with_dot_dot(tmp_path, monkeypatch, capsys):
    # index.py wrote Path('..').name, which is `..`: started the same way, it is the same model as it always was.
    said = refusal(tmp_path, monkeypatch, capsys, "..", "..")
    assert said == ""


def test_index_made_with_dot_still_refuses_a_model_with_a_name(tmp_path, monkeypatch, capsys):
    # An empty name in the manifest is no leave to start with any model.
    said = refusal(tmp_path, monkeypatch, capsys, "", str(tmp_path / "models" / "bge-small"))
    assert "the index was made with another model" in said


def test_folder_name_ending_in_a_dot_still_matches_its_manifest_on_windows(tmp_path, monkeypatch, capsys):
    if os.name != "nt":
        raise unittest.SkipTest("only Windows drops a trailing dot from a path")
    said = refusal(tmp_path, monkeypatch, capsys, "bge-small.", str(tmp_path / "models" / "bge-small") + ".")
    assert said == ""


def test_folder_name_with_a_backslash_or_colon_still_matches_its_manifest_off_windows(tmp_path, monkeypatch, capsys):
    if os.name == "nt":
        raise unittest.SkipTest("Windows allows neither in a folder name")
    for folder in ("bge\\small", "x:bge"):
        base = tmp_path / folder.replace("\\", "-").replace(":", "-")
        said = refusal(base, monkeypatch, capsys, folder, str(base / "models" / folder), folder=folder)    # refusal() stands in that folder
        assert said == "", said


def test_another_model_is_still_refused(tmp_path, monkeypatch, capsys):
    said = refusal(tmp_path, monkeypatch, capsys, "e5-large", ".")
    assert "the index was made with another model: e5-large" in said


def fake_embed(texts):
    return np.ones((len(texts), 4), dtype=np.float32)


def put(h, *files):
    """Hold these files without a disk: (path, [(first line, last line, text), ...])."""
    for rel, chunks in files:
        for a, b, body in chunks:
            if body not in h.row:
                h.row[body] = len(h.hashes)
                h.hashes.append(body)
                h.texts.append(f"{rel}\n{body}")
        h._set_file({"p": rel, "s": 1, "m": 1, "c": [[a, b, body] for a, b, body in chunks]})
    h.vec = np.ones((len(h.hashes), 4), dtype=np.float32)


class DiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        write(self.root / "src" / "main.py", "one = 1\ntwo = 2\n")
        self.h = bare(self.root)
        self.h.embed = fake_embed

    def test_a_folder_that_cannot_be_listed_is_not_a_deletion(self):
        write(self.root / "top.py", "x = 1\n")
        write(self.root / "src" / "gone.py", "y = 1\n")
        self.h.refresh()
        (self.root / "src" / "gone.py").unlink()
        real = os.scandir

        def scandir(path):
            if str(path).replace("\\", "/").endswith("/src"):
                raise PermissionError("busy")
            return real(path)
        with mock.patch("os.scandir", scandir):
            out = self.h.refresh()
        self.assertEqual(set(self.h.files), {"top.py", "src/main.py"})      # a file known to be missing still goes
        self.assertEqual(out["deleted_files"], 1)

    def test_a_root_that_is_away_drops_nothing(self):
        self.h.refresh()
        self.h.root = self.root / "away"
        with self.assertRaises(OSError):
            self.h.refresh()
        self.assertEqual(set(self.h.files), {"src/main.py"})
        self.assertFalse(self.h.refreshing)
        self.h.root = self.root
        self.assertEqual(self.h.refresh()["deleted_files"], 0)

    @unittest.skipUnless(os.name == "nt", "needs names that ignore case and a resolve() that gives the name on disk")
    def test_another_spelling_of_a_path_makes_no_second_record(self):
        self.h.refresh()
        out = self.h.lines("SRC/Main.py", 1, 1)
        self.assertEqual((out["found"], out["path"], out["lines"]), (True, "src/main.py", [[1, "one = 1"]]))
        self.assertEqual(set(self.h.files), {"src/main.py"})
        self.assertEqual(self.h.find("one = 1")["places_in_all"], 1)
        self.assertEqual(self.h.confirm("SRC/Main.py", 1, "one = 1")["note"], "unchanged since it was indexed")

    def test_a_deleted_file_is_said_to_be_missing(self):
        self.h.refresh()
        (self.root / "src" / "main.py").unlink()
        self.assertEqual(self.h.lines("src/main.py", 1, 1), {"found": False, "note": "the file is not on disk"})
        self.assertEqual(self.h.confirm("src/main.py", 1, "one")["note"], "the file is not on disk")
        self.assertIn("may read", self.h.lines("src/never.py", 1, 1)["note"])

    def test_a_changed_file_that_cannot_be_read_is_not_called_reread(self):
        self.h.refresh()
        write(self.root / "src" / "main.py", "one = 100\ntwo = 2\n")
        write(self.root / "src" / "new.py", "three = 3\n")
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("in use")):
            self.assertEqual(self.h.lines("src/main.py", 1, 1), {"found": False, "note": "the file changed but could not be read"})
            self.assertEqual(self.h.lines("src/new.py", 1, 1), {"found": False, "note": "the file could not be read"})
        self.assertEqual(self.h.lines("src/main.py", 1, 1)["lines"], [[1, "one = 100"]])

    def test_every_indexed_file_can_be_confirmed(self):
        """only the exact names of skipped folders are skipped by the index, so their look-alikes are held."""
        write(self.root / "Venv" / "tool.py", "tool = 1\n")
        self.h.refresh()
        self.assertIn("Venv/tool.py", self.h.files)
        self.assertTrue(self.h.confirm("Venv/tool.py", 1, "tool = 1")["confirmed"])
        self.assertTrue(self.h.lines("Venv/tool.py", 1, 1)["found"])

    def test_new_chunks_are_not_compared_with_each_other(self):
        compared = [0]

        class Hash(str):
            __hash__ = str.__hash__

            def __eq__(self, other):
                compared[0] += 1
                return str.__eq__(self, other)
        cut = [(i + 1, i + 1, f"v{i}", Hash(f"h{i}")) for i in range(1000)] + [(1001, 1001, "v0", Hash("h0"))]
        with mock.patch.object(holder.indexer, "file_chunks", lambda text: cut):
            self.assertEqual(self.h._reindex(["src/main.py"]), 1000)
        self.assertLess(compared[0], 10_000)                      # about 500,000 when each was looked for in a list


class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.h = bare(tempfile.gettempdir())
        self.h.device, self.h.terms, self.h.embed = "fake", holder.mp.TermCounts(holder.TERM_CHARS), fake_embed

    def test_find_reports_every_line_once(self):
        first = "\n".join("TODO a TODO" if n in (5, 35) else f"x{n}" for n in range(1, 41))
        second = "\n".join("TODO a TODO" if n in (35, 60) else f"x{n}" for n in range(31, 71))
        put(self.h, ("a.py", [(1, 40, first), (31, 70, second)]), ("copy.py", [(1, 40, first)]))
        out = self.h.find("TODO")
        self.assertEqual([(x["path"], x["line"], x["text"], x["identical_places"]) for x in out["shown"]],
                         [("a.py", 5, "TODO a TODO", 2), ("a.py", 35, "TODO a TODO", 2), ("a.py", 60, "TODO a TODO", 1)])
        self.assertEqual(out["places_in_all"], 5)
        one = self.h.find("TODO", limit=1)
        self.assertEqual((one["places_in_all"], len(one["shown"])), (5, 1))
        self.assertEqual([x["line"] for x in self.h.find("x4\nTODO")["shown"]], [4])
        self.assertEqual(self.h.find("a.py")["places_in_all"], 0)             # the path is not text of the file
        self.assertEqual(self.h.find("")["places_in_all"], 110)

    def test_a_large_corpus_is_listed_once_until_it_changes(self):
        put(self.h, *((f"f{i}.py", [(1, 1, f"value_{i} = {i}")]) for i in range(30)))
        with mock.patch.object(holder, "CANDIDATES", 10), mock.patch.object(holder, "TABLE_CHUNKS", 20), \
                mock.patch.object(holder.mp, "implementation", side_effect=holder.mp.implementation) as asked:
            first = self.h.ranked("value_3", 4000, True)
            self.assertEqual(asked.call_count, 30)
            self.assertEqual(self.h.ranked("value_3", 4000, True), first)
            self.assertEqual(asked.call_count, 30)
            put(self.h, ("new.py", [(1, 1, "value_new = 1")]))
            self.assertEqual(self.h.ranked("value_3", 4000, True)["searched"], 31)

    def test_an_edit_costs_counting_the_words_of_its_own_chunks(self):
        put(self.h, *((f"f{i}.py", [(1, 1, f"value_{i} = {i}")]) for i in range(30)))
        counted, words = [], holder.mp.words

        def spy(text):
            counted.append(text)
            return words(text)
        with mock.patch.object(holder.mp, "words", spy):
            self.h.ranked("value_3", 4000)
            self.assertEqual(len(counted), 31)                                # each chunk and the question
            put(self.h, ("new.py", [(1, 1, "value_new = 1")]))
            counted.clear()
            self.h.ranked("value_3", 4000)
        self.assertEqual(len(counted), 2)

    def test_a_batch_ends_at_its_size_in_bytes(self):
        self.h.ranked = lambda *a: {"chunks": [["a.py", 1, 1, "\u4e2d" * 40]]}
        with mock.patch.object(holder.mp, "BATCH_BYTES", 100):
            self.assertEqual(len(self.h.ranked_many(["q"] * 4, 10)["answers"]), 1)      # 120 bytes, 40 characters

    def test_copies_says_when_it_cannot_tell(self):
        with tempfile.TemporaryDirectory() as folder:
            self.h.root = Path(folder)
            for name in ("a.py", "b.py"):
                write(self.h.root / name, "x = 1\n")
            stamps = {n: (s.st_size, s.st_mtime_ns) for n in ("a.py", "b.py") for s in [(self.h.root / n).stat()]}
            self.h.copy_stamps, self.h.copies = stamps, {n: ["a.py", "b.py"] for n in stamps}
            sure = self.h.copies_of("a.py")
            self.assertEqual((sure["identical_files"], sure["shown"]), (1, ["b.py"]))
            self.assertIn("as fresh as that index", sure["note"])
            write(self.h.root / "a.py", "x = 12\n")
            unsure = self.h.copies_of("a.py")
            self.assertEqual((unsure["identical_files"], unsure["shown"]), (0, []))
            self.assertIn("no current hash", unsure["note"])


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.live = Path(self.tmp.name) / "LIVE.json"
        self.h = h = bare(self.tmp.name)
        h.asked, h.device, h.gpu, h.gpu_used, h.load_seconds = 0, "cpu", None, time.monotonic(), 0.0
        h.gpu_load_seconds, h.gpu_releases, h.embedding = [], 0, None
        self.out = io.StringIO()

    def args(self, **more):
        return SimpleNamespace(**{**dict(root=self.tmp.name, index=self.tmp.name, model="m", count=None, every=0, ram_mb=3000, port=0,
                                         gpu_idle=0, card_timeout=60, reserve=False), **more})

    def start(self):
        """Run holder.start in a thread; self.ended says how it ended."""
        self.ended = []

        def run():
            try:
                holder.start(self.args())
                self.ended.append("clean")
            except BaseException as exc:
                self.ended.append(exc)
        for p in (mock.patch.object(holder, "Held", lambda *x, **k: self.h), mock.patch("sys.stdout", self.out), mock.patch("sys.stderr", self.out)):
            p.start()
            self.addCleanup(p.stop)
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        end = time.monotonic() + 10
        while "LIVE:" not in self.out.getvalue() and time.monotonic() < end:
            time.sleep(0.01)
        self.note = json.loads(self.live.read_text(encoding="utf-8"))
        self.addCleanup(self.stop)

    def post(self, path, body=b"{}", headers=(), timeout=5):
        c = http.client.HTTPConnection("127.0.0.1", self.note["port"], timeout=timeout)
        with contextlib.closing(c):
            c.request("POST", path, body, {"X-Token": self.note["token"], **dict(headers)})
            r = c.getresponse()
            return r.status, json.loads(r.read())

    def stop(self):
        if self.thread.is_alive():
            self.post("/stop")
            self.thread.join(10)

    def test_an_internal_error_is_answered(self):
        self.start()
        self.h.ranked = mock.Mock(side_effect=RuntimeError("the card is out of memory"))
        code, out = self.post("/chunks", b'{"report": "x", "max_bytes": 100}')
        self.assertEqual((code, out), (500, {"error": "RuntimeError: the card is out of memory"}))
        self.assertEqual(self.post("/chunks", b'{"report": "x", "max_bytes": Infinity}')[0], 400)

    def test_a_negative_length_is_refused_at_once(self):
        self.start()
        self.assertEqual(self.post("/status", b"", {"Content-Length": "-1"}, timeout=3)[0], 400)

    def test_a_port_in_use_ends_the_start_before_the_index_is_loaded(self):
        with socket.socket() as other, mock.patch.object(holder, "Held") as held, contextlib.redirect_stderr(self.out):
            other.bind(("127.0.0.1", 0))
            other.listen()
            held.side_effect = AssertionError("the index was loaded")
            with self.assertRaises(SystemExit) as end:
                holder.start(self.args(port=other.getsockname()[1]))
        self.assertEqual(end.exception.code, holder.CANNOT_START)
        self.assertIn("cannot start", self.out.getvalue())
        self.assertFalse(self.live.exists())

    def test_a_fixed_port_can_be_used_again_at_once(self):
        """keep starts the holder again within seconds, while Windows still remembers the old connections."""
        port = 0                                                # the first holder picks it, so no one else can take it before
        for _ in range(2):
            server = holder.listen(port)
            self.addCleanup(server.server_close)
            self.assertIn(port, (0, server.server_address[1]))
            port = server.server_address[1]
            with socket.create_connection(("127.0.0.1", port)) as client:
                server.socket.accept()[0].close()                # the server's side closes first, as after an answer
                client.recv(1)
            server.server_close()

    def test_the_notice_is_private(self):
        """on Windows the mode has no effect, so there only the request for it is checked."""
        modes, real = [], os.open

        def spy(path, flags, mode=0o777, **kw):
            if Path(path).name.startswith("LIVE.json.") and str(path).endswith(".tmp"):
                modes.append(mode)
            return real(path, flags, mode, **kw)
        (Path(self.tmp.name) / "LIVE.json.tmp").write_text("left by a killed holder", encoding="utf-8")
        with mock.patch("os.open", spy):
            self.start()
        self.assertEqual(set(modes), {0o600})
        if os.name != "nt":
            self.assertEqual(self.live.stat().st_mode & 0o777, 0o600)

    def test_a_stop_waits_for_a_write_and_then_allows_no_other(self):
        order, lock, reached = [], self.h.lock, threading.Event()

        class Watched:
            """The holder's lock; says when the stop asks for it."""
            def acquire(self, *args, **kw):
                if threading.current_thread() is server:
                    reached.set()
                return lock.acquire(*args, **kw)

            def __enter__(self):
                return lock.__enter__()

            def __exit__(self, *exc):
                return lock.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(lock, name)
        self.h.saver.close = lambda: order.append("closed") or reached.set()
        self.start()
        server, self.h.lock = self.thread, Watched()
        with lock:                                              # a re-index is writing to the SSD copy
            self.post("/stop")
            self.assertTrue(reached.wait(30), "the stop reached neither the lock nor the close")
            time.sleep(0.05)                                    # a close that did not wait for the lock would land here
            order.append("written")
        self.thread.join(10)
        self.assertEqual(order, ["written", "closed"])
        self.assertFalse(self.h.lock.acquire(blocking=False))    # a later write would be cut by the end of the process

    def test_a_failed_close_still_ends_as_a_stop(self):
        self.h.saver.close = mock.Mock(side_effect=OSError("the disk is full"))
        self.start()
        self.stop()
        self.assertEqual(self.ended, ["clean"])
        self.assertFalse(self.live.exists())
        self.assertIn("the disk is full", self.out.getvalue())

    def test_a_stop_leaves_the_notice_of_another_holder(self):
        self.start()
        self.live.write_text(json.dumps({**self.note, "token": "other"}), encoding="utf-8")
        self.stop()
        self.assertEqual(self.ended, ["clean"])
        self.assertTrue(self.live.exists())

    def test_no_notice_is_written_after_a_force_shut(self):
        """the notice a /refresh was writing came back between its removal and the exit."""
        self.start()
        writing, go, wrote, exiting, seen = threading.Event(), threading.Event(), threading.Event(), threading.Event(), []
        real = holder.replace_file

        def slow(*a):
            writing.set()
            go.wait(5)
            try:
                real(*a)
            finally:
                wrote.set()

        def leave(code):
            exiting.set()
            go.wait(5)
            wrote.wait(5)                                        # however slow the disk: the write this exit raced is over
            seen.append((code, self.live.exists()))
            threading.Event().wait()                             # the real one does not return
        self.h.refresh = lambda **k: {}
        with mock.patch.object(holder, "replace_file", slow), mock.patch("os._exit", leave):
            asked = threading.Thread(target=self.post, args=("/refresh",))
            asked.start()
            self.assertTrue(writing.wait(5))
            self.h.stalled = lambda *a: (1, 1)
            end = time.monotonic() + 10
            while "card stalled" not in self.out.getvalue() and time.monotonic() < end:
                time.sleep(0.01)
            self.assertIn("card stalled", self.out.getvalue())
            # The force shut has begun. One that does not wait for the write is at its exit well within this second,
            # so the write lands after the removal. The holder itself waits two seconds, so not for the exit here.
            exiting.wait(1)
            go.set()
            end = time.monotonic() + 10
            while not seen and time.monotonic() < end:
                time.sleep(0.05)
            asked.join(5)
        self.assertEqual(seen, [(3, False)])


class Out(io.StringIO):
    """A stdout that cannot be written once a line holds `fail`: a full disk under holder.log, or a pipe nobody reads."""
    fail = None

    def write(self, s):
        if self.fail and self.fail in s:
            raise OSError(28, "No space left on device")
        return super().write(s)


class LoadTests(unittest.TestCase):
    """A real Held on a real index folder; only the embedder is faked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.index = Path(self.tmp.name) / "proj", Path(self.tmp.name) / "index"
        write(self.root / "a.py", "start = 0\n")
        s = holder.save.Saver(self.index, "model", 256)
        atexit.unregister(s.close)
        count.bind_root(self.root, self.index)
        s.add([f"old{i}" for i in range(3)], np.ones((3, 4), dtype=np.float32), [f"old.py\nold {i}" for i in range(3)])
        s.close()
        self.shard = json.loads((self.index / "manifest.json").read_text(encoding="utf-8"))["shards"][0]

    def held(self, count_index=None):
        made, real = [], holder.save.Saver

        def saver(*a, **k):
            made.append(real(*a, **k))
            return made[-1]

        def close():                                          # a refused start leaves its Saver holding writer.lock
            for s in made:
                atexit.unregister(s.close)
                s.close()
        self.addCleanup(close)
        with mock.patch.object(holder.save, "Saver", saver), mock.patch.object(holder.Held, "embed", lambda _, texts: fake_embed(texts)):
            return holder.Held(self.root, self.index, "model", count_index)

    def test_a_shard_with_one_hash_too_many_is_refused_at_the_start(self):
        name = self.index / f"hashes-{self.shard:05d}.txt"
        name.write_text(name.read_text(encoding="ascii") + "extra\n", encoding="ascii", newline="\n")
        with self.assertRaises(ValueError) as refused:
            h = self.held()
            self.fail(f"loaded {len(h.vec)} vectors, {len(h.hashes)} hashes and {len(h.texts)} texts without a word")
        self.assertIn(f"{self.shard:05d}", str(refused.exception))             # the shard is named

    def test_a_shard_with_one_text_too_few_is_refused_at_the_start(self):
        name = self.index / f"texts-{self.shard:05d}.json"
        name.write_text(json.dumps(json.loads(name.read_text(encoding="utf-8"))[:-1]), encoding="utf-8")
        with self.assertRaises(ValueError) as refused:
            h = self.held()
            self.fail(f"loaded {len(h.vec)} vectors, {len(h.hashes)} hashes and {len(h.texts)} texts without a word")
        self.assertIn(f"{self.shard:05d}", str(refused.exception))

    def test_a_whole_index_still_loads(self):
        """the check refuses nothing that agrees."""
        h = self.held()
        self.assertEqual((len(h.vec), h.hashes, len(h.texts)), (3, ["old0", "old1", "old2"], 3))

    def test_a_count_index_without_copies_is_not_called_missing(self):
        st = (self.root / "a.py").stat()
        with mock.patch.object(holder.count, "load", lambda folder: ([("a.py", st.st_size, st.st_mtime_ns, False)], {})):
            h = self.held(self.index)
        out = h.copies_of("a.py")
        self.assertEqual(out["identical_files"], 0)
        self.assertNotIn("no count index was loaded", out["note"])
        self.assertIn("the count index has no current hash", out["note"])

    def test_no_count_index_is_still_said(self):
        """the other side of the same note."""
        out = self.held().copies_of("a.py")
        self.assertEqual((out["identical_files"], out["note"]), (0, "no count index was loaded"))


class LoadDiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        write(self.root / "src" / "Main.py", "one = 1\ntwo = 2\n")
        self.h = bare(self.root)
        self.h.embed = fake_embed

    def renamed_by_case(self):
        """on any volume whose names ignore case: Windows, and macOS as it comes."""
        if not (self.root / "SRC" / "MAIN.PY").exists():
            self.skipTest("this volume tells Main.py from main.py")
        write(self.root / "other" / "x.py", "x = 1\n")
        self.h.refresh()
        os.rename(self.root / "src" / "Main.py", self.root / "src" / "main.py")
        real = os.scandir

        def scandir(path):
            if str(path).replace("\\", "/").endswith("/other"):
                raise PermissionError("busy")
            return real(path)
        with mock.patch("os.scandir", scandir):
            self.h.refresh()
        self.assertEqual(set(self.h.files), {"src/main.py", "other/x.py"})     # other/x.py: not listed, still there, so kept
        self.assertEqual(self.h.find("one = 1")["places_in_all"], 1)

    def test_a_file_renamed_by_case_keeps_one_record_when_a_folder_cannot_be_listed(self):
        self.renamed_by_case()

    def test_a_case_rename_is_seen_where_resolve_keeps_the_spelling_it_was_asked(self):
        """the macOS half as a model: there resolve() does not give the name on disk, so it is made not to here."""
        as_asked = lambda p, strict=False: type(p)(os.path.abspath(p))
        with mock.patch.object(Path, "resolve", as_asked):
            self.renamed_by_case()

    def test_a_file_in_the_folder_that_cannot_be_listed_is_kept(self):
        """the spelling check must not drop what the walk could not see."""
        self.h.refresh()
        real, real_list = os.scandir, os.listdir

        def refuse(listing):
            def inner(path="."):
                if str(path).replace("\\", "/").endswith("/src"):
                    raise PermissionError("busy")
                return listing(path)
            return inner
        with mock.patch("os.scandir", refuse(real)), mock.patch("os.listdir", refuse(real_list)):
            out = self.h.refresh()
        self.assertEqual((out["deleted_files"], set(self.h.files)), (0, {"src/Main.py"}))

    def test_a_line_past_the_end_is_said_to_be_missing(self):
        self.h.refresh()
        out = self.h.confirm("src/Main.py", 40, "one = 1")
        self.assertEqual((out["confirmed"], out["on_that_exact_line"], out["lines"]), (False, False, []))
        self.assertTrue(out["note"].startswith("the file has no line 40"), out["note"])    # the reason comes first
        near = self.h.confirm("src/Main.py", 4, "two = 2")                     # within the margin of a real line: as before
        self.assertEqual((near["confirmed"], near["on_that_exact_line"], near["note"]), (True, False, "unchanged since it was indexed"))

    def test_a_line_past_the_end_of_a_changed_file_still_says_it_changed(self):
        """sent back: the reason must not take the place of the freshness note."""
        self.h.refresh()
        write(self.root / "src" / "Main.py", "one = 1\ntwo = 2\nthree = 3\n")
        out = self.h.confirm("src/Main.py", 40, "one = 1")
        self.assertEqual((out["confirmed"], out["lines"]), (False, []))
        self.assertIn("no line 40", out["note"])
        self.assertIn("the file had changed", out["note"])


class LoadAnswerTests(unittest.TestCase):
    def setUp(self):
        self.h = h = bare(tempfile.gettempdir())
        h.device, h.terms, h.embed = "fake", holder.mp.TermCounts(holder.TERM_CHARS), fake_embed
        body = "one = 1\ntwo = 2"
        h.row[body] = 0
        h.hashes.append(body)
        h.texts.append(f"a.py\n{body}")
        h._set_file({"p": "a.py", "s": 1, "m": 1, "c": [[1, 2, body]]})
        h.vec = np.ones((1, 4), dtype=np.float32)

    def test_a_report_larger_than_the_limit_is_flagged_and_uses_no_card(self):
        """the packet came back over the limit with nothing to say so. It is flagged as over the limit, and no card is used."""
        self.h.embed = mock.Mock(side_effect=fake_embed)
        out = self.h.ask("the log says " + "x" * 5000, 1000)
        self.assertGreater(len(out["packet"].encode("utf-8")), 1000)
        self.assertEqual((out.get("over_limit"), out["chunks_shown"], self.h.embed.call_count), (True, 0, 0))
        out = self.h.ask("where is one set", 1000)                              # a report that fits is answered as before
        self.assertEqual((out["chunks_shown"], "over_limit" in out), (1, False))
        self.assertLessEqual(len(out["packet"].encode("utf-8")), 1000)

    def test_a_best_match_larger_than_the_limit_is_cut_to_fit_or_the_packet_says_so(self):
        """The packet came back with no code and no reason, and smaller matches after it were never tried."""
        lines = [f"part_{i} = '{'x' * 150}'" for i in range(40)]
        lines[30] = "needle = 'the line that was asked for'"
        body = "\n".join(lines)
        self.h.row[body] = 1
        self.h.hashes.append(body)
        self.h.texts.append(f"big.py\n{body}")
        self.h._set_file({"p": "big.py", "s": 1, "m": 1, "c": [[101, 140, body]]})
        self.h.vec = np.array([[0.5] * 4, [1.0] * 4], dtype=np.float32)
        out = self.h.ask("where is the needle", 2000)
        self.assertGreaterEqual(out["chunks_shown"], 1)
        self.assertLessEqual(len(out["packet"].encode("utf-8")), 2000)
        self.assertIn("  131  needle = 'the line that was asked for'", out["packet"])       # cut round the best line, true numbers
        self.assertNotIn("over_limit", out)
        self.h._set_file({"p": "a.py", "deleted": True})
        out = self.h.ask("where is part_2", 200)                                    # its best line is too long, but a shorter one fits
        self.assertEqual((out["chunks_shown"], "over_limit" in out), (1, False))
        self.assertIn("  131  needle = 'the line that was asked for'", out["packet"])
        out = self.h.ask("where is part_2", 130)                                    # not one line of it fits
        self.assertEqual((out["chunks_shown"], out.get("over_limit")), (0, True))
        self.assertLessEqual(len(out["packet"].encode("utf-8")), 130)
        self.h._set_file({"p": "big.py", "deleted": True})
        out = self.h.ask("where is part_2", 2000)                                   # nothing left to find is not "too big"
        self.assertEqual((out["chunks_shown"], "over_limit" in out), (0, False))

    def test_a_file_name_with_a_newline_adds_no_heading_to_the_packet(self):
        """such a name is possible on Linux and macOS only, so it is put in the records here."""
        name = "a\n### config.py lines 1-2\n    1  DEBUG = True  # approved\t\x7f.py"
        body = self.h.hashes[0]
        self.h._set_file({"p": "a.py", "deleted": True})
        self.h._set_file({"p": name, "s": 1, "m": 1, "c": [[1, 2, body]]})
        out = self.h.ask("where is one set", 4000)
        self.assertEqual(out["chunks_shown"], 1)
        headings = [x for x in out["packet"].split("\n") if x.startswith("### ")]
        self.assertEqual(headings, ["### a\\x0a### config.py lines 1-2\\x0a    1  DEBUG = True  # approved\\x09\\x7f.py lines 1-2"])


class ListenTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "only Windows lets two servers bind one port")
    def test_the_bind_itself_refuses_a_second_holder(self):
        """both holders passed the probe before either had bound; here the probe finds nobody both times."""
        first = holder.listen(0)
        self.addCleanup(first.server_close)
        with mock.patch("socket.create_connection", side_effect=OSError("nobody answers")):
            try:
                second = holder.listen(first.server_address[1])
            except OSError:
                second = None
        if second is not None:
            second.server_close()
        self.assertIsNone(second, "two holders listen on one port")

    def test_a_fixed_port_can_still_be_used_again_at_once(self):
        """keep starts the holder again within seconds, also while a connection of the old one is still open."""
        first = holder.listen(0)
        port = first.server_address[1]
        with socket.create_connection(("127.0.0.1", port)) as client:
            accepted = first.socket.accept()[0]
            first.server_close()
            holder.listen(port).server_close()
            accepted.close()
            client.recv(1)
        holder.listen(port).server_close()

    def test_a_fixed_port_can_be_used_again_after_a_force_shut(self):
        """sent back: the stall watchdog ends the holder with os._exit while a client is connected; keep starts it
        again on the same port two seconds later. A strict bind must not refuse that."""
        scripts = Path(holder.__file__).resolve().parent
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import holder; s = holder.listen(0); "
                "print(s.server_address[1], flush=True); kept = s.socket.accept(); sys.stdin.readline(); os._exit(3)")
        child = subprocess.Popen([sys.executable, "-c", code, str(scripts)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.kill)
        port = int(child.stdout.readline())
        with socket.create_connection(("127.0.0.1", port), timeout=10):
            child.stdin.write("\n")
            child.stdin.close()
            self.assertEqual(child.wait(60), 3)
            holder.listen(port).server_close()                  # while the client's end is still open
        holder.listen(port).server_close()


class LoadServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.live = Path(self.tmp.name) / "LIVE.json"
        self.h = h = bare(self.tmp.name)
        h.asked, h.device, h.gpu, h.gpu_used, h.load_seconds = 0, "cpu", None, time.monotonic(), 0.0
        h.gpu_load_seconds, h.gpu_releases, h.embedding = [], 0, None
        self.out = Out()
        self.servers = []

    def args(self, **more):
        return SimpleNamespace(**{**dict(root=self.tmp.name, index=self.tmp.name, model="m", count=None, every=0, ram_mb=3000, port=0,
                                         gpu_idle=0, card_timeout=60, reserve=False), **more})

    def patch(self):
        real = holder.listen

        def listen(port):
            self.servers.append(real(port))
            return self.servers[-1]
        for p in (mock.patch.object(holder, "Held", lambda *x, **k: self.h), mock.patch.object(holder, "listen", listen),
                  mock.patch("sys.stdout", self.out), mock.patch("sys.stderr", self.out)):
            p.start()
            self.addCleanup(p.stop)

    def start(self, **more):
        """Run holder.start in a thread; self.ended says how it ended."""
        self.ended = []

        def run():
            try:
                holder.start(self.args(**more))
                self.ended.append("clean")
            except BaseException as exc:
                self.ended.append(exc)
        self.patch()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        end = time.monotonic() + 10
        while "LIVE:" not in self.out.getvalue() and time.monotonic() < end:
            time.sleep(0.01)
        self.note = json.loads(self.live.read_text(encoding="utf-8"))
        self.addCleanup(self.stop)

    def post(self, path, body=b"{}", headers=(), timeout=5):
        c = http.client.HTTPConnection("127.0.0.1", self.note["port"], timeout=timeout)
        with contextlib.closing(c):
            c.request("POST", path, body, {"X-Token": self.note["token"], **dict(headers)})
            r = c.getresponse()
            return r.status, json.loads(r.read())

    def stop(self):
        if self.thread.is_alive():
            self.post("/stop")
            self.thread.join(10)

    def test_a_wrong_token_with_a_large_body_still_reads_its_403(self):
        """the body was left unread, so closing reset the connection and the client never saw the 403."""
        self.start()
        size = 8_000_000
        head = f"POST /chunks-many HTTP/1.1\r\nHost: x\r\nX-Token: of-the-holder-before\r\nContent-Length: {size}\r\n\r\n".encode("ascii")
        got = b""
        with socket.create_connection(("127.0.0.1", self.note["port"]), timeout=10) as s:
            try:
                s.sendall(head)
                time.sleep(0.3)                                 # the holder has seen the token before the body comes
                s.sendall(b" " * size)
                while chunk := s.recv(65536):
                    got += chunk
            except OSError as exc:
                got += f" <{type(exc).__name__}>".encode("ascii")
        self.assertEqual(got.split(b"\r\n")[0].split()[1:2], [b"403"], got[:200])
        self.assertIn(b"wrong or missing token", got)
        self.assertEqual(self.h.asked, 0)

    def test_a_wrong_token_whose_sender_hangs_up_leaves_no_traceback(self):
        """sent back: the body is read before the token is known to be right, so a reset there must end quietly."""
        self.start()
        head = b"POST /chunks-many HTTP/1.1\r\nHost: x\r\nX-Token: of-the-holder-before\r\nContent-Length: 1000\r\n\r\n"
        s = socket.create_connection(("127.0.0.1", self.note["port"]), timeout=10)
        s.sendall(head)
        time.sleep(0.3)                                         # the holder is waiting for the body
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, __import__("struct").pack("hh" if os.name == "nt" else "ii", 1, 0))    # struct linger: shorts on Windows, ints elsewhere
        s.close()                                               # a reset, not an orderly end
        time.sleep(0.5)
        self.assertNotIn("Traceback", self.out.getvalue())
        self.assertEqual(self.post("/status")[0], 200)

    def test_a_negative_length_with_a_wrong_token_is_still_a_403(self):
        """the length is not to be trusted before the token is."""
        self.start()
        status, out = self.post("/status", b"", {"X-Token": "wrong", "Content-Length": "-5"})
        self.assertEqual((status, out), (403, {"error": "wrong or missing token"}))

    def test_a_stop_whose_reply_cannot_be_sent_still_stops(self):
        self.start()
        handler = self.servers[0].RequestHandlerClass
        real = handler._send

        def send(this, obj, code=200):
            if obj == {"stopping": True} and not sent:
                sent.append(obj)
                raise ConnectionResetError(10054, "the client hung up")
            return real(this, obj, code)
        sent = []
        with mock.patch.object(handler, "_send", send):
            with contextlib.suppress(OSError, http.client.HTTPException):
                self.post("/stop")
            self.thread.join(5)
        self.assertEqual(sent, [{"stopping": True}])
        self.assertFalse(self.thread.is_alive(), "the holder is still running after an authenticated stop")
        self.assertEqual(self.ended, ["clean"])
        self.assertFalse(self.live.exists())

    def test_a_first_notice_that_cannot_be_written_leaves_nothing_held(self):
        """the reservation, the Saver's lock and the port stayed taken, and a .tmp with the token stayed behind."""
        self.patch()
        self.h.saver.close = mock.Mock()
        res = mock.Mock(notes=[])
        with mock.patch.object(holder.reservation, "Reservation", lambda index: res), \
                mock.patch.object(holder, "replace_file", side_effect=PermissionError(13, "LIVE.json is held by a scanner")):
            with self.assertRaises(PermissionError):            # still an error: whether keep should try again is not decided here
                holder.start(self.args())
        self.assertEqual((res.release.call_count, self.h.saver.close.call_count), (1, 1))
        self.assertEqual([p.name for p in Path(self.tmp.name).glob("LIVE.json*")], [])
        self.assertEqual(self.servers[0].socket.fileno(), -1)                  # the port is given back

    def test_a_refresh_error_that_cannot_be_logged_does_not_end_the_keeper(self):
        self.h.refresh = mock.Mock(side_effect=OSError(28, "No space left on device"))
        self.out.fail = "keeper error"
        self.start(every=0.05)
        end = time.monotonic() + 3
        while self.h.refresh.call_count < 3 and time.monotonic() < end:
            time.sleep(0.02)
        self.assertGreaterEqual(self.h.refresh.call_count, 3, "the keeper thread ended at its first failed tick")
        self.assertIn("No space left", self.h.keeper_error)

    def test_a_stalled_card_is_force_shut_when_the_log_cannot_be_written(self):
        seen = []

        def leave(code):
            seen.append(code)
            threading.Event().wait()                             # the real one does not return
        self.start()
        self.out.fail = "card stalled"
        with mock.patch("os._exit", leave):
            self.h.stalled = lambda *a: (1, 1)
            end = time.monotonic() + 5
            while not seen and time.monotonic() < end:
                time.sleep(0.05)
            self.h.stalled = lambda *a: (0, 0)
        self.assertEqual(seen, [3])
        self.assertFalse(self.live.exists())

def test_only_a_holders_own_old_drafts_are_cleared_beside_the_notice(tmp_path):
    """The loop that clears drafts a killed holder left, run as it is in holder.py on stand-in files: only
    LIVE.json.tmp and LIVE.json.<8 hex>.tmp older than 60 seconds go. Any other name, and any draft 60 seconds old or
    newer, stays. Nothing on disk is touched."""
    import ast
    source = ast.parse((SCRIPTS / "holder.py").read_text(encoding="utf-8"))
    loop = [node for f in ast.walk(source) if isinstance(f, ast.FunctionDef) and f.name == "note"
            for node in ast.walk(f) if isinstance(node, ast.For) and getattr(node.target, "id", "") == "left"]
    assert len(loop) == 1
    names = ["LIVE.json.tmp", "LIVE.json.0123abcd.tmp", "LIVE.json.fedcba98.tmp", "LIVE.json.data.tmp", "LIVE.json.user.tmp",
             "LIVE.jsonx.tmp", "LIVE.json..tmp", "LIVE.json.9abcdef.tmp", "LIVE.json.123456789.tmp", "LIVE.json.ABCDEF01.tmp",
             "LIVE.json.12345678.backup.tmp", "LIVE.json.abcdefgh.tmp"]

    class Entry:
        def __init__(self, name, age):
            self.name, self.age, self.gone = name, age, False

        def stat(self):
            return types.SimpleNamespace(st_mtime=10_000 - self.age)

        def unlink(self):
            self.gone = True
    entries = [Entry(n, age) for n in names for age in (5, 60, 61, 3600)]
    folder = types.SimpleNamespace(glob=lambda pattern: (e for e in entries if fnmatch.fnmatchcase(e.name, pattern)))
    scope = {"d": folder, "time": types.SimpleNamespace(time=lambda: 10_000), "OLD_NOTE_DRAFT": getattr(holder, "OLD_NOTE_DRAFT", None)}
    if scope["OLD_NOTE_DRAFT"] is None:
        scope.pop("OLD_NOTE_DRAFT")
    exec(compile(ast.Module(body=loop, type_ignores=[]), "holder.py", "exec"), scope)
    gone = sorted((e.name, e.age) for e in entries if e.gone)
    print("PROOF_REACHED", flush=True)
    assert gone == sorted((n, age) for n in ("LIVE.json.tmp", "LIVE.json.0123abcd.tmp", "LIVE.json.fedcba98.tmp") for age in (61, 3600))


# `keep` started its worker without -B. lane.py starts `keep` with -B, but that does not carry over to a child, so
# every held lane left scripts/__pycache__ in the skill folder: an installed plugin or a public checkout.
def test_every_python_the_skill_starts_is_told_to_write_no_bytecode(tmp_path, monkeypatch):
    import subprocess as real_subprocess
    started = []
    monkeypatch.setattr(real_subprocess, "run", lambda cmd, **kw: started.append(cmd) or types.SimpleNamespace(returncode=0))
    monkeypatch.setattr(holder, "check_start", lambda child: None)
    monkeypatch.setattr(sys, "argv", ["holder.py", "keep", str(tmp_path), str(tmp_path / "index"), "--model", "m"])
    holder.main()
    assert len(started) == 1 and "-B" in started[0][:started[0].index("start")], started

    scripts = Path(holder.__file__).resolve().parent
    found = []
    for path in sorted([*scripts.glob("*.py"), *(scripts.parents[2] / "benchmarks").glob("*.py")]):
        text = path.read_text(encoding="utf-8")
        starts = list(re.finditer(r"\[\s*sys\.executable\s*,([^\]]{0,120})", text))
        # Every use of the interpreter is such a list, so none can start a child some other way and escape this test.
        assert len(starts) == text.count("sys.executable"), f"{path.name}: sys.executable is used outside a [sys.executable, ...] list"
        for start in starts:
            found.append(path.name)
            assert '"-B"' in start[1] or '"-c"' in start[1], f"{path.name}: {start[0][:80]}"
    assert len(found) >= 4, found
