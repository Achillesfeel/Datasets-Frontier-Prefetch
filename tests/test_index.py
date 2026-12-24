"""Tests for index.py. Offline."""
import collections
import concurrent.futures
import contextlib
import errno
import importlib.util
import io
import json
import os
import queue
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import index
import meaning_packet as mp

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


# Stand-ins beside a copy of index.py: each reports its own load, and together they are enough for a real build run.
STUBS = {
    "embed": """
class Gpu:
    device, chunks = "fake", 0
    def __init__(self, model, max_tokens, token_budget): self.seconds = {"tokenise": 0.0, "card": 0.0}
    def embed(self, texts): return [[0.0] for _ in texts]
""",
    "save": """
class Saver:
    seconds = 0.0
    def __init__(self, out, model, max_tokens):
        self.done, self.known, self.pending = {}, set(), set()
        self.manifest = {"files": 0, "vectors": 0, "shards": []}
    def remove_files(self, gone): pass
    def add(self, hashes, vectors, texts): self.manifest["vectors"] += len(vectors)
    def add_file(self, row): self.manifest["files"] += 1
    def close(self): pass
""",
    "count": "def bind_root(root, out, names): return root",
    "meaning_packet": """
from types import SimpleNamespace
CHUNK, STEP, CODE, MAX_FILE_BYTES = 40, 30, {".py"}, 1000
folder_packet = SimpleNamespace(scan=lambda root, **kw: ([("a.py", 5)],))
code_packet = SimpleNamespace(decode=lambda data: (data.decode(),))
def file_chunks(text): return [(1, 1, text, "h")]
""",
}


def test_status_and_help_load_no_sibling_modules(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, *args], cwd=tmp_path, capture_output=True, text=True, timeout=60)

    shutil.copy(SCRIPTS / "index.py", tmp_path / "index.py")
    for name, body in STUBS.items():
        (tmp_path / f"{name}.py").write_text(f"import sys\nprint('loaded {name}', file=sys.stderr)\n{body}", encoding="utf-8")
    (tmp_path / "index").mkdir()
    (tmp_path / "a.py").write_text("x = 1", encoding="utf-8")
    manifest = {"files": 2, "vectors": 3, "shards": ["a"], "model": "m", "max_tokens": 256}
    (tmp_path / "index" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    shown, helped = run("index.py", "status", "index"), run("index.py", "--help")
    assert shown.returncode == helped.returncode == 0
    assert json.loads(shown.stdout)["vectors"] == 3 and "--token-budget" in helped.stdout
    assert "loaded" not in shown.stderr + helped.stderr
    build = ("index.py", "build", ".", "index", "--model", "m")
    built = run(*build)
    assert built.returncode == 0, built.stderr
    assert "index now holds 1 files and 1 vectors" in built.stdout
    names = run("-c", "import index as i; i.gpu.Gpu, i.save.Saver, i.count.bind_root, i.CHUNK, i.STEP; assert i.file_chunks is i.mp.file_chunks")
    assert names.returncode == 0, names.stderr
    (tmp_path / "embed.py").write_text("raise OSError('bad DLL')", encoding="utf-8")
    broken = run(*build)
    assert broken.returncode == 1 and "Traceback" in broken.stderr


def test_unlistable_folder_refuses_build(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "tree", tmp_path / "idx"
    (root / "shared").mkdir(parents=True)
    out.mkdir()
    (root / "shared" / "a.py").write_text("x = 1\n", encoding="utf-8")
    removed = set()

    class FakeSaver:
        def __init__(self, *args, **kwargs):
            self.done = {"shared/a.py": (6, 1)}
            self.known, self.pending, self.seconds = set(), set(), 0.0
            self.manifest = {"files": 1, "vectors": 0, "shards": []}

        def remove_files(self, rels):
            removed.update(rels)

        def close(self):
            pass

    real_scandir, hits = os.scandir, []

    def flaky_scandir(path="."):
        # The share drops for one listing only: the real scan sees the error, a later re-probe would not.
        if os.path.basename(os.fspath(path)) == "shared" and not hits:
            hits.append(1)
            raise PermissionError(13, "denied", os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(index.count, "bind_root", lambda r, o, names: r)
    monkeypatch.setattr(index.save, "Saver", FakeSaver)
    monkeypatch.setattr(os, "scandir", flaky_scandir)
    a = types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096,
                              seconds=0, readers=1, meter=0)
    code = None
    try:
        index.build(a)
    except SystemExit as exc:
        code = exc.code
    assert hits, "the scan never listed the folder, so the test proved nothing"
    assert removed == set(), "a record for a file that still exists was pruned"
    assert code == 3
    assert "shared" in capsys.readouterr().err


def test_failed_embed_still_closes_saver(tmp_path, monkeypatch):
    root, out = tmp_path / "tree", tmp_path / "idx"
    root.mkdir()
    out.mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (root / name).write_text("".join(f"{name[0]}_{i} = {i}\n" for i in range(20)), encoding="utf-8")

    class FakeGpu:
        device = "fake"

        def __init__(self, *args, **kw):
            self.seconds, self.chunks, self.calls = {"tokenise": 0.0, "card": 0.0}, 0, 0

        def embed(self, texts):
            self.calls += 1
            if self.calls > 1:
                raise RuntimeError("CUDA out of memory")
            return np.ones((len(texts), 8), dtype=np.float32)

    closes = []
    real_close = index.save.Saver.close

    def close(self):
        closes.append(1)
        return real_close(self)

    monkeypatch.setattr(index.gpu, "Gpu", FakeGpu, raising=False)
    monkeypatch.setattr(index.save.Saver, "close", close)
    monkeypatch.setattr(index, "EMBED_AT", 1)
    a = types.SimpleNamespace(root=str(root), index=str(out), model="m", seconds=0, max_tokens=256,
                              token_budget=4096, readers=2, meter=0)
    with pytest.raises(RuntimeError, match="CUDA"):
        index.build(a)
    assert closes == [1], "saver.close() was skipped after the card failed"
    again = index.save.Saver(out, "m", 256)
    assert len(again.done) == 1 and len(again.known) >= 1


def build_runner(tmp_path, monkeypatch):
    """A build over three small files with a stand-in card and saver. Returns (run, names, index folder)."""
    out, names, added = tmp_path / "index", ["good.py", "bad.py", "last.py"], []
    out.mkdir()
    for name in names:
        (tmp_path / name).write_text(name, encoding="utf-8")
    card = types.SimpleNamespace(device="none", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0)
    saver = types.SimpleNamespace(
        done={}, known=set(), pending=set(), seconds=0.0, manifest={"files": 0, "vectors": 0, "shards": []},
        remove_files=lambda gone: None, add_file=lambda row: added.append(row["p"]), close=lambda: None)
    monkeypatch.setattr(index.gpu, "Gpu", lambda *a, **k: card, raising=False)
    monkeypatch.setattr(index.save, "Saver", lambda *a, **k: saver)
    monkeypatch.setattr(index.count, "bind_root", lambda *a, **k: tmp_path)
    monkeypatch.setattr(index.mp.folder_packet, "scan", lambda r, **kw: ([(n, len(n)) for n in names], []))

    def run(step, seconds=0):
        held, error = threading.Event(), None         # held is set only after build has returned
        added.clear()
        monkeypatch.setattr(index, "file_chunks", lambda text: step(text, held) or [])
        try:
            index.build(types.SimpleNamespace(root=str(tmp_path), index=str(out), model="m", max_tokens=256,
                                              token_budget=4096, readers=1, seconds=seconds, meter=0))
        except (ValueError, SystemExit) as exc:
            error = "cannot cut" if "cannot cut" in str(exc) else str(exc)
        held.set()
        return list(added), error
    return run, names, out


def test_build_ends_at_its_seconds_limit_while_starved(tmp_path, monkeypatch, capsys):
    run, names, out = build_runner(tmp_path, monkeypatch)
    assert run(lambda text, held: held.wait(3) and None, seconds=0.2) == ([], None)
    assert capsys.readouterr().out.count("limited by") == 1


def test_build_stops_while_starved_and_next_build_carries_on(tmp_path, monkeypatch):
    run, names, out = build_runner(tmp_path, monkeypatch)

    def stop_late(text, held):
        held.wait(0.3)                                # build is waiting on the empty queue by now
        (out / "STOP").touch()
        held.wait(3)

    assert run(stop_late) == ([], None)
    assert run(lambda text, held: None) == (names, None)


def test_file_that_cannot_be_cut_is_named_and_the_rest_are_kept(tmp_path, monkeypatch, capsys):
    run, names, out = build_runner(tmp_path, monkeypatch)

    def cut_fails(text, held):
        if text == "bad.py":
            raise ValueError("cannot cut")

    assert run(cut_fails) == (["good.py", "last.py"], "cannot cut")
    assert "bad.py" in capsys.readouterr().err


def test_readers_0_is_refused_before_any_build(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(index, "build", lambda a: ran.append("build ran"))
    monkeypatch.setattr(sys, "argv", ["index.py", "build", "r", "i", "--model", "m", "--readers", "0"])
    try:
        index.main()
        code = None
    except SystemExit as exc:
        code = exc.code
    assert (code, ran) == (2, [])


def test_startup_stop_and_meter_clock(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "root", tmp_path / "idx"
    root.mkdir()
    out.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    now, stop_during = [1000.0], [None]
    wall = [int(time.time()) * 10 ** 9]       # whole seconds, so the STOP file's time is kept exactly

    def wall_ns():            # the wall clock follows the faked steps, and every look at it is 1 ms later than the last
        wall[0] += 10 ** 6
        return wall[0] + int(now[0] - 1000) * 10 ** 9

    def write_stop(age):
        (out / "STOP").write_text("", encoding="utf-8")
        os.utime(out / "STOP", ns=(wall_ns() + age * 10 ** 9,) * 2)

    def step(name, seconds, result=None):
        now[0] += seconds
        if stop_during[0] == name:
            write_stop(0)     # dated now: after the process started, before the reader does
        return result

    class Done(dict):
        def get(self, *args):
            return step("to_do", 40)

    class Saver:
        def __init__(self, *args):
            self.done, self.known, self.seconds = Done(), set(), 0.0
            self.manifest = {"files": 0, "vectors": 0, "shards": []}
            step("saver", 5)
        remove_files = staticmethod(lambda rels: step("remove", 20))
        add_file = staticmethod(lambda record: None)
        close = staticmethod(lambda: step("close", 10))

    class Packet:
        CHUNK = property(lambda self: step("import", 0, 40))      # read while index.py loads its modules
        STEP, CODE, MAX_FILE_BYTES = 30, {".py"}, 1 << 20
        file_chunks = staticmethod(lambda text: [])
        code_packet = SimpleNamespace(decode=lambda data: (data.decode(),))
        folder_packet = SimpleNamespace(scan=lambda root, unseen=None: step("scan", 60, ([("a.py", 6)],)))

    card = SimpleNamespace(device="fake", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0)
    monkeypatch.setitem(sys.modules, "embed", SimpleNamespace(Gpu=lambda *a, **k: step("model", 30, card)))
    monkeypatch.setitem(sys.modules, "count", SimpleNamespace(bind_root=lambda root, out, keep: root))
    monkeypatch.setitem(sys.modules, "meaning_packet", Packet())
    monkeypatch.setitem(sys.modules, "save", SimpleNamespace(Saver=Saver))
    monkeypatch.setattr(time, "perf_counter", lambda: now[0])
    monkeypatch.setattr(time, "time_ns", wall_ns)
    monkeypatch.setattr(time, "time", lambda: wall_ns() / 1e9)
    monkeypatch.setattr(sys, "argv", ["index.py", "build", str(root), str(out), "--model", "m", "--meter", "0"])
    for moment, why in (("import", "stopped by the STOP file"), ("saver", "stopped by the STOP file"), (None, "finished")):
        (out / "STOP").unlink(missing_ok=True)
        if moment is None:
            write_stop(-3600)          # left from an earlier run: discarded
        stop_during[0] = moment
        runpy.run_path(str(SCRIPTS / "index.py"), run_name="__main__")
        lines = capsys.readouterr().out.splitlines()
        assert lines[-1].startswith(why), moment
        assert not (out / "STOP").exists()             # honoured or left over, it is used up
        assert lines[-2].split("s files")[0].strip() == "10"      # only the 10 s after the reader started


class FakeSaver:
    def __init__(self, out, model, max_tokens):
        FakeSaver.last = self
        self.done, self.known, self.pending, self.seconds, self.added = {"locked.py": (1, 1)}, set(), set(), 0.0, []
        self.removed = []
        self.manifest = {"files": 1, "vectors": 0, "shards": []}

    def add(self, hashes, vectors, texts):
        pass

    def add_file(self, record):
        self.added.append(record["p"])

    def remove_files(self, rels):
        self.removed.extend(rels)

    def close(self):
        pass


def test_unreadable_file_is_reported(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "tree", tmp_path / "idx"
    root.mkdir()
    out.mkdir()
    for name in ("ok.py", "locked.py"):
        (root / name).write_text("x = 1\n", encoding="utf-8")
    files = [(n, (root / n).stat().st_size) for n in ("ok.py", "locked.py")]
    fake_mp = types.SimpleNamespace(folder_packet=types.SimpleNamespace(scan=lambda r, **kw: (files,)), CODE={".py"}, MAX_FILE_BYTES=10 ** 9,
                                    code_packet=types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"), None)))
    fake_gpu = types.SimpleNamespace(Gpu=lambda model, **kw: types.SimpleNamespace(
        device="fake", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0, embed=lambda texts: []))
    monkeypatch.setattr(index, "mp", fake_mp, raising=False)
    monkeypatch.setattr(index, "gpu", fake_gpu, raising=False)
    monkeypatch.setattr(index, "count", types.SimpleNamespace(bind_root=lambda r, o, names: r), raising=False)
    monkeypatch.setattr(index, "save", types.SimpleNamespace(Saver=FakeSaver), raising=False)
    monkeypatch.setattr(index, "file_chunks", lambda text: [(1, 1, text, "h1")], raising=False)
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "locked.py":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    a = types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096, readers=2, meter=0, seconds=0)
    index.build(a)
    got = capsys.readouterr()
    assert FakeSaver.last.added == ["ok.py"]
    assert "locked.py" not in FakeSaver.last.removed, "a file that is only locked lost its old record"
    assert "could not read locked.py" in got.err
    assert "could not read 1 files" in got.out.strip().splitlines()[-1]


def test_reader_ends_after_stop_with_full_queue(tmp_path, monkeypatch):
    src, out = tmp_path / "src", tmp_path / "idx"
    src.mkdir()
    out.mkdir()
    names = [f"f{i}.py" for i in range(300)]
    for n in names:
        (src / n).write_text(n, encoding="utf-8")
    cut, made, filled = [], [], []

    def file_chunks(text):
        cut.append(text)
        return [(1, 1, text, "h" + text)]

    class Q(queue.Queue):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            made.append(self)

        def get(self, *args, **kw):    # the card is the limiter: wait for a full queue, then ask for a stop
            if not (out / "STOP").exists():
                end = time.monotonic() + 20
                while (len(cut) < len(names) or not self.full()) and time.monotonic() < end:
                    time.sleep(0.01)
                filled.append(len(cut) == len(names) and self.full())
                (out / "STOP").touch()
            return super().get(*args, **kw)

    class Saver:
        def __init__(self, *args):
            self.done, self.known, self.pending, self.seconds = {}, set(), set(), 0.0
            self.manifest = {"files": 0, "vectors": 0, "shards": []}

        add = add_file = remove_files = close = lambda self, *args: None

    card = lambda *args, **kw: types.SimpleNamespace(device="none", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0, embed=lambda texts: texts)
    mp = types.SimpleNamespace(CHUNK=40, STEP=30, file_chunks=file_chunks, CODE={".py"}, MAX_FILE_BYTES=10**6,
                               folder_packet=types.SimpleNamespace(scan=lambda root, **kw: ([(n, len(n)) for n in names],)),
                               code_packet=types.SimpleNamespace(decode=lambda data: (data.decode(),)))
    stubs = {"embed": types.SimpleNamespace(Gpu=card), "save": types.SimpleNamespace(Saver=Saver), "meaning_packet": mp,
             "count": types.SimpleNamespace(bind_root=lambda root, out, names: root)}
    for name, stub in stubs.items():
        monkeypatch.setitem(sys.modules, name, stub)
    spec = importlib.util.spec_from_file_location("index_h106", SCRIPTS / "index.py")
    index = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(index)
    monkeypatch.setattr(index, "queue", types.SimpleNamespace(Queue=Q, Empty=queue.Empty, Full=queue.Full))
    before = set(threading.enumerate())
    index.build(types.SimpleNamespace(root=str(src), index=str(out), model="m", max_tokens=256, token_budget=4096,
                                      readers=4, meter=0, seconds=0))
    extra = [t for t in threading.enumerate() if t not in before]
    for t in extra:
        t.join(timeout=5)
    leaked = [t.name for t in extra if t.is_alive()]
    end = time.monotonic() + 10                    # a thread that draining cannot free must not hang the failing run
    while any(t.is_alive() for t in extra) and time.monotonic() < end:      # let a stuck reader go
        try:
            queue.Queue.get(made[0], timeout=0.1)  # not Q.get: that one waits and makes STOP again
        except queue.Empty:
            pass
    assert filled[:1] == [True], "the stop was asked for before every file was cut and the queue was full"
    assert not leaked, f"threads still alive after build stopped: {leaked}"


NS = types.SimpleNamespace
calls = []


class Saver:
    def __init__(self, *args):
        self.done, self.known, self.pending, self.seconds = {}, set(), set(), 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}

    def add(self, hashes, vectors, texts):
        calls.append(list(hashes))
        if len(calls) == 1:
            signal.raise_signal(signal.SIGINT)      # Ctrl-C while the batch is being handed over
            for _ in range(1000):                   # let the interpreter deliver it here
                pass

    def add_file(self, rec):
        pass

    def remove_files(self, rels):
        pass

    def close(self):
        pass


def fake_gpu(model, **kw):
    return NS(device="fake", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0, embed=lambda texts: [[0.0] for _ in texts])


stubs = {
    "embed": NS(Gpu=fake_gpu),
    "count": NS(bind_root=lambda root, out, names: root),
    "save": NS(Saver=Saver),
    "meaning_packet": NS(CHUNK=40, STEP=30, CODE={".py"}, MAX_FILE_BYTES=10 ** 6,
                         file_chunks=lambda text: [(1, 1, text, "h1")],
                         folder_packet=NS(scan=lambda root, **kw: ([("a.py", 6)],)),
                         code_packet=NS(decode=lambda data: (data.decode(),))),
}


def test_batch_not_added_twice_on_ctrl_c(tmp_path, monkeypatch, capsys):
    if threading.current_thread() is not threading.main_thread():
        raise unittest.SkipTest("a signal handler can only be set from the main thread")
    old = signal.signal(signal.SIGINT, signal.default_int_handler)      # SIGINT can be inherited as ignored
    try:
        hand_over(tmp_path, monkeypatch)
    finally:
        signal.signal(signal.SIGINT, old)
    assert calls == [["h1"]]
    assert capsys.readouterr().out.splitlines()[-1].startswith("stopped by Ctrl-C"), "the Ctrl-C never arrived"


def hand_over(tmp_path, monkeypatch):
    with unittest.mock.patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location("index_h107", SCRIPTS / "index.py")
        index = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(index)
    monkeypatch.setattr(index, "EMBED_AT", 1)
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    calls.clear()
    index.build(NS(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096, seconds=0, readers=1, meter=0))


class CtrlC(str):
    def __format__(self, spec):        # Ctrl-C lands while this chunk's text is being built
        raise KeyboardInterrupt


def test_ctrl_c_keeps_hashes_and_texts_paired(tmp_path, monkeypatch):
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    added = []
    saver = types.SimpleNamespace(
        done={}, known=set(), pending=set(), seconds=0.0, manifest={"files": 0, "vectors": 0, "shards": []},
        remove_files=lambda gone: None, add_file=lambda rec: None, close=lambda: None,
        add=lambda hashes, vectors, texts: added.append((list(hashes), list(vectors), list(texts))))
    card = types.SimpleNamespace(device="fake", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0,
                                 embed=lambda texts: [[0.0]] * len(texts))
    monkeypatch.setattr(index, "save", types.SimpleNamespace(Saver=lambda o, model, max_tokens: saver))
    monkeypatch.setattr(index, "gpu", types.SimpleNamespace(Gpu=lambda model, max_tokens, token_budget: card))
    monkeypatch.setattr(index, "count", types.SimpleNamespace(bind_root=lambda r, o, names: Path(r)))
    monkeypatch.setattr(index, "mp", types.SimpleNamespace(
        CODE={".py"}, MAX_FILE_BYTES=10 ** 9,
        folder_packet=types.SimpleNamespace(scan=lambda r, **kw: ([("a.py", 6)],)),
        code_packet=types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"),))))
    monkeypatch.setattr(index, "file_chunks", lambda text: [(1, 1, "ok", "h1"), (2, 2, CtrlC("bad"), "h2")])
    a = types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096,
                              readers=1, meter=0, seconds=0)
    index.build(a)
    assert added, "the chunk buffered before Ctrl-C must still be saved"
    for hashes, vectors, texts in added:
        assert len(hashes) == len(vectors) == len(texts)
    assert added == [(["h1"], [[0.0]], ["a.py\nok"])]


def test_model_is_built_only_when_files_need_work(tmp_path, monkeypatch):
    root, out = tmp_path / "root", tmp_path / "index"
    root.mkdir()
    out.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    st = (root / "a.py").stat()
    loads, closed, removed = [], [], []
    done = {"a.py": (st.st_size, st.st_mtime_ns), "gone.py": (1, 1)}

    class FakeGpu:
        def __init__(self, model, **kw):
            loads.append(model)
            self.device, self.chunks = "fake", 0
            self.seconds = {"tokenise": 0.0, "card": 0.0}

        def embed(self, texts):
            return [[0.0] for _ in texts]

    def fake_saver(*args):
        return types.SimpleNamespace(
            done=dict(done), known=set(), pending=set(), seconds=0.0,
            manifest={"files": 1, "vectors": 1, "shards": []},
            remove_files=lambda names: removed.append(set(names)),
            add=lambda *x: None, add_file=lambda x: None, close=lambda: closed.append(True))

    monkeypatch.setattr(index.gpu, "Gpu", FakeGpu, raising=False)
    monkeypatch.setattr(index.save, "Saver", fake_saver)
    monkeypatch.setattr(index.count, "bind_root", lambda *args: root)
    monkeypatch.setattr(index.mp.folder_packet, "scan", lambda r, **kw: ([("a.py", st.st_size)], []))
    monkeypatch.setattr(index.mp, "CODE", {".py"})
    a = types.SimpleNamespace(root=str(root), index=str(out), model="model", max_tokens=256,
                              token_budget=4096, readers=1, meter=60, seconds=0)
    index.build(a)
    assert loads == []
    assert removed == [{"gone.py"}] and closed == [True]
    done.clear()
    index.build(a)
    assert loads == ["model"]


def test_stop_skips_queued_files(tmp_path, monkeypatch):
    """A stopped build does not read the rest of the submitted batch."""
    root, out = tmp_path / "src", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    names = [f"f{i}.py" for i in range(40)]
    for name in names:
        (root / name).write_text("x = 1\n", encoding="utf-8")
    release, calls, let_go = threading.Event(), [], []

    def chunks(text):
        calls.append(text)
        if len(calls) > 1:
            let_go.append(release.wait(120))      # hold the second file until the build has stopped
        return []

    saver = types.SimpleNamespace(
        done={}, known=set(), pending=set(), seconds=0.0, manifest={"files": 1, "vectors": 0, "shards": []},
        remove_files=lambda gone: None,
        add_file=lambda row: (out / "STOP").write_text("", encoding="utf-8"),
        close=release.set)        # build calls close after it sets the stop event
    card = types.SimpleNamespace(device="none", chunks=0, seconds={"tokenise": 0.0, "card": 0.0})
    monkeypatch.setattr(index.gpu, "Gpu", lambda *a, **k: card, raising=False)
    monkeypatch.setattr(index.save, "Saver", lambda *a, **k: saver)
    monkeypatch.setattr(index.count, "bind_root", lambda *a, **k: root)
    monkeypatch.setattr(index.mp.folder_packet, "scan", lambda r, **kw: ([(n, (root / n).stat().st_size) for n in names],))
    monkeypatch.setattr(index.mp, "CODE", {".py"})
    monkeypatch.setattr(index, "file_chunks", chunks)
    before = set(threading.enumerate())
    index.build(types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256,
                                      token_budget=4096, seconds=0, readers=1, meter=60))
    for thread in set(threading.enumerate()) - before:
        thread.join(20)
        assert not thread.is_alive()
    assert all(let_go), "the build did not stop in time, so the held file was let go: a slow machine, not the fault"
    assert len(calls) <= 2        # the finished file and at most the one in flight


def run_build(tmp_path, monkeypatch, readers, meter, chunker, names=("a.py",)):
    """Run build in a thread with a fake card and saver. Returns (what it raised, the saver, how many meter lines)."""
    for name in names:
        (tmp_path / name).write_text(f"# {name}\n", encoding="utf-8")
    out = tmp_path / "index"
    out.mkdir(exist_ok=True)
    card = types.SimpleNamespace(device="none", chunks=0, seconds={"tokenise": 0.0, "card": 0.0})
    monkeypatch.setattr(index.gpu, "Gpu", lambda *a, **k: card, raising=False)
    monkeypatch.setattr(index.count, "bind_root", lambda root, *a: root)
    monkeypatch.setattr(index.mp.folder_packet, "scan", lambda root, **kw: ([(name, len(name) + 3) for name in names],))
    lines = []
    monkeypatch.setattr(index.Meter, "line", lambda *a: lines.append(1) or "meter")
    saver = unittest.mock.Mock(done={}, known=set(), pending=set(), seconds=0.0,
                               manifest={"files": 0, "vectors": 0, "shards": []})
    monkeypatch.setattr(index.save, "Saver", lambda *a: saver)
    monkeypatch.setattr(index, "file_chunks", chunker)
    args = types.SimpleNamespace(root=str(tmp_path), index=str(out), model="m", seconds=0, max_tokens=256,
                                 token_budget=4096, readers=readers, meter=meter)
    errors = []

    def target():
        try:
            index.build(args)
        except (Exception, SystemExit) as exc:
            errors.append(exc)

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive(), "build hung after the reader thread failed"
    saver.close.assert_called_once_with()
    return errors, saver, len(lines)


def test_reader_failure_ends_build(tmp_path, monkeypatch):
    """One bad file: the rest is indexed, then exit 1 names it."""
    def chunker(text):
        if "a.py" in text:
            raise RuntimeError("bad chunk")
        return []

    errors, saver, _ = run_build(tmp_path, monkeypatch, 2, 60, chunker, names=("a.py", "b.py", "c.py"))
    assert len(errors) == 1 and isinstance(errors[0], SystemExit) and "bad chunk" in str(errors[0])
    assert str(errors[0]).startswith("1 file(s)")
    assert [call.args[0]["p"] for call in saver.add_file.call_args_list] == ["b.py", "c.py"]      # the good files after it


class ReadErrorFakeSaver:
    def __init__(self, out, model, max_tokens):
        self.done, self.known, self.pending, self.seconds = {}, set(), set(), 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}
        self.files = []

    def remove_files(self, rels): pass
    def add(self, hashes, vectors, texts): pass
    def add_file(self, rec): self.files.append(rec["p"])
    def close(self): pass


class FakeGpu:
    def __init__(self, model, max_tokens, token_budget):
        self.device, self.seconds, self.chunks = "fake", {"tokenise": 0.0, "card": 0.0}, 0

    def embed(self, texts): return [[0.0]] * len(texts)


def test_read_error_is_reported(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    names = ("good.py", "blocked.py", "gone.py")
    for name in names:
        (root / name).write_text("x = 1\n", encoding="utf-8")
    real_read = Path.read_bytes

    def read_bytes(self):          # stands in for a POSIX shell past its open-file limit
        if self.name == "blocked.py":
            raise OSError(errno.EMFILE, "Too many open files")
        if self.name == "gone.py":
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(index, "count", types.SimpleNamespace(bind_root=lambda r, o, pats: r), raising=False)
    monkeypatch.setattr(index, "save", types.SimpleNamespace(Saver=ReadErrorFakeSaver), raising=False)
    monkeypatch.setattr(index, "gpu", types.SimpleNamespace(Gpu=FakeGpu), raising=False)
    monkeypatch.setattr(index, "file_chunks", lambda text: [(1, 1, text, "h")], raising=False)
    monkeypatch.setattr(index, "mp", types.SimpleNamespace(
        CODE={".py"}, MAX_FILE_BYTES=10 ** 9,
        folder_packet=types.SimpleNamespace(scan=lambda r, **kw: ([(n, (root / n).stat().st_size) for n in names],)),
        code_packet=types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"), None))), raising=False)
    index.build(types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096,
                                      readers=2, meter=0, seconds=0))
    captured = capsys.readouterr()
    assert "finished" in captured.out
    assert "blocked.py" in captured.err and "Too many open files" in captured.err
    assert "gone.py" not in captured.err


def test_surrogate_file_name_is_embedded(tmp_path, monkeypatch):
    rel = "caf\udce9.py"                 # what Linux hands Python for the file name b'caf\xe9.py'
    real = tmp_path / "real.py"
    real.write_bytes(b"x = 1\n")
    out = tmp_path / "idx"
    out.mkdir()
    embedded, files = [], []

    class Root:                          # stands for the tree, so the disk here need not accept such a name
        def __truediv__(self, other):
            return real

    class Gpu:
        device, chunks = "stub", 0

        def __init__(self, *args, **kw):
            self.seconds = {"tokenise": 0.0, "card": 0.0}

        def embed(self, texts):          # a tokeniser needs valid UTF-8, as this does
            embedded.extend(t.encode("utf-8") for t in texts)
            return [[0.0]] * len(texts)

    saver = types.SimpleNamespace(seconds=0.0, done={}, known=set(), pending=set(),
                                  manifest={"files": 0, "vectors": 0, "shards": []},
                                  remove_files=lambda gone: None, add=lambda h, v, t: None,
                                  add_file=lambda rec: files.append(rec["p"]), close=lambda: None)
    monkeypatch.setattr(index, "gpu", types.SimpleNamespace(Gpu=Gpu), raising=False)
    monkeypatch.setattr(index, "save", types.SimpleNamespace(Saver=lambda *args: saver), raising=False)
    monkeypatch.setattr(index, "count", types.SimpleNamespace(bind_root=lambda root, out, names: Root()), raising=False)
    monkeypatch.setattr(index, "mp", types.SimpleNamespace(
        CODE={".py"}, MAX_FILE_BYTES=10 ** 6,
        folder_packet=types.SimpleNamespace(scan=lambda root, **kw: ([(rel, 6)],)),
        code_packet=types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"),))), raising=False)
    monkeypatch.setattr(index, "file_chunks", lambda text: [(1, 1, text, "h1")], raising=False)
    monkeypatch.setattr(index, "to_do", lambda root, texts, done: [r for r, _ in texts])
    a = types.SimpleNamespace(root=str(tmp_path), index=str(out), model="m", max_tokens=256,
                              token_budget=4096, readers=1, seconds=0, meter=0)
    index.build(a)                       # before the fix: UnicodeEncodeError from embed()
    assert files == [rel]                # the index still records the real name
    assert embedded == [b"caf?.py\nx = 1\n"]


CHILD = '''
import json, signal, sys, types
from pathlib import Path
scripts, work, name, mode = sys.argv[1:]
if not hasattr(signal, "SIGHUP"):
    signal.SIGHUP = signal.SIGBREAK      # Windows has no SIGHUP: another real signal stands in for it
sig = getattr(signal, name)
signal.signal(sig, signal.SIG_IGN if mode == "ignored" else signal.SIG_DFL)
if mode == "plain":
    signal.raise_signal(sig)
saved = {"chunks": [], "files": []}
class Known(set):
    def __contains__(self, h):           # asked by the main loop just before a chunk is buffered
        if mode in ("loop", "ignored"): signal.raise_signal(sig)
        return False
class Saver:
    done, known, seconds, manifest = {}, Known(), 0.0, {"files": 0, "vectors": 0, "shards": []}
    def __init__(self, *args): pass
    def remove_files(self, rels):
        if mode == "early": signal.raise_signal(sig)
    def add(self, hashes, vecs, bodies):
        if mode == "broken": raise RuntimeError("disk full")
        saved["chunks"] += hashes
    def add_file(self, rec): saved["files"].append(rec["p"])
    def close(self): Path(work, "saved.json").write_text(json.dumps(saved))
NS = types.SimpleNamespace
sys.modules["embed"] = NS(Gpu=lambda *a, **k: NS(device="fake", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0, embed=list))
sys.modules["count"] = NS(bind_root=lambda root, out, names: root)
sys.modules["save"] = NS(Saver=Saver)
sys.modules["meaning_packet"] = NS(CHUNK=40, STEP=30, CODE={".py"}, MAX_FILE_BYTES=1000, file_chunks=lambda t: [(1, 1, t, t)],
    folder_packet=NS(scan=lambda root, unseen: ([("a.py", 1), ("b.py", 1)], None)), code_packet=NS(decode=lambda d: (d.decode(), None)))
sys.path.insert(0, scripts)
import index
for n in "ab": Path(work, n + ".py").write_text(n)
try:
    index.build(NS(root=work, index=work, model="m", max_tokens=256, token_budget=4096, readers=1, meter=0, seconds=0))
except RuntimeError:
    print("restored", signal.getsignal(sig) == signal.SIG_DFL)
'''


def test_signals_save_the_index_first(tmp_path):
    def run(name, mode):
        work = tmp_path / (name + mode)
        work.mkdir()
        p = subprocess.run([sys.executable, "-c", CHILD, str(SCRIPTS), str(work), name, mode], capture_output=True, text=True, timeout=60)
        f = work / "saved.json"
        return p.returncode, p.stdout, json.loads(f.read_text()) if f.exists() else None

    for name in ("SIGTERM", "SIGHUP"):
        killed = run(name, "plain")[0]
        for mode, chunks, files in (("loop", ["a"], ["a.py"]), ("early", [], [])):
            code, text, saved = run(name, mode)
            assert saved == {"chunks": chunks, "files": files}, f"{name} ({mode}) killed the build before it saved"
            assert "stopped by SIG" in text and code == killed != 0      # still ends by the signal
        code, text, saved = run(name, "ignored")
        assert code == 0 and "finished |" in text and saved["chunks"] == ["a", "b"]
        assert "restored True" in run(name, "broken")[1]


def fake_model(folder):
    (folder / "onnx").mkdir(parents=True, exist_ok=True)
    (folder / "onnx" / "model.onnx").write_bytes(b"")
    (folder / "tokenizer.json").write_text("{}", encoding="utf-8")
    return folder


class StandIn:
    """Takes the place of meaning_packet.Embedder: scores by the word 'datetime'."""
    made = []

    def __init__(self, given, device, batch=16, pool="cls"):
        self.given, self.device, self.pool, self.fell_back = given, device, pool, False
        StandIn.made.append((given, pool))

    def embed(self, texts):
        return [Vec(1.0 if "datetime" in t else 0.0) for t in texts]


class Vec:
    def __init__(self, x):
        self.x = x

    def __matmul__(self, other):
        return self.x * other.x

    def __float__(self):
        return float(self.x)


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = mp.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue()


class TwoModelsByDefault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.cache, self.lab = base / "cache", base / "lab"
        self.cache.mkdir()
        self.lab.mkdir()
        self.root, self.reports, self.out = base / "proj", base / "reports", base / "packets"
        (self.root / "app").mkdir(parents=True)
        (self.root / "app" / "dates.py").write_text("import datetime\n\ndef day(t):\n    return datetime.date.fromisoformat(t)\n", encoding="utf-8")
        self.reports.mkdir()
        (self.reports / "a.md").write_text("A bad day string is not rejected.\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != mp.MODEL_ENV}
        self.patches = [unittest.mock.patch.object(mp, "MODEL_PLACES", (self.cache, self.lab)),
                        unittest.mock.patch.dict(os.environ, env, clear=True)]
        for p in self.patches:
            p.start()
        StandIn.made = []

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def build(self, *extra):
        with unittest.mock.patch.object(mp, "Embedder", StandIn), \
             unittest.mock.patch.object(mp, "fastest", return_value=("cpu", {})), \
             unittest.mock.patch.object(mp, "missing_parts", side_effect=lambda g=None: [] if g and Path(g).is_dir() else [f"a model in {g}"]):
            code, out = run("--root", str(self.root), "--reports-dir", str(self.reports), "--out-dir", str(self.out), *extra)
        return code, json.loads(out)[0]

    def test_both_of_his_models_when_both_are_installed(self):
        bge = fake_model(self.cache / "bge-small-en-v1.5")
        jina = fake_model(self.lab / "jina-embeddings-v2-base-code")
        self.assertEqual(mp.default_models(), [(str(bge), "cls"), (str(jina), "mean")])

    def test_the_short_folder_names_from_the_reference_page_count_too(self):
        bge = fake_model(self.lab / "bge-small")
        jina = fake_model(self.lab / "jina-code")
        self.assertEqual(mp.default_models(), [(str(bge), "cls"), (str(jina), "mean")])

    def test_one_model_when_only_one_is_installed(self):
        jina = fake_model(self.cache / "jina-embeddings-v2-base-code")
        self.assertEqual(mp.default_models(), [(str(jina), "mean")])

    def test_no_model_means_the_old_single_default(self):
        self.assertEqual(mp.default_models(), [(None, "cls")])

    def test_the_model_variable_still_wins(self):
        fake_model(self.cache / "bge-small-en-v1.5")
        fake_model(self.cache / "jina-embeddings-v2-base-code")
        with unittest.mock.patch.dict(os.environ, {mp.MODEL_ENV: "X:/mine"}):
            self.assertEqual(mp.default_models(), [("X:/mine", "cls")])

    def test_a_build_with_no_model_dir_merges_both(self):
        fake_model(self.cache / "bge-small-en-v1.5")
        fake_model(self.cache / "jina-embeddings-v2-base-code")
        code, row = self.build()
        self.assertEqual((code, row["method"], row["models"]), (0, "keywords+meaning", 2))
        self.assertEqual([pool for _, pool in StandIn.made], ["cls", "mean"])

    def test_one_model_missing_keeps_the_other(self):
        bge = fake_model(self.cache / "bge-small-en-v1.5")
        code, row = self.build("--model-dir", str(bge), "--model-dir", str(self.cache / "nothing-here") + "@mean")
        self.assertEqual((code, row["method"], row["models"]), (0, "keywords+meaning", 1))
        self.assertNotIn("keywords only", row.get("note", ""))
        self.assertIn("nothing-here", row["note"])

    def test_no_model_at_all_is_keywords_without_an_error(self):
        code, row = self.build()
        self.assertEqual((code, row["ok"], row["method"], row["models"]), (0, True, "keywords", 0))
        self.assertIn("keywords only", row["note"])

    def test_probe_says_which_models_it_will_use(self):
        bge = fake_model(self.cache / "bge-small-en-v1.5")
        jina = fake_model(self.cache / "jina-embeddings-v2-base-code")
        with unittest.mock.patch.object(mp, "missing_parts", return_value=[]), \
             unittest.mock.patch.object(mp, "fastest", return_value=("cpu", {"cpu": 1.0})):
            code, out = run("--probe")
        got = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(len(got), 2)
        for one in got:
            self.assertEqual(one["will_use"], [f"{bge} (cls)", f"{jina} (mean)"])

    def test_probe_with_no_model_says_keywords(self):
        with unittest.mock.patch.object(mp, "missing_parts", return_value=["onnxruntime"]):
            code, out = run("--probe")
        got = json.loads(out)
        self.assertEqual((code, got["method"], got["will_use"]), (0, "keywords", "keywords only"))


class LengthBuckets(unittest.TestCase):
    def test_each_chunk_goes_to_the_smallest_bucket_that_holds_it(self):
        groups = mp.plan([3, 64, 65, 200, 512, 300], budget=8192)
        self.assertEqual({length: sorted(i for b in groups if b[0] == length for i in b[1]) for length, _ in groups},
                         {64: [0, 1], 128: [2], 256: [3], 512: [4, 5]})

    def test_rows_in_a_batch_are_the_budget_over_the_length(self):
        groups = mp.plan([500] * 40 + [10] * 200, budget=8192)
        self.assertEqual(sorted(len(rows) for length, rows in groups if length == 512), [8, 16, 16])
        self.assertEqual(sorted(len(rows) for length, rows in groups if length == 64), [72, 128])

    def test_batch_sixteen_at_512_tokens_is_his_best_budget(self):
        self.assertEqual(mp.budget_for(16), 8192)
        self.assertEqual(mp.budget_for(mp.DEFAULT_BATCH), 8192)


@unittest.skipIf(mp.missing_parts(str(mp.DEFAULT_MODEL)), "needs numpy, onnxruntime, tokenizers and a model in ~/.cache/prefetch")
class BucketsGiveTheSameVectors(unittest.TestCase):
    def test_bucketed_vectors_match_full_padding(self):
        import numpy as np
        texts = ["def f(x):\n    return x + 1\n", "import datetime\n" * 60, "a short line"]
        e = mp.Embedder(str(mp.DEFAULT_MODEL), "cpu", 4, "cls")
        got = np.asarray(e.embed(texts), dtype=np.float32)
        e.tok.enable_padding(length=mp.MAX_TOKENS)
        enc = e.tok.encode_batch(texts)
        feed = {"input_ids": np.array([x.ids for x in enc], dtype=np.int64),
                "attention_mask": np.array([x.attention_mask for x in enc], dtype=np.int64)}
        feed["token_type_ids"] = np.zeros_like(feed["input_ids"])
        hidden = e.sess.run(None, {k: v for k, v in feed.items() if k in e.inputs})[0][:, 0, :]
        want = hidden / np.linalg.norm(hidden, axis=1, keepdims=True)
        self.assertGreater(float(np.min((got * want).sum(1))), 0.999)


class IndexBudget(unittest.TestCase):
    def parsed(self, *argv):
        got = {}
        with unittest.mock.patch.object(index, "build", side_effect=lambda a: got.update(vars(a))), \
             unittest.mock.patch.object(sys, "argv", ["index.py", "build", "R", "I", "--model", "M", *argv]):
            index.main()
        return got

    def test_budget_follows_the_token_limit(self):
        self.assertEqual([index.default_budget(n) for n in (128, 256, 512)], [4096, 4096, 8192])

    def test_default_is_4096_at_256_and_8192_at_512(self):
        self.assertEqual(self.parsed()["token_budget"], 4096)
        self.assertEqual(self.parsed("--max-tokens", "512")["token_budget"], 8192)

    def test_a_given_budget_is_kept(self):
        self.assertEqual(self.parsed("--token-budget", "16384")["token_budget"], 16384)

    def test_readers_and_meter_flags(self):
        got = self.parsed()
        self.assertEqual((got["readers"], got["meter"]), (16, 10))
        got = self.parsed("--readers", "4", "--meter", "30")
        self.assertEqual((got["readers"], got["meter"]), (4, 30))


class ModelPlacesBelongToNoOneMachine(unittest.TestCase):
    """The places searched for a default model: the user's own cache, plus any the user names. No path
    of one PC is written into the script."""

    def places(self, extra):
        code = "import json, meaning_packet as mp; print(json.dumps([str(p) for p in mp.MODEL_PLACES]))"
        env = {k: v for k, v in os.environ.items() if k != "PREFETCH_MODEL_PLACES"}
        env.update(extra)
        done = subprocess.run([sys.executable, "-c", code], cwd=str(SCRIPTS), env=env,
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout)

    def test_the_only_default_place_is_the_users_own_cache(self):
        self.assertEqual(self.places({}), [str(Path.home() / ".cache" / "prefetch")])

    def test_more_places_come_from_the_environment_in_order(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            got = self.places({"PREFETCH_MODEL_PLACES": a + os.pathsep + b})
            self.assertEqual(got[1:], [str(Path(a)), str(Path(b))])


class ToDoTests(unittest.TestCase):
    def test_file_is_redone_when_size_or_modified_time_changed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name in ("same.py", "touched.py", "grown.py", "new.py"):
                (root / name).write_text("x = 1\n", encoding="utf-8")
            st = {n: (root / n).stat() for n in ("same.py", "touched.py", "grown.py")}
            done = {n: (s.st_size, s.st_mtime_ns) for n, s in st.items()}
            os.utime(root / "touched.py", ns=(st["touched.py"].st_atime_ns, st["touched.py"].st_mtime_ns + 5_000_000_000))
            done["grown.py"] = (st["grown.py"].st_size + 1, st["grown.py"].st_mtime_ns)
            texts = [(n, (root / n).stat().st_size) for n in ("same.py", "touched.py", "grown.py", "new.py")]
            self.assertEqual(index.to_do(root, texts, done), ["touched.py", "grown.py", "new.py"])

    def test_index_uses_the_one_chunker(self):
        self.assertIs(index.file_chunks, index.mp.file_chunks)
        text = "".join(f"line {i}" + chr(10) for i in range(1, 76))
        self.assertEqual([c[:2] for c in index.file_chunks(text)], [(1, 40), (31, 70), (61, 75)])


class FullDiskFakeGpu:
    device = "fake"
    chunks = 0
    load_error = None
    embed_error = None

    def __init__(self, *args, **kwargs):
        if self.load_error:
            raise self.load_error
        self.seconds = {"tokenise": 0.0, "card": 0.0}

    def embed(self, bodies):
        if self.embed_error:
            raise self.embed_error
        return [[0.0] for _ in bodies]


class FullDiskFakeSaver:
    add_error = None
    remove_error = None
    closed = 0

    def __init__(self, *args, **kwargs):
        self.done = {}
        self.known = set()
        self.seconds = 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}

    def remove_files(self, names):
        if self.remove_error:
            raise self.remove_error

    def add(self, hashes, vecs, bodies):
        if self.add_error:
            raise self.add_error
        self.known.update(hashes)

    def add_file(self, record):
        self.manifest["files"] += 1

    def close(self):
        type(self).closed += 1


@pytest.fixture
def run_full_disk(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    source = root / "a.py"
    source.write_bytes(b"x = 1\n")

    class Gpu(FullDiskFakeGpu):
        pass

    class Saver(FullDiskFakeSaver):
        pass

    def go(unlisted=(), **errors):
        for name, error in errors.items():
            monkeypatch.setattr(Gpu if name in ("load_error", "embed_error") else Saver, name, error)

        def scan(folder, unseen=None):
            unseen.extend(unlisted)
            return ([("a.py", source.stat().st_size)],)

        monkeypatch.setattr(index.mp.folder_packet, "scan", scan)
        monkeypatch.setattr(index.count, "bind_root", lambda folder, *args: Path(folder))
        monkeypatch.setattr(index.gpu, "Gpu", Gpu)
        monkeypatch.setattr(index.save, "Saver", Saver)
        monkeypatch.setattr(index, "file_chunks", lambda text: [(0, 1, "x = 1", "hash1")])
        monkeypatch.setattr(sys, "argv", ["index.py", "build", str(root), str(out), "--model", "fake", "--meter", "0"])
        code = 0
        try:
            index.main()
        except SystemExit as exc:
            code = exc.code
        return code, capsys.readouterr().err, Saver

    return go


def check_failed_line(code, err, reason):
    assert code == 1
    assert "usage:" not in err
    assert len(err.splitlines()) == 1
    assert reason in err
    assert "saved" in err


def test_full_disk_during_build_exits_1(run_full_disk):
    code, err, saver = run_full_disk(add_error=OSError(errno.ENOSPC, "No space left on device"))
    check_failed_line(code, err, "No space left on device")
    assert saver.closed == 1


@pytest.mark.parametrize("error", [OSError("card went\naway"), ValueError("card went\naway")])
def test_card_error_during_build_exits_1(run_full_disk, error):
    code, err, saver = run_full_disk(embed_error=error)
    check_failed_line(code, err, "card went away")
    assert saver.closed == 1


def test_failure_while_removing_old_files_exits_1(run_full_disk):
    code, err, _ = run_full_disk(remove_error=OSError("disk gone"))
    check_failed_line(code, err, "disk gone")


def test_fault_before_indexing_still_exits_2(run_full_disk):
    code, err, _ = run_full_disk(load_error=OSError("no such model"))
    assert code == 2
    assert "usage:" in err
    assert "no such model" in err


def test_unlisted_folder_still_exits_3(run_full_disk):
    code, err, _ = run_full_disk(unlisted=["locked"])
    assert code == index.UNSEEN_EXIT == 3
    assert "build refused" in err


def test_good_build_still_succeeds(run_full_disk):
    code, err, saver = run_full_disk()
    assert code == 0
    assert err == ""
    assert saver.closed == 1


class SummaryFakeGpu:
    def __init__(self, *args, **kwargs):
        self.device = "fake"
        self.seconds = {"tokenise": 0.0, "card": 0.0}
        self.chunks = 0

    def embed(self, bodies):
        self.chunks += len(bodies)
        return [[0.0] for _ in bodies]


class SummaryFakeSaver:
    def __init__(self, *args):
        self.done = {}
        self.known = set()
        self.seconds = 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}

    def remove_files(self, names):
        pass

    def add(self, hashes, vecs, bodies):
        self.known.update(hashes)
        self.manifest["vectors"] += len(hashes)

    def add_file(self, record):
        self.manifest["files"] += 1

    def close(self):
        pass


def fake_scan(root, unseen):
    return ([(p.name, p.stat().st_size) for p in sorted(Path(root).iterdir())],)


@pytest.fixture
def index_summary(monkeypatch):
    """The script with small stand-ins for its neighbours, so no model or card is needed."""
    embed = types.ModuleType("embed")
    embed.Gpu = SummaryFakeGpu
    count = types.ModuleType("count")
    count.bind_root = lambda root, out, names: Path(root)
    save = types.ModuleType("save")
    save.Saver = SummaryFakeSaver
    mp = types.ModuleType("meaning_packet")
    mp.CHUNK, mp.STEP = 1, 1
    mp.CODE = {".txt"}
    mp.MAX_FILE_BYTES = 1_000_000
    mp.file_chunks = lambda text: [(0, 1, text, "hash of " + text)]
    mp.folder_packet = types.SimpleNamespace(scan=fake_scan, printable=str)
    mp.code_packet = types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"),))
    for module in (embed, count, save, mp):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.delitem(sys.modules, "index", raising=False)
    import index as script
    yield script
    sys.modules.pop("index", None)


@pytest.fixture
def run_summary(index_summary, monkeypatch, tmp_path):
    root, out = tmp_path / "root", tmp_path / "index"
    root.mkdir()
    out.mkdir()
    (root / "good.txt").write_bytes(b"good")
    monkeypatch.setattr(sys, "argv", ["index.py", "build", str(root), str(out), "--model", "fake", "--meter", "0"])
    return root, index_summary.main


def check_summary_then_exit(stopped, captured, error_name):
    assert isinstance(stopped.value.code, str)  # Python prints a text code and exits 1
    assert "1 file(s) could not be indexed" in stopped.value.code
    assert error_name in stopped.value.code
    assert "limited by" in captured.out
    assert "finished | index now holds 1 files" in captured.out
    assert "usage:" not in captured.err


def test_undecodable_file_is_reported_after_the_summary(run_summary, capsys):
    root, main = run_summary
    (root / "bad.txt").write_bytes(b"\xff")
    with pytest.raises(SystemExit) as stopped:
        main()
    check_summary_then_exit(stopped, capsys.readouterr(), "UnicodeDecodeError")


def test_other_file_error_is_reported_after_the_summary(run_summary, index_summary, monkeypatch, capsys):
    root, main = run_summary
    (root / "bad.txt").write_bytes(b"bad")
    chunks = index_summary.file_chunks

    def cut(text):
        if text == "bad":
            raise RuntimeError("cannot cut")
        return chunks(text)

    monkeypatch.setattr(index_summary, "file_chunks", cut)
    with pytest.raises(SystemExit) as stopped:
        main()
    check_summary_then_exit(stopped, capsys.readouterr(), "RuntimeError")


def test_reader_crash_still_raises_its_own_error(run_summary, monkeypatch, capsys):
    def no_pool(*args, **kwargs):
        raise RuntimeError("no threads")

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", no_pool)
    with pytest.raises(RuntimeError, match="no threads"):
        run_summary[1]()
    assert "finished |" not in capsys.readouterr().out


def test_clean_build_returns_normally(run_summary, capsys):
    run_summary[1]()
    assert "finished | index now holds 1 files" in capsys.readouterr().out


def test_help_says_how_to_turn_the_meter_off(index_summary, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["index.py", "build", "--help"])
    with pytest.raises(SystemExit) as stopped:
        index_summary.main()
    assert stopped.value.code == 0
    assert "0 turns it off" in " ".join(capsys.readouterr().out.split())
    assert "0 turns it off" in index_summary.__doc__


class StopFileFakeGpu:
    device = "fake"
    chunks = 0
    load_error = None
    made = 0

    def __init__(self, *args, **kwargs):
        type(self).made += 1
        if self.load_error:
            raise self.load_error
        self.seconds = {"tokenise": 0.0, "card": 0.0}

    def embed(self, bodies):
        return [[0.0] for _ in bodies]


class StopFileFakeSaver:
    remove_error = None
    in_add = None             # called inside add, where Ctrl-C is held back
    closed = 0

    def __init__(self, *args, **kwargs):
        self.done = {}
        self.known = set()
        self.seconds = 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}

    def remove_files(self, names):
        if self.remove_error:
            raise self.remove_error

    def add(self, hashes, vecs, bodies):
        if self.in_add:
            type(self).in_add()
        self.known.update(hashes)

    def add_file(self, record):
        self.manifest["files"] += 1

    def close(self):
        type(self).closed += 1


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A root with one file, an index folder, and a build with a fake card and a fake saver."""
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    source = root / "a.py"
    source.write_bytes(b"x = 1\n")

    class Gpu(StopFileFakeGpu):
        pass

    class Saver(StopFileFakeSaver):
        pass

    def scan(folder, unseen=None):
        if Gpu.scan_error:
            raise Gpu.scan_error
        return ([("a.py", source.stat().st_size)],)

    Gpu.scan_error = None
    monkeypatch.setattr(index.mp.folder_packet, "scan", scan)
    monkeypatch.setattr(index.count, "bind_root", lambda folder, *args: Path(folder))
    monkeypatch.setattr(index.gpu, "Gpu", Gpu)
    monkeypatch.setattr(index.save, "Saver", Saver)
    monkeypatch.setattr(index, "file_chunks", lambda text: [(0, 1, "x = 1", "hash1")])
    return types.SimpleNamespace(root=root, out=out, Gpu=Gpu, Saver=Saver, patch=monkeypatch)


def args(tree, **more):
    given = dict(root=str(tree.root), index=str(tree.out), model="fake", max_tokens=256, token_budget=4096,
                 readers=1, meter=0, seconds=0)
    return types.SimpleNamespace(**{**given, **more})


def run_main(tree, *options):
    tree.patch.setattr(sys, "argv", ["index.py", "build", str(tree.root), str(tree.out), "--model", "fake", "--meter", "0", *options])
    try:
        index.main()
    except SystemExit as exc:
        return exc.code
    return 0


def stop_made(tree, started, seconds_before):
    stop = tree.out / "STOP"
    stop.write_bytes(b"")
    made = started - int(seconds_before * 1e9)
    os.utime(stop, ns=(made, made))
    return stop


def test_stop_whose_time_was_rounded_down_still_stops_this_build(tree, capsys):
    """FAT and exFAT keep 2-second times, so a STOP made while the modules load can read as older than the start."""
    started = time.time_ns() // 2_000_000_000 * 2_000_000_000 + 1_500_000_000
    stop = stop_made(tree, started, 1.5)             # so its time is a whole 2 seconds, as such a disk keeps it
    index.build(args(tree, started=started))
    got = capsys.readouterr()
    assert "stopped by the STOP file" in got.out
    assert "removed a STOP file" not in got.err
    assert not stop.exists()


def test_stop_from_well_before_the_start_is_still_removed(tree, capsys):
    """The other side of the allowance must not make an old STOP stop a fresh build."""
    started = time.time_ns()
    stop = stop_made(tree, started, 30)
    index.build(args(tree, started=started))
    got = capsys.readouterr()
    assert "removed a STOP file made before this build started" in got.err
    assert "finished" in got.out and not stop.exists()


def test_old_stop_that_cannot_be_removed_does_not_crash_the_build(tree, capsys):
    """a STOP that is a folder (or read-only, or open elsewhere on Windows) cannot be unlinked."""
    (tree.out / "STOP").mkdir()
    code = run_main(tree)
    got = capsys.readouterr()
    assert code == 0, got.err
    assert "usage:" not in got.err
    assert "could not remove" in got.err and "STOP" in got.err
    assert "stopped by the STOP file" in got.out
    assert tree.Saver.closed == 1


@pytest.mark.parametrize("fault", ["remove_error", "load_error", "scan_error"])
def test_saver_is_closed_when_the_build_fails_before_the_main_loop(tree, capsys, fault):
    """the scan, loading the model and removing old records ran outside any try, so the saver stayed open."""
    tree.patch.setattr(tree.Gpu if fault != "remove_error" else tree.Saver, fault, OSError("disk gone"))
    code = run_main(tree)
    err = capsys.readouterr().err
    assert "disk gone" in err
    assert code == (1 if fault == "remove_error" else 2)      # which report it gets is unchanged
    assert tree.Saver.closed == 1


def test_refused_build_closes_the_saver_once(tree, capsys):
    """The unseen path closed the saver by hand; under the new try it must still be closed exactly once."""
    tree.patch.setattr(index.mp.folder_packet, "scan", lambda folder, unseen=None: (unseen.append("locked"), [])[1:])
    assert run_main(tree) == index.UNSEEN_EXIT
    assert "build refused" in capsys.readouterr().err
    assert tree.Saver.closed == 1


def test_held_ctrl_c_is_delivered_when_the_handler_is_the_default(tree, capsys):
    """with SIG_DFL in force, a Ctrl-C that arrived while a batch was saved was dropped without a word."""
    raised = []
    tree.patch.setattr(index.signal, "raise_signal", raised.append)      # the real one would end the test run
    tree.patch.setattr(tree.Saver, "in_add", lambda: signal.getsignal(signal.SIGINT)(signal.SIGINT, None))
    old = signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        index.build(args(tree))
        after = signal.getsignal(signal.SIGINT)
    finally:
        signal.signal(signal.SIGINT, old)
    assert raised == [signal.SIGINT]
    assert after == signal.SIG_DFL                # put back before the signal is delivered


def test_held_ctrl_c_stays_dropped_when_it_is_ignored(tree, capsys):
    """SIG_IGN means the caller wants no Ctrl-C at all: nothing is raised for it."""
    raised = []
    tree.patch.setattr(index.signal, "raise_signal", raised.append)
    tree.patch.setattr(tree.Saver, "in_add", lambda: signal.getsignal(signal.SIGINT)(signal.SIGINT, None))
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        index.build(args(tree))
    finally:
        signal.signal(signal.SIGINT, old)
    assert raised == []
    assert "finished" in capsys.readouterr().out


def test_status_counts_a_file_that_vanished_as_nothing(tmp_path, monkeypatch, capsys):
    """a build renames its .tmp files; one listed and then gone before stat() ended status with an error."""
    manifest = {"files": 2, "vectors": 3, "shards": [1], "model": "m", "max_tokens": 256}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "vectors-00001.npy").write_bytes(b"x" * 200_000)
    going = tmp_path / "vectors-00002.npy.tmp"
    going.write_bytes(b"y" * 100_000)
    is_file = Path.is_file

    def renamed_after_the_look(self):
        found = is_file(self)
        if found and self.name == going.name:
            os.unlink(self)                       # the build renamed it between is_file() and stat()
        return found

    monkeypatch.setattr(Path, "is_file", renamed_after_the_look)
    monkeypatch.setattr(sys, "argv", ["index.py", "status", str(tmp_path)])
    code = 0
    try:
        index.main()
    except SystemExit as exc:
        code = exc.code
    got = capsys.readouterr()
    assert code == 0, got.err
    assert not going.exists()                     # the race did happen
    shown = json.loads(got.out)
    assert shown["vectors"] == 3 and shown["index_mb"] == 0.2


@pytest.mark.parametrize("options", [("--token-budget", "-1"), ("--max-tokens", "0"), ("--max-tokens", "-5"),
                                     ("--seconds", "-1"), ("--meter", "-1")])
def test_limits_below_their_range_are_refused_before_the_build(tree, capsys, options):
    """only --readers was checked, so a negative limit went into the build."""
    code = run_main(tree, *options)
    err = capsys.readouterr().err
    assert code == 2
    assert "usage:" in err and options[0] in err
    assert tree.Gpu.made == 0 and tree.Saver.closed == 0      # nothing was opened


@pytest.mark.parametrize("options", [("--seconds", "0"), ("--meter", "0"), ("--max-tokens", "1"), ("--token-budget", "0"),
                                     ("--token-budget", "128")])
def test_limits_at_the_edge_of_their_range_still_build(tree, capsys, options):
    """A budget under the token limit worked before (one text in a call) and still does."""
    assert run_main(tree, *options) == 0
    assert "finished" in capsys.readouterr().out


def test_empty_root_keeps_every_file_and_vector(tmp_path, monkeypatch, capsys):
    """a root that lists as empty is refused, so the index still holds its files, and nothing is embedded again
    when they are back."""
    np = pytest.importorskip("numpy")
    root, away, out = tmp_path / "root", tmp_path / "away", tmp_path / "out"
    root.mkdir()
    (root / "a.py").write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
    embedded = []

    class Gpu(StopFileFakeGpu):
        def embed(self, bodies):
            embedded.extend(bodies)
            return np.zeros((len(bodies), 4), dtype=np.float32)

    monkeypatch.setattr(index.gpu, "Gpu", Gpu)
    given = dict(root=str(root), index=str(out), model="fake", max_tokens=256, token_budget=4096, readers=1, meter=0, seconds=0)
    index.build(types.SimpleNamespace(**given))
    first = len(embedded)
    assert first > 0
    root.rename(away)
    root.mkdir()                                  # the bare mount point: it lists, and it is empty
    with pytest.raises(SystemExit) as refused:
        index.build(types.SimpleNamespace(**given))
    assert refused.value.code == index.UNSEEN_EXIT
    empty = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    root.rmdir()
    away.rename(root)
    index.build(types.SimpleNamespace(**given))
    back = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert empty["files"] == 1 and empty["vectors"] == first
    assert back["files"] == 1 and len(embedded) == first          # read again, embedded never again


def test_a_reader_that_cannot_start_ends_the_build_with_its_own_error(tmp_path, monkeypatch):
    """index.py's main refuses --readers 0; a caller of build gets the pool's error, not a build that waits forever."""
    errors, saver, _ = run_build(tmp_path, monkeypatch, 0, 60, lambda text: [])
    assert [type(e) for e in errors] == [ValueError]
    assert "max_workers" in str(errors[0])      # the reader's pool said it, not some other part of build
    assert saver.add_file.call_count == 0


def test_meter_zero_prints_no_ticker_lines(tmp_path, monkeypatch):
    errors, saver, lines = run_build(tmp_path, monkeypatch, 2, 0, lambda text: [])
    assert errors == [] and saver.add_file.call_count == 1
    assert lines == 1       # only the closing line, none from the ticker


def test_meter_lines_are_counted_at_all(tmp_path, monkeypatch):
    """The check above would pass on a counter that never counts: with a meter, a slow file gets ticker lines."""
    import time
    errors, _, lines = run_build(tmp_path, monkeypatch, 2, 0.01, lambda text: time.sleep(0.3) or [])
    assert errors == [] and lines > 2


class TimedGpu:
    """Stands in for the card: each call costs what `cost` says for its token limit and budget, on a clock of its own."""
    clock, cost, made, asked = 0.0, None, [], 0

    def __init__(self, model, device="auto", max_tokens=512, token_budget=8192):
        TimedGpu.made.append((device, max_tokens, token_budget))
        self.key, self.device, self.fixed = (max_tokens, token_budget), "dml:1" if device == "auto" else device, device != "cpu"

    def embed(self, texts):
        TimedGpu.asked = len(texts)
        cost = TimedGpu.cost(*self.key)
        if cost is None:
            raise RuntimeError("887A0005 the card ran out\nof memory")
        TimedGpu.clock += cost * len(texts)


def run_tune(tmp_path, monkeypatch, capsys, cost, *more):
    (tmp_path / "a.py").write_text("".join(f"x{i} = {i}\n" for i in range(200)), encoding="utf-8")
    TimedGpu.clock, TimedGpu.cost, TimedGpu.made = 0.0, staticmethod(cost), []
    monkeypatch.setattr(index.gpu, "Gpu", TimedGpu)
    monkeypatch.setattr(index.gpu, "card_memory", lambda: (900, 8151))
    monkeypatch.setattr(index.time, "perf_counter", lambda: TimedGpu.clock)
    monkeypatch.setattr(sys, "argv", ["index.py", "tune", str(tmp_path), "--model", "m", *more])
    index.main()
    out = capsys.readouterr().out
    return json.loads(out[out.index("\n{") + 1:])


def test_tune_names_the_fastest_budget_for_each_token_limit(tmp_path, monkeypatch, capsys):
    got = run_tune(tmp_path, monkeypatch, capsys, lambda limit, budget: limit * (1 if budget == 16384 else 2) / 1000)
    assert got["fastest"] == {"128": 16384, "256": 16384, "512": 16384}
    assert got["default"] == {"128": 4096, "256": 4096, "512": 8192}
    assert got["worth_setting"] == ["128", "256", "512"] and got["device"] == "dml:1" and got["chunks"] == 7
    assert len(got["rows"]) == 12 and got["rows"][0] == {"max_tokens": 128, "token_budget": 4096, "chunks_per_second": 3.9, "card_mb": 900}


def test_tune_says_to_leave_the_default_when_nothing_beats_it_by_much(tmp_path, monkeypatch, capsys):
    got = run_tune(tmp_path, monkeypatch, capsys, lambda limit, budget: 1.0 if budget == index.default_budget(limit) else 0.96)
    assert got["worth_setting"] == []           # 4% is within what two runs of one setting differ by


def test_tune_carries_on_past_a_setting_the_card_cannot_hold(tmp_path, monkeypatch, capsys):
    got = run_tune(tmp_path, monkeypatch, capsys, lambda limit, budget: None if budget == 32768 else 1.0)
    failed = [r for r in got["rows"] if "error" in r]
    assert [r["token_budget"] for r in failed] == [32768] * 3 and "\n" not in failed[0]["error"]
    assert 32768 not in got["fastest"].values()


def test_tune_counts_the_better_of_two_passes_so_a_slow_start_never_picks_the_setting(tmp_path, monkeypatch, capsys):
    """The first call on a card compiles, and another program can take the card for a moment: either once named the wrong budget."""
    whole = collections.Counter()                        # passes over every text, for each setting

    def cost(limit, budget):
        whole[limit, budget] += TimedGpu.asked == 7       # a pass over part of the texts leaves shapes to compile later
        own = budget == index.default_budget(limit)
        return 9.0 if own and whole[limit, budget] < 2 or not own and whole[limit, budget] == 2 else 1.0

    got = run_tune(tmp_path, monkeypatch, capsys, cost)
    assert got["worth_setting"] == [] and {r["chunks_per_second"] for r in got["rows"]} == {1.0}


def test_tune_writes_nothing_and_chooses_the_device_once(tmp_path, monkeypatch, capsys):
    before = sorted(p.name for p in tmp_path.iterdir())
    run_tune(tmp_path, monkeypatch, capsys, lambda limit, budget: 1.0)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted({*before, "a.py"})
    assert [d for d, *_ in TimedGpu.made] == ["auto"] + ["dml:1"] * 12


def test_tune_tries_small_budgets_on_the_processor_where_small_batches_can_win(tmp_path, monkeypatch, capsys):
    got = run_tune(tmp_path, monkeypatch, capsys, lambda limit, budget: 1.0 if budget == 512 else 3.0, "--device", "cpu")
    assert got["device"] == "cpu" and got["fastest"] == {"128": 512, "256": 512, "512": 512}
    assert {d for d, *_ in TimedGpu.made} == {"cpu"}


def test_tune_reads_a_spread_of_the_project_and_no_more_than_it_needs(tmp_path, monkeypatch, capsys):
    """It used to read every file of a big tree and then time only the first ones by name."""
    for i in range(60):
        (tmp_path / f"f{i:02}.py").write_text(f"x = {i}\n", encoding="utf-8")
    read, real = [], index.mp.read_text_file
    monkeypatch.setattr(index.mp, "read_text_file", lambda p: read.append(Path(p).name) or real(p))
    got = run_tune(tmp_path, monkeypatch, capsys, lambda limit, budget: 1.0, "--chunks", "8")
    assert got["chunks"] == 8 and len(read) <= 8 and max(read) > "f30.py"


@pytest.mark.parametrize("fault", [ValueError("not a model folder"), ImportError("no onnxruntime"), OSError("no such file")])
def test_tune_stops_at_once_when_the_model_or_the_install_is_wrong(tmp_path, monkeypatch, capsys, fault):
    def cost(limit, budget):
        raise fault

    with pytest.raises((SystemExit, ImportError)):
        run_tune(tmp_path, monkeypatch, capsys, cost)
    assert len(TimedGpu.made) <= 2              # not once for every setting


def test_tune_refuses_a_folder_with_no_text_and_a_run_where_nothing_worked(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as nothing_worked:
        run_tune(tmp_path, monkeypatch, capsys, lambda limit, budget: None)
    assert nothing_worked.value.code == 1
    (tmp_path / "a.py").unlink()
    with pytest.raises(SystemExit) as no_text:
        index.main()
    assert no_text.value.code == 2 and "no text" in capsys.readouterr().err
