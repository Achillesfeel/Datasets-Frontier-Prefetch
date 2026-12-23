"""H107: a batch handed to the saver must not be handed over again when Ctrl-C lands during the hand-over."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import importlib.util
import signal
import sys
import threading
import types
import unittest.mock
from pathlib import Path

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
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


def test_h107_batch_not_added_twice_on_ctrl_c(tmp_path, monkeypatch, capsys):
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
        spec = importlib.util.spec_from_file_location("index_h107", scripts / "index.py")
        index = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(index)
    monkeypatch.setattr(index, "EMBED_AT", 1)
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    calls.clear()
    index.build(NS(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096, seconds=0, readers=1, meter=0))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
