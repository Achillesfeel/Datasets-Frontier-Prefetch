"""H106: after a stop, build's reader thread and its pool must end even when the queue is full."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import importlib.util
import queue
import sys
import threading
import time
import types
from pathlib import Path

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))


def test_h106_reader_ends_after_stop_with_full_queue(tmp_path, monkeypatch):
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
    spec = importlib.util.spec_from_file_location("index_h106", scripts / "index.py")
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
